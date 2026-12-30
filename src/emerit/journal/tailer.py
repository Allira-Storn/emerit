# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Lecture incrémentale des journaux du jeu, en lecture seule, avec reprise par offset.

Chaque fichier est lu depuis son dernier offset validé ; seules les lignes complètes sont consommées.
Les événements retenus, les enregistrements normalisés et l'avancement de l'offset sont écrits dans une
même transaction : un arrêt brutal ne peut ni perdre ni dupliquer une ligne.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO

from emerit import fleet, ground
from emerit.catalog import commodity_symbol, local_combat_site
from emerit.config import Settings
from emerit.journal import surface_sortie
from emerit.journal.events import RETENTION_SIGNATURE, JournalContext, build_row, should_retain
from emerit.journal.market_snapshot import MarketSnapshotter
from emerit.journal.status import STATUS_FILE, StatusWatcher, SurfaceStatus
from emerit.observations import ops_from_journal_event
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.records import EventRow
from emerit.rules import GameRules, load_rules
from emerit.storage import db, ground_harvests, ground_resumptions, repo
from emerit.storage.writer import Writer, WriteReceipt

log = logging.getLogger(__name__)

# Observations rejouées par une relecture : corps planétaires et fiche de système (coordonnées, population),
# idempotentes et datées (jamais les observations Powerplay, stations ou marchés, déjà appliquées au premier
# passage).
REPLAY_ON_RESCAN = frozenset(
    {
        repo.upsert_body,
        repo.upsert_body_mining_locations,
        repo.upsert_system,
        repo.set_system_government,
        repo.set_system_security,
        repo.mark_ring_scanned,
        repo.set_station_body,  # corps des bases au sol approchées (`ApproachSettlement`), retenu depuis le 18/09/2026
        # états de chaque faction d'un système (tes sauts) et faction qui tient une station (tes amarrages) : ce
        # sont eux qui font les prix, et tes journaux les portent depuis toujours (19/09/2026)
        repo.set_system_factions,
        repo.upsert_station,
        # escadron et date d'entrée (21/09/2026) : une méta dédiée, pour ne pas rejouer toutes les autres ; la fin
        # d'une période d'avantages quand tu quittes l'escadron (2 octobre 2026), idempotente à la même date
        repo.observe_squadron_membership,
    }
)
JOURNAL_GLOB = "Journal.*.log"
CONTEXT_META_KEY = "journal_context"
RETENTION_META_KEY = "retention_signature"
RECENT_MARKET_WINDOW = timedelta(minutes=5)
TAIL_BYTES = 65536  # la fin du journal le plus récent, lue au démarrage pour dater sa dernière ligne
# une lecture de `Status.json` vaut pour un évènement du journal écrit dans la même minute (en direct) ; une récolte
# relue après coup (journaux rattrapés au démarrage) n'a pas de position
STATUS_FRESH = timedelta(seconds=60)
MAX_PENDING_LINES = 20000
MAX_PENDING_BYTES = 32 * 1024 * 1024
# ce qui finit une sortie du Rhino (D229) : un retour à bord, sa perte, une session de jeu qui commence ou s'arrête (le
# jeu reprend dans le vaisseau)


def _import_marker(settings: Settings) -> str:
    directory = os.path.normcase(os.path.realpath(settings.journal_dir))
    return f"initial:{RETENTION_SIGNATURE}:{hashlib.sha256(os.fsencode(directory)).hexdigest()}"


def begin_initial_import(conn: sqlite3.Connection, settings: Settings) -> str | None:
    """Claim empty journal history or resume our own cursors in the same journal directory."""
    if not settings.journal_backfill:
        return None
    marker = _import_marker(settings)
    stored = repo.get_meta(conn, RETENTION_META_KEY)
    if stored == marker:
        return marker
    if stored is not None or conn.execute("SELECT 1 FROM journal_files LIMIT 1").fetchone():
        return None
    repo.set_meta(conn, RETENTION_META_KEY, marker)
    return marker


def _check_import_cursor(conn: sqlite3.Connection, marker: str) -> None:
    # A CLI reader can skip or import another directory between runs or while the app starts.
    conn.execute("DELETE FROM meta WHERE key=? AND value GLOB 'initial:*' AND value<>?", (RETENTION_META_KEY, marker))


def _next_line(handle: BinaryIO) -> bytes:
    """Read a complete record. Scan oversized unfinished records using bounded memory."""
    line = handle.readline(MAX_PENDING_BYTES)
    if len(line) < MAX_PENDING_BYTES or line.endswith(b"\n"):
        return line
    start = handle.tell() - len(line)
    while line := handle.readline(MAX_PENDING_BYTES):
        if line.endswith(b"\n"):
            end = handle.tell()
            handle.seek(start)
            return handle.read(end - start)
    return b""


def last_timestamp(journal_dir: Path) -> str | None:
    """L'horodatage de la dernière ligne lisible du journal le plus récent (le dernier modifié), en lecture seule et sur
    sa fin seulement : au démarrage, il date la session de jeu même quand ces lignes n'étaient pas retenues ou avaient
    déjà été lues (décision 14). None sans journal lisible."""
    try:
        paths = sorted(
            (path for path in journal_dir.glob(JOURNAL_GLOB) if path.is_file()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for path in paths[:2]:
        try:
            with path.open("rb") as handle:
                handle.seek(0, 2)
                handle.seek(max(0, handle.tell() - TAIL_BYTES))
                data = handle.read()
        except OSError:
            continue
        for line in reversed(data.splitlines()):
            try:
                ev = json.loads(line.decode("utf-8-sig", "replace"))
            except ValueError:
                continue  # une ligne coupée par le début de la lecture, ou en cours d'écriture
            if isinstance(ev, dict) and isinstance(ev.get("timestamp"), str):
                return str(ev["timestamp"])
    return None


@dataclass(slots=True)
class FileState:
    offset: int = 0
    size: int = 0
    line_count: int = 0
    commander_scope: str | None = None
    game_version: str | None = None


@dataclass(slots=True)
class PendingFile:
    """One original native chunk whose operations must survive rejection or rollback."""

    state: FileState
    rows: list[EventRow]
    batch: tuple[repo.Op, ...]
    consumed: int
    latest: str | None = None
    markets: tuple[tuple[int, str], ...] = ()
    ticket: WriteReceipt | None = None
    notified: bool = False
    reservation_token: object = field(default_factory=object)


class JournalTailer:
    def __init__(
        self,
        settings: Settings,
        writer: Writer,
        snapshotter: MarketSnapshotter | None = None,
        stop_event: threading.Event | None = None,
        clock: Callable[[], datetime] | None = None,
        on_rows: Callable[[list[EventRow]], None] | None = None,
        on_seen: Callable[[str], None] | None = None,
        rules: GameRules | None = None,
        on_committed: Callable[[list[EventRow]], None] | None = None,
        reserve_journal: Callable[[list[EventRow], object], Callable[[bool | None], None] | None] | None = None,
    ) -> None:
        """`on_rows` : les événements retenus d'un lot ; `on_seen` : l'horodatage le plus récent d'un lot, retenu ou non
        (musique, messages, équipement : le jeu écrit, une session est en cours, décision 14) ; `rules` : les règles du
        jeu (le Rhino : quels véhicules minent, la durée d'une cible d'emplacement), celles des réglages sinon."""
        self.settings = settings
        self.writer = writer
        self.snapshotter = snapshotter
        self.stop = stop_event or threading.Event()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.on_rows = on_rows
        self.on_committed = on_committed
        self.reserve_journal = reserve_journal
        self._dataset_id: str | None = None
        self.rescan_tickets: list[WriteReceipt] = []
        self.rescan_complete = False
        self._pending_files: dict[str, PendingFile] = {}
        self._submitted_rows: dict[str, dict[int, tuple[int, str]]] = {}
        self._submitted_lines: dict[str, int] = {}
        self._partial_tails: dict[str, tuple[int, int, int]] = {}
        self._cursor_marker = _import_marker(settings) if settings.journal_backfill else ""
        self.on_seen = on_seen
        self.rules = rules if rules is not None else load_rules(settings.rules_file)
        self.files: dict[str, FileState] = {}
        self.context = JournalContext()
        self.lines_total = 0
        self.events_total = 0
        self._state_loaded = False
        # emplacements d'extraction au sol (D215) : ta position au moment de chaque récolte du Rhino
        self.status = StatusWatcher(settings.journal_dir / STATUS_FILE)
        self._harvest_open = False
        self._target: tuple[Any, ...] | None = None  # la dernière cible notée près d'un corps (`note_target`)
        # la sortie du Rhino en cours, lue dans les journaux (D229) : son lancement, et si son véhicule mine
        self._sortie: surface_sortie.Ride | None = None

    # --- état persistant ---------------------------------------------------------------------------

    def load_state(self) -> None:
        if self.settings.db_path.is_file():
            conn = db.connect_readonly(self.settings.db_path)
            try:
                for name, (offset, size, count) in repo.load_journal_files(conn).items():
                    self.files[name] = FileState(offset, size, count)
                for name, scope in repo.load_journal_scopes(conn).items():
                    if name in self.files:
                        self.files[name].commander_scope = scope
                for name, version in conn.execute(
                    "SELECT file_name,game_version FROM journal_files WHERE game_version IS NOT NULL"
                ):
                    if name in self.files:
                        self.files[name].game_version = version
                self._dataset_id = fleet.dataset_id(repo.get_meta(conn, fleet.DATASET_KEY))
                meta = repo.get_meta(conn, CONTEXT_META_KEY)
                if meta:
                    self.context = JournalContext.from_meta(meta)
                # une sortie du Rhino en cours quand Emerit s'est arrêté : le lecteur reprend après son lancement
                self._harvest_open = bool(repo.get_meta(conn, ground_harvests.CURSOR))
                self._sortie = ground_resumptions.restore(conn, self.rules.rhino.mines)
            finally:
                conn.close()
        self._state_loaded = True

    def discover(self) -> list[Path]:
        return sorted(path for path in self.settings.journal_dir.glob(JOURNAL_GLOB) if path.is_file())

    # --- boucle ---------------------------------------------------------------------------------------

    def run_once(self) -> int:
        """Lit les nouvelles lignes de tous les fichiers ; renvoie le nombre de lignes consommées."""
        if not self._state_loaded:
            self.load_state()
        consumed = 0
        for path in self.discover():
            if self.stop.is_set():
                break
            try:
                consumed += self._read_file(path)
                if any(name != path.name for name in self._pending_files):
                    break
            except OSError as exc:
                log.warning("lecture impossible de %s : %s", path.name, exc)
        return consumed

    def catch_up(self) -> int:
        total = 0
        while not self.stop.is_set():
            consumed = self.run_once()
            total += consumed
            if consumed == 0:
                break
        return total

    def _import_existing(self) -> bool:
        """Drain the files present at discovery in order, through the ordinary writer and its receipts."""
        if not self._state_loaded:
            self.load_state()
        # iterdir and stat surface directory/access errors that glob and is_file can suppress.
        paths = sorted(path for path in self.settings.journal_dir.iterdir() if path.match(JOURNAL_GLOB))
        for path in paths:
            try:
                status = path.stat()
                if not stat.S_ISREG(status.st_mode):
                    continue
                while not self.stop.is_set():
                    consumed = self._read_file(path)
                    if not self._receive_file(path.name) or self._pending_files:
                        return False
                    state = self.files.get(path.name)
                    offset = state.offset if state else 0
                    partial = self._partial_tails.get(path.name)
                    if offset >= status.st_size or (partial and partial[0] == offset and partial[1] >= status.st_size):
                        break
                    if not consumed:
                        return False
                if self.stop.is_set():
                    return False
            except OSError as exc:
                log.warning("Initial journal import could not read %s: %s", path.name, exc)
                return False
        return not self._pending_files and not self.stop.is_set()

    def run(self, on_initial_import: Callable[[], None] | None = None) -> None:
        while not self.stop.is_set():
            try:
                if on_initial_import is None:
                    self.run_once()
                elif self._import_existing():
                    on_initial_import()
                    on_initial_import = None
                self.note_target()
            except Exception:  # noqa: BLE001 - le tailer ne doit jamais mourir
                log.exception("erreur dans le tailer de journaux")
            self.stop.wait(self.settings.journal_poll_seconds)

    def note_target(self) -> None:
        """Chaque cible choisie dans le système, sur un corps ou près de lui, telle que `Status.json` l'écrit (son nom
        traduit et brut, le corps de la cible, ta position quand elle est lue, ton véhicule), une fois par cible : une
        ligne du journal d’Emerit car le jeu ne consigne pas le ciblage. Le signal natif d’un emplacement numéroté
        et son corps deviennent la dernière cible (méta `ground:last_target`). Une sortie du Rhino sur ce corps
        dans l’heure
        portera son numéro."""
        status = self.status.poll()
        if status is None or not status.destination:
            if status is not None:
                self._target = None  # plus de cible : la même, choisie à nouveau, se note encore
            return
        if status.destination_body is None and not status.on_surface:
            return  # une cible hors du système (un saut) : rien à apprendre
        key = (status.body, status.destination, status.destination_raw, status.destination_body)
        if key == self._target:
            return
        self._target = key
        number = ground.destination_number(status.destination_raw) or ground.destination_number(status.destination)
        system = status.destination_system or self.context.system_address
        if number is not None and system is not None:
            target = (status.at, system, status.destination_body, status.body, number)
            if not self.writer.submit_many([(repo.set_ground_target, target)], timeout=30):
                log.error("file d'écriture saturée : cible d'emplacement %s non gardée", number)
        where = (
            f"{status.latitude:.4f} / {status.longitude:.4f}"
            if status.latitude is not None and status.longitude is not None
            else "position non lue"
        )
        log.info(
            "cible : %r (brut %r, corps de la cible %s), toi sur %s à %s, véhicule %s",
            status.destination,
            status.destination_raw,
            status.destination_body,
            status.body or "?",
            where,
            status.vehicle or "?",
        )

    # --- relecture complète ---------------------------------------------------------------------------

    def rescan(self) -> tuple[int, int]:
        """Relit tous les journaux depuis le début et insère les événements retenus qui manquent.

        Sert après une mise à jour d'Emerit qui retient de nouveaux types d'événements. Les offsets ne
        bougent pas ; la table `journal_events` se complète (sa contrainte d'unicité ignore les doublons) et
        seules les observations de corps et d'anneaux cartographiés (`REPLAY_ON_RESCAN`, idempotentes) sont
        rejouées. Renvoie (lignes lues, événements soumis).
        """
        if not self._state_loaded:
            self.load_state()
        for name in list(self._pending_files):
            self._receive_file(name)
        context = JournalContext()
        self.rescan_tickets = []
        self.rescan_complete = True
        lines = 0
        submitted = 0
        for path in self.discover():
            if self.stop.is_set():
                self.rescan_complete = False
                break
            try:
                data = path.read_bytes()
            except OSError as exc:
                self.rescan_complete = False
                log.warning("relecture impossible de %s : %s", path.name, exc)
                continue
            cut = data.rfind(b"\n")
            if cut < 0:
                continue
            end = cut + 1
            committed = self.files.get(path.name)
            offset = committed.offset if committed is not None else None
            repair_scope = offset is not None and 0 <= offset <= end and (offset == 0 or data[offset - 1] == 10)
            boundary = offset if repair_scope else end
            replay_state = FileState()
            rows, ops, _, _, line_count, _ = self._process(data[:boundary], replay_state, context)
            scope_at_cursor = replay_state.commander_scope
            if boundary < end:
                # The live reader owns the durable cursor. Replay its uncommitted suffix
                # with the same identity, game version, byte offsets and journal context.
                replay_state.offset, replay_state.line_count = boundary, line_count
                tail_rows, tail_ops, _, _, line_count, _ = self._process(data[boundary:end], replay_state, context)
                rows.extend(tail_rows)
                ops.extend(tail_ops)
            lines += line_count
            batch: list[tuple[Any, tuple[Any, ...]]] = []
            if rows:
                batch.append((repo.insert_journal_rows, (path.name, rows)))
            if repair_scope:
                batch.append((repo.restore_journal_scope, (path.name, offset, scope_at_cursor)))
            batch.extend(op for op in ops if op[0] in REPLAY_ON_RESCAN)
            if batch:
                callback = self._committed_callback(rows)
                # Rescan operations have no retained PendingFile to prove an exact retry.
                terminal = self.reserve_journal(rows, object()) if self.reserve_journal else None
                try:
                    ticket = self.writer.submit_many_receipt(
                        batch, timeout=60, on_committed=callback, **({"on_terminal": terminal} if terminal else {})
                    )
                except Exception:
                    if terminal:
                        terminal(None)
                    raise
                self.rescan_tickets.append(ticket)
                if not ticket.accepted:
                    self.rescan_complete = False
                    continue
            submitted += len(rows)
        return lines, submitted

    def wait_rescan(self, timeout: float = 600.0) -> bool:
        """Receive only this replay's durable batches; a barrier alone is insufficient."""
        deadline = time.monotonic() + timeout
        if not self.writer.barrier(max(0.0, deadline - time.monotonic())):
            return False
        return (
            self.rescan_complete
            and not self.stop.is_set()
            and all(ticket.wait(max(0.0, deadline - time.monotonic())) for ticket in self.rescan_tickets)
        )

    def _committed_callback(self, rows: list[EventRow]) -> Callable[[], None] | None:
        """Detach committed notification values from the existing submitted live feed."""
        callback = self.on_committed
        if callback is None:
            return None
        received = [replace(row) for row in rows]
        return lambda: callback(received)

    # --- lecture d'un fichier -------------------------------------------------------------------------

    def _receive_file(self, name: str) -> bool:
        """Advance a RAM cursor only after its own ticket has terminated successfully."""
        pending = self._pending_files.get(name)
        if pending is None:
            return True
        state, ticket = pending.state, pending.ticket
        if ticket is None:
            return False
        if not ticket.event.is_set():
            self.writer.barrier(1.0)
            if not ticket.event.is_set():
                return False
        if ticket.committed:
            self.files[name] = state
            self._submitted_rows.pop(name, None)
            self._submitted_lines.pop(name, None)
            del self._pending_files[name]
            return True
        return False

    def _read_file(self, path: Path) -> int:
        # Harvest/session state crosses files: receive its predecessor before composition.
        for name in list(self._pending_files):
            if name != path.name and not self._receive_file(name):
                pending = self._pending_files[name]
                if pending.ticket is None or pending.ticket.event.is_set():
                    self._submit_file(name, pending)
                return 0
        if not self._receive_file(path.name):
            pending = self._pending_files[path.name]
            if pending.ticket is None or pending.ticket.event.is_set():
                return self._submit_file(path.name, pending)
            return 0
        state = self.files.get(path.name)
        status = path.stat()
        size = status.st_size
        if state is None:
            if not self.settings.journal_backfill:
                with path.open("rb") as handle:
                    existing = handle.read()
                state = FileState(offset=len(existing), size=size, line_count=existing.count(b"\n"))
                pending = PendingFile(
                    state,
                    [],
                    (
                        (repo.ingest_journal_batch, (path.name, [], state.offset, size, state.line_count, None)),
                        (_check_import_cursor, (self._cursor_marker,)),
                    ),
                    0,
                )
                self._pending_files[path.name] = pending
                return self._submit_file(path.name, pending)
            state = FileState()
        truncated = size < state.offset
        if truncated:
            log.warning("%s a rétréci (%d < %d) : relecture depuis le début", path.name, size, state.offset)
            state = FileState()
        if not truncated and (
            size == state.offset or self._partial_tails.get(path.name) == (state.offset, size, status.st_mtime_ns)
        ):
            return 0
        self._partial_tails.pop(path.name, None)
        with path.open("rb") as handle:
            handle.seek(state.offset)
            chunk = bytearray()
            for _ in range(MAX_PENDING_LINES):
                line = _next_line(handle)
                if not line.endswith(b"\n"):
                    if handle.tell() > state.offset + len(chunk):
                        self._partial_tails[path.name] = (state.offset + len(chunk), handle.tell(), status.st_mtime_ns)
                    break
                chunk.extend(line)
                # The byte budget applies between records. A single longer line still makes progress.
                if len(chunk) >= MAX_PENDING_BYTES:
                    break
        if not chunk and not truncated:
            return 0
        processed = replace(state)
        rows, ops, header, market_events, line_count, latest = self._process(chunk, processed)
        ops.extend(self._ground_ops(path.name, rows))
        new_offset = state.offset + len(chunk)
        batch: list[repo.Op] = [
            (
                repo.ingest_journal_batch,
                (path.name, rows, new_offset, size, line_count, header, processed.commander_scope),
            )
        ]
        batch.extend(ops)
        batch.append((_check_import_cursor, (self._cursor_marker,)))
        batch.append((repo.set_meta, (CONTEXT_META_KEY, self.context.to_meta())))
        pending = PendingFile(
            FileState(
                offset=new_offset,
                size=size,
                line_count=line_count,
                commander_scope=processed.commander_scope,
                game_version=processed.game_version,
            ),
            [replace(row) for row in rows],
            tuple(batch),
            line_count - state.line_count,
            latest,
            tuple(market_events),
        )
        self._pending_files[path.name] = pending
        return self._submit_file(path.name, pending)

    def _submit_file(self, name: str, pending: PendingFile) -> int:
        """Retry the original operations; never consume harvesting state a second time."""
        callback = self._committed_callback(pending.rows)
        terminal = self.reserve_journal(pending.rows, pending.reservation_token) if self.reserve_journal else None
        try:
            ticket = self.writer.submit_many_receipt(
                pending.batch, timeout=60, on_committed=callback, **({"on_terminal": terminal} if terminal else {})
            )
        except Exception:
            if terminal:
                terminal(None)
            raise
        pending.ticket = ticket
        if not ticket.accepted:
            log.error("file d'écriture saturée : lot de %s reporté", name)
            return 0
        if pending.notified:
            return pending.consumed
        pending.notified = True
        seen = self._submitted_rows.setdefault(name, {})
        unseen = []
        for row in pending.rows:
            key = (row.byte_offset, hashlib.sha256(row.payload.encode("utf-8")).hexdigest())
            if seen.get(row.line_no) != key:
                seen[row.line_no] = key
                unseen.append(replace(row))
        self.lines_total += pending.consumed
        self._submitted_lines[name] = pending.state.line_count
        self.events_total += len(unseen)
        if self.on_rows is not None and unseen:
            try:
                self.on_rows(unseen)
            except Exception:  # noqa: BLE001 - le suivi temps réel ne doit pas bloquer la collecte
                log.exception("rappel temps réel en erreur")
        if self.on_seen is not None and pending.latest:
            try:
                self.on_seen(pending.latest)
            except Exception:  # noqa: BLE001
                log.exception("rappel de date de lot en erreur")
        if self.snapshotter is not None and pending.markets:
            now = self.clock()
            for market_id, timestamp in pending.markets:
                try:
                    moment = parse_timestamp(timestamp)
                except ValueError:
                    continue
                if abs(now - moment) <= RECENT_MARKET_WINDOW:
                    self.snapshotter.capture(
                        trigger="journal:Market", expected_market_id=market_id, expected_timestamp=timestamp
                    )
        return pending.consumed

    def _ground_ops(self, file_name: str, rows: list[EventRow]) -> list[repo.Op]:
        """Ce qu'un lot dit du sol (D215, D229). Les positions des récoltes du Rhino : la première tonne d'une rafale de
        `MiningRefined` note la position que donne `Status.json`, si elle est du même moment et dans le Rhino sur un
        corps ; les tonnes suivantes de la rafale s'y ajoutent ; une récolte sans position (relue après coup, faite
        d'ailleurs) n'est pas notée. Les sorties du Rhino : lancée sur le corps du dernier emplacement ciblé dans
        l'heure (`[mining.rhino] sortie_target_minutes`), une sortie porte son numéro, et sa première récolte crée
        l'emplacement s'il manque. Un retour à bord ou la perte du Rhino clôt la sortie. Après un chargement
        dans le même véhicule, la position native sur le même corps ouvre un nouveau segment de cette sortie.
        Une capture d'écran (F10) prise sur un corps pendant une sortie : un gisement à qualifier, à la position que la
        capture porte elle-même (relue après coup, elle compte aussi). Puis, sur chaque corps touché, les lettres de ses
        gisements gardées (D232 : un gisement de tes récoltes prend la sienne à sa première récolte, et ne la change
        plus)."""
        ops: list[repo.Op] = []
        status: SurfaceStatus | None = None
        polled = False
        rhino = self.rules.rhino
        touched: set[tuple[int, str]] = set()  # les corps où ce lot pose une récolte ou une capture

        def reading() -> SurfaceStatus | None:
            nonlocal status, polled
            if not polled:
                status, polled = self.status.poll(), True
            return status

        gap = timedelta(seconds=rhino.collection_gap_seconds)
        last_refined = 0
        positioned = False
        burst: list[ground_harvests.Tonne] = []

        def close_harvest(line: int) -> None:
            if self._harvest_open:
                ops.append((ground_harvests.close, (file_name, line)))
                self._harvest_open = False

        def flush() -> None:
            if burst:
                ops.append((ground_harvests.record, (file_name, tuple(burst), touched)))
                burst.clear()

        for row in rows:
            event = row.event
            if event in surface_sortie.EVENTS:
                flush()
                data = _payload(row.payload) or {}
                here = reading() if event == "LaunchSRV" else None
                body = here.body if here and _fresh_at(here, row.timestamp) else None
                previous = self._sortie
                ride = surface_sortie.observe(
                    previous, event, row.timestamp, data, row.commander_scope, row.system_address, body, rhino.mines
                )
                self._sortie = ride
                if previous != ride or event in surface_sortie.ENDS or event in {"LaunchSRV", "LoadGame", "Shutdown"}:
                    close_harvest(row.line_no)
                if event == "LaunchSRV" and ride:
                    ops.append(
                        (
                            repo.open_ground_sortie,
                            (row.timestamp, row.system_address, body, rhino.sortie_target_minutes),
                        )
                    )
                elif (
                    previous
                    and previous.active
                    and (not ride or not ride.active or previous.launched_at != ride.launched_at)
                ):
                    if previous.launched_at:
                        ops.append((repo.close_ground_sortie, (row.timestamp, previous.launched_at)))
                elif ride and ride.active and ride.launched_at and (not previous or not previous.active):
                    ops.append((ground_resumptions.resume, (ride.launched_at, row.timestamp, ride.address, ride.body)))
                continue
            if event == "Screenshot":
                flush()
                ops.extend(self._capture_ops(row, reading, touched))
                continue
            if event != "MiningRefined":
                continue
            last_refined = row.line_no
            here = reading()
            if here is None or here.vehicle != "srv" or not here.on_surface or not here.body:
                flush()
                close_harvest(row.line_no)
                continue
            try:
                moment = parse_timestamp(row.timestamp)
            except ValueError:
                continue
            data = _payload(row.payload) or {}
            if (
                not _fresh(here, moment)
                or data.get("Body", here.body) != here.body
                or data.get("BodyName", here.body) != here.body
            ):
                flush()
                close_harvest(row.line_no)
                continue
            kind = data.get("Type")
            ore = commodity_symbol(kind) if isinstance(kind, str) else None
            interval = ()
            body_id = row.body_id
            if self._sortie and self._sortie.accepts(row.commander_scope, row.system_address, here.body):
                interval = self._sortie.interval(row.commander_scope, row.system_address, here.body)
                if body_id is None:
                    body_id = self._sortie.body_id
                elif self._sortie.body_id is not None and body_id != self._sortie.body_id:
                    flush()
                    close_harvest(row.line_no)
                    continue
            tonne = ground_harvests.Tonne(
                row.line_no,
                row.timestamp,
                moment,
                ore or None,
                row.commander_scope or "",
                row.system_address,
                body_id,
                here,
                interval,
                rhino.deposit_radius_m,
                gap,
            )
            if burst and not tonne.follows(burst[-1]):
                flush()
            burst.append(tonne)
            positioned = self._harvest_open = True
        flush()
        if last_refined:
            ops.append((ground_harvests.advance, (file_name, last_refined)))
        if touched or positioned:
            # The writer records only new positions or a change to an ambiguous ore.
            # Extending a homogeneous burst does not require surveying the body again.
            now = iso_utc(self.clock())

            def freeze(conn: sqlite3.Connection) -> None:
                for address, body in sorted(touched):
                    repo.freeze_ground_letters(conn, address, body, rhino.deposit_radius_m, rhino.rig_range_m, now)

            ops.append((freeze, ()))
        return ops

    def _capture_ops(
        self,
        row: EventRow,
        reading: Callable[[], SurfaceStatus | None],
        touched: set[tuple[int, str]] | None = None,
    ) -> list[repo.Op]:
        """Une capture d'écran (F10, D229) : prise sur un corps (son nom, sa latitude, sa longitude dans l'évènement)
        pendant une sortie de minage, elle indique la position possible d’un gisement à extraire. Elle
        s'écrit en gisement à qualifier, et la première d'une sortie numérotée crée son emplacement s'il manque. Le
        rayon du corps vient de `Status.json` quand il y est lu. `touched` reçoit son corps (ses lettres à garder,
        D232)."""
        if self._sortie is None or not self._sortie.active:
            return []
        data = _payload(row.payload) or {}
        body = data.get("Body")
        if data.get("System") and row.star_system and str(data["System"]).casefold() != row.star_system.casefold():
            return []
        latitude, longitude = _real(data.get("Latitude")), _real(data.get("Longitude"))
        if not isinstance(body, str) or not body or latitude is None or longitude is None:
            return []
        if not self._sortie.accepts(row.commander_scope, row.system_address, body):
            return []
        here = reading()
        radius = here.radius if here is not None and here.body == body else None
        if touched is not None and row.system_address is not None:
            touched.add((int(row.system_address), body))
        interval = self._sortie.interval(row.commander_scope, row.system_address, body)
        ops = [
            (
                repo.insert_ground_capture,
                (row.timestamp, row.system_address, body, latitude, longitude, radius, interval),
            )
        ]
        if self._sortie.launched_at:
            ops.append(
                (
                    repo.ensure_sortie_spot,
                    (row.timestamp, row.system_address, body, latitude, longitude, self._sortie.launched_at),
                )
            )
        return ops

    def _process(
        self, chunk: bytes | bytearray, state: FileState, context: JournalContext | None = None
    ) -> tuple[list[EventRow], list[repo.Op], dict[str, Any] | None, list[tuple[int, str]], int, str | None]:
        """Les lignes d'un morceau de journal : événements retenus, opérations, en-tête, marchés, nombre de lignes, et
        l'horodatage le plus récent de toutes les lignes lues, retenues ou non."""
        ctx = context if context is not None else self.context
        rows: list[EventRow] = []
        ops: list[repo.Op] = []
        header: dict[str, Any] | None = None
        market_events: list[tuple[int, str]] = []
        latest: str | None = None
        line_no = state.line_count
        position = 0
        length = len(chunk)
        while position < length:
            end = chunk.index(b"\n", position)
            line = chunk[position:end].rstrip(b"\r")
            line_offset = state.offset + position
            position = end + 1
            line_no += 1
            if not line.strip():
                continue
            try:
                ev = json.loads(line.decode("utf-8-sig", "replace"))
            except ValueError:
                log.debug("ligne %d illisible, ignorée", line_no)
                continue
            if not isinstance(ev, dict):
                continue
            stamp = ev.get("timestamp")
            if isinstance(stamp, str) and (latest is None or stamp > latest):
                latest = stamp
            event = ev.get("event")
            state.commander_scope = fleet.identity_cursor(self._dataset_id, state.commander_scope, ev)
            if event == "Fileheader":
                state.game_version = ev.get("gameversion")
                header = {
                    "gameversion": ev.get("gameversion"),
                    "build": ev.get("build"),
                    "part": ev.get("part"),
                    "language": ev.get("language"),
                }
            ctx.update(ev)
            retain = should_retain(ev, self.settings.stronghold_carrier_names)
            # A remote signal is a site observation, never a visit. Keep only
            # its public sighting, without expanding the personal replay set.
            if not retain and not (
                event == "FSSSignalDiscovered"
                and ev.get("SignalType") in ("Combat", "NavBeacon")
                and local_combat_site(ev.get("SignalName"))
            ):
                continue
            if retain:
                row = build_row(ev, line_no, line_offset, ctx)
                row.commander_scope = state.commander_scope
                identity = ev.get("ShipID")
                row.fleet_ship_id = identity if event == "Loadout" and type(identity) is int and identity >= 0 else None
                rows.append(row)
            ops.extend(
                ops_from_journal_event(
                    ev,
                    source="journal",
                    gateway_at=None,
                    settings=self.settings,
                    enforce_scope=False,
                    game_version=state.game_version,
                )
            )
            market_id = ev.get("MarketID")
            if event == "Market" and isinstance(market_id, int) and isinstance(ev.get("timestamp"), str):
                market_events.append((market_id, ev["timestamp"]))
        return rows, ops, header, market_events, line_no, latest


def _fresh(status: SurfaceStatus, moment: datetime) -> bool:
    """La lecture de `Status.json` est-elle du moment de cet évènement (à une minute près) ?"""
    try:
        return abs(parse_timestamp(status.at) - moment) <= STATUS_FRESH
    except ValueError:
        return False


def _fresh_at(status: SurfaceStatus, stamp: str) -> bool:
    """`_fresh`, l'instant de l'évènement en texte."""
    try:
        return _fresh(status, parse_timestamp(stamp))
    except ValueError:
        return False


def _payload(text: str | None) -> dict[str, Any] | None:
    """Le contenu d'un évènement retenu ; None s'il est illisible."""
    try:
        data = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _real(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)
