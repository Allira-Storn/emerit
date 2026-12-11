# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Historique des factions et des conflits : zone suivie, et rattrapage par les archives quotidiennes d'EDDN.

Le flux EDDN reçu en direct ne couvre que les heures où Emerit tourne. EDGalaxyData (edgalaxydata.space) archive
chaque journée complète d'EDDN, un fichier par type d'événement : les sauts, les arrivées en jeu et les sauts de
porte-vaisseaux font une dizaine de mégaoctets compressés par jour pour toute la galaxie (mesuré le 25 septembre
2026 sur la journée du 24 : 75 842 sauts dans 41 970 systèmes, dont 767 systèmes d'Arissa, deux fois ce qu'Emerit
avait reçu en direct ce jour-là). Emerit rejoue ces journées pour les seuls systèmes de la zone suivie : ceux d'une
puissance et leurs voisins à portée d'acquisition.

Ta puissance est suivie d'office. Toute autre ne l'est que sur ta confirmation, et cesser de la suivre n'efface
rien de ce qui a été relevé.
"""

from __future__ import annotations

import bz2
import json
import logging
import math
import re
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import count, groupby
from operator import itemgetter
from pathlib import Path
from typing import Any

from emerit import archive_factions, archive_index, archive_zones, i18n
from emerit.archive_samples import ArchiveSamples
from emerit.bgs import roster_names
from emerit.config import Settings
from emerit.eddn.normalize import is_legacy
from emerit.i18n import N_, Lang
from emerit.net import HttpClient, HttpError
from emerit.observations import (
    LOCATION_EVENTS,
    conflicts_list,
    faction_controller,
    factions_list,
    pp_observation_from_event,
)
from emerit.powerplay import canonical_power, iso_utc, parse_timestamp
from emerit.rules import GameRules
from emerit.storage import repo, usage

ArchiveWriter = Callable[[str], AbstractContextManager[sqlite3.Connection]]
log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _BatchMonitor:
    trace: str
    numbers: Iterator[int]
    writing: Callable[[], AbstractContextManager[None]]
    info: Callable[..., None]


_batch_monitor: ContextVar[_BatchMonitor | None] = ContextVar("archive_batch_monitor", default=None)


@contextmanager
def monitor_batches(
    trace: str, writing: Callable[[], AbstractContextManager[None]], info: Callable[..., None]
) -> Iterator[None]:
    """Send a scheduled replay's timings to its diagnostic sink after each observation transaction."""
    token = _batch_monitor.set(_BatchMonitor(trace, count(1), writing, info))
    try:
        yield
    finally:
        _batch_monitor.reset(token)


@dataclass(slots=True)
class _BatchTiming:
    started_unix_ns: int = field(default_factory=time.time_ns)
    admitted: int = 0
    failed: str = ""
    outcome: str = "failed"
    durations: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        started = time.monotonic_ns()
        try:
            yield
        except BaseException:
            if not self.failed:
                self.failed = name
            raise
        else:
            if name == "commit":
                self.outcome = "committed"
            elif name == "rollback":
                self.outcome = "rolled_back"
        finally:
            self.durations[name] = (time.monotonic_ns() - started) / 1_000_000


ARCHIVE_ROOT = "https://edgalaxydata.space/EDDN"
ARCHIVE_EVENTS = ("FSDJump", "Location", "CarrierJump")
ARCHIVE_DIR = "eddn_archive"
SOURCE = "archive"
# A day's archive shares the writer with ranked destinations and live observations.
BATCH_OPS = 500
# le cache ne garde que les journées récentes : elles rattrapent sans téléchargement un système qui entre dans la zone ;
# les plus anciennes, lues pour l'historique (l'heure du tick BGS se lit sur trente jours), sont effacées sitôt
# rejouées
CACHE_DAYS = 14
_ADDRESS = re.compile(r'"SystemAddress"\s*:\s*(\d+)')


class ConfirmationRequired(RuntimeError):
    """Suivre une autre puissance que la tienne télécharge et range son historique : il faut ton accord."""


@dataclass(slots=True)
class CatchUpReport:
    days: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    messages: int = 0
    kept: int = 0
    downloaded: int = 0
    interrupted: bool = False
    local_files: int = 0
    local_kept: int = 0
    pending_days: int = 0

    def summary(self, language: Lang | None = None) -> str:
        language = language or i18n.lang("fr")
        parts = []
        if self.days or self.messages:
            parts.append(
                language.ntr(
                    "{0} journée d’archives rejouée", "{0} journées d’archives rejouées", len(self.days)
                ).format(language.quantity(len(self.days)))
            )
            parts.append(
                language.ntr("{0} relevé retenu sur {1}", "{0} relevés retenus sur {1}", self.kept).format(
                    language.quantity(self.kept), language.quantity(self.messages)
                )
            )
        if self.downloaded:
            parts.append(language.tr(N_("{0} Mo téléchargés")).format(language.decimal(self.downloaded / 1_000_000)))
        if self.missing:
            parts.append(language.tr(N_("Archives en attente de publication ({0})")).format(", ".join(self.missing)))
        if self.local_files or self.local_kept:
            parts.append(
                language.ntr(
                    "{0} fichier local vérifié pour la zone suivie",
                    "{0} fichiers locaux vérifiés pour la zone suivie",
                    self.local_files,
                ).format(language.quantity(self.local_files))
            )
            parts.append(
                language.ntr("{0} relevé retenu", "{0} relevés retenus", self.local_kept).format(
                    language.quantity(self.local_kept)
                )
            )
        if self.pending_days:
            parts.append(
                language.ntr(
                    "{0} jour d’archives reste à vérifier pour la zone suivie",
                    "{0} jours d’archives restent à vérifier pour la zone suivie",
                    self.pending_days,
                ).format(language.quantity(self.pending_days))
            )
        if self.interrupted:
            parts.append(language.tr(N_("Lecture interrompue. Reprise au prochain passage.")))
        return " · ".join(parts) or language.tr(N_("historique à jour"))


def zone_radius(rules: GameRules) -> float:
    """Rayon de la zone : la portée d'acquisition la plus longue (30 al depuis un Défendu). C'est aussi, à peu de
    chose près, la portée d'une expansion de faction (un cube de ±20 al, 34 al en diagonale)."""
    return max(rules.mining_rules.acquisition_range_ly.values(), default=30.0)


def compute_zone(conn: sqlite3.Connection, power: str, radius: float) -> dict[int, float]:
    """Systèmes de la puissance (distance 0) et systèmes connus à moins de `radius` al de l'un d'eux.

    A grid with cells the size of the radius restricts the search to adjacent cells."""
    rows = conn.execute(
        "SELECT system_address, x, y, z, controlling_power FROM systems"
        " WHERE x IS NOT NULL AND y IS NOT NULL AND z IS NOT NULL"
    ).fetchall()
    grid: dict[tuple[int, int, int], list[tuple[float, float, float]]] = {}
    for row in rows:
        if row[4] == power:
            point = (float(row[1]), float(row[2]), float(row[3]))
            grid.setdefault(_cell(point, radius), []).append(point)
    zone: dict[int, float] = {}
    limit = radius * radius
    for row in rows:
        address = int(row[0])
        if row[4] == power:
            zone[address] = 0.0
            continue
        point = (float(row[1]), float(row[2]), float(row[3]))
        cx, cy, cz = _cell(point, radius)
        best: float | None = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for other in grid.get((cx + dx, cy + dy, cz + dz), ()):
                        squared = sum((a - b) ** 2 for a, b in zip(point, other, strict=True))
                        if squared <= limit and (best is None or squared < best):
                            best = squared
        if best is not None:
            zone[address] = math.sqrt(best)
    return zone


def _cell(point: tuple[float, float, float], size: float) -> tuple[int, int, int]:
    return (math.floor(point[0] / size), math.floor(point[1] / size), math.floor(point[2] / size))


def refresh_zone(conn: sqlite3.Connection, power: str, rules: GameRules, now: datetime) -> int:
    """Recalcule la zone d'une puissance suivie (son territoire bouge chaque jeudi) ; renvoie sa taille."""
    return update_zone(conn, power, rules, now)[0]


@contextmanager
def _transaction(
    conn: sqlite3.Connection, writer: ArchiveWriter | None, stage: str, *, batch: _BatchTiming | None = None
):
    """Keep the shared writer for exactly one archive transaction."""
    phase = batch.phase if batch is not None else nullcontext
    with writer(stage) if writer is not None else nullcontext(conn) as target, ExitStack() as active:
        with phase("begin"):
            target.execute("BEGIN IMMEDIATE")
        try:
            if batch is not None and (monitor := _batch_monitor.get()) is not None:
                active.enter_context(monitor.writing())
            yield target
            with phase("commit"):
                target.execute("COMMIT")
        except BaseException:
            if target.in_transaction:
                with phase("rollback"):
                    target.execute("ROLLBACK")
            raise


def update_zone(
    conn: sqlite3.Connection,
    power: str,
    rules: GameRules,
    now: datetime,
    extra: Iterable[int] | Callable[[], Iterable[int]] = (),
    *,
    writer: ArchiveWriter | None = None,
    archive_days: int = CACHE_DAYS,
) -> tuple[int, set[int]]:
    """Recalcule la zone d'une puissance, augmentée de `extra` (pour ta puissance : les systèmes de la faction suivie
    et tes cibles système, d'escadron ou perso, où qu'elles soient, décisions D150 et D157) ; renvoie sa taille et
    les systèmes qui y entrent."""
    for _ in range(2):
        revision = conn.execute(
            "SELECT zone_revision FROM tracked_powers WHERE power=? AND active=1", (power,)
        ).fetchone()
        if revision is None:
            return 0, set()
        request = repo.get_meta(conn, archive_zones.REQUEST_KEY) if callable(extra) else None
        members = extra() if callable(extra) else extra
        zone = compute_zone(conn, power, zone_radius(rules))
        missing = [int(address) for address in members if int(address) not in zone]
        if missing:
            zone.update(_distances_to(conn, power, missing))
        previous = dict(conn.execute("SELECT system_address,distance_ly FROM tracked_zone WHERE power=?", (power,)))
        removed = previous.keys() - zone.keys()
        added = zone.keys() - previous.keys()
        changed = []
        for address, distance in zone.items():
            rounded = round(distance, 2)
            if previous.get(address) != rounded:
                changed.append((address, rounded))
        with _transaction(conn, writer, "zone") as target:
            tracked = target.execute(
                "SELECT zone_revision,zone_systems FROM tracked_powers WHERE power=? AND active=1", (power,)
            ).fetchone()
            if tracked is None:
                return 0, set()
            if tracked[0] != revision[0] or (
                callable(extra) and repo.get_meta(target, archive_zones.REQUEST_KEY) != request
            ):
                if callable(extra):
                    continue
                return tracked[1] or 0, set()
            repo.apply_zone_changes(target, power, len(zone), removed, changed, iso_utc(now))
            if added:
                today = now.astimezone(UTC).date()
                since = today - timedelta(days=min(CACHE_DAYS, max(0, archive_days)))
                for (day,) in target.execute(
                    "SELECT day FROM archive_days WHERE power=? AND day>=? AND day<? AND day=strftime('%Y-%m-%d',day)",
                    (power, since.isoformat(), today.isoformat()),
                ):
                    archive_zones.schedule(target, power, day, added if previous else None)
        return len(zone), added
    raise archive_zones.ZoneChanged


def _distances_to(conn: sqlite3.Connection, power: str, addresses: Sequence[int]) -> dict[int, float]:
    """Distance de chaque système au plus proche système de la puissance ; -1 si l'un ou l'autre est sans position."""
    own = [
        (float(row[0]), float(row[1]), float(row[2]))
        for row in conn.execute(
            "SELECT x, y, z FROM systems WHERE controlling_power = ? AND x IS NOT NULL AND y IS NOT NULL"
            " AND z IS NOT NULL",
            (power,),
        )
    ]
    out: dict[int, float] = {}
    for address in addresses:
        row = conn.execute("SELECT x, y, z FROM systems WHERE system_address = ?", (address,)).fetchone()
        if row is None or row[0] is None or not own:
            out[address] = -1.0
            continue
        point = (float(row[0]), float(row[1]), float(row[2]))
        out[address] = min(math.dist(point, other) for other in own)
    return out


def backfill(
    conn: sqlite3.Connection,
    settings: Settings,
    addresses: set[int],
    days: Iterable[str],
    *,
    should_stop: Callable[[], bool] | None = None,
    writer: ArchiveWriter | None = None,
) -> tuple[int, int]:
    """Rejoue, pour les seuls systèmes entrés dans une zone, les journées déjà rejouées avant eux et encore en cache
    (aucun téléchargement) ; renvoie (journées rejouées, relevés gardés)."""
    if not addresses:
        return 0, 0
    cache = settings.data_dir / ARCHIVE_DIR
    replayed = kept = 0
    for label in sorted(set(days)):
        folder = cache / label
        try:
            day = date.fromisoformat(label)
        except ValueError:
            continue
        paths = [folder / archive_url(day, event).rsplit("/", 1)[1] for event in ARCHIVE_EVENTS]
        if not all(path.is_file() for path in paths):
            continue
        checks = archive_index.FileChecks({path: archive_index.file_digest(path) for path in paths})
        _messages, gained, stopped = replay(
            conn, paths, addresses, settings, should_stop=should_stop, writer=writer, checks=checks, unreadable=set()
        )
        kept += gained
        if stopped:
            break
        with _receipt_transaction(conn, writer, "zone_receipt", cache, checks) as (_, confirmed):
            replayed += len(confirmed) == len(paths)
    return replayed, kept


def ensure_selected(conn: sqlite3.Connection, settings: Settings, now: datetime) -> str:
    """Ta puissance est suivie d'office ; celle que tu servais avant cesse de l'être, sans rien perdre."""
    power = settings.power
    conn.execute("BEGIN IMMEDIATE")
    try:
        for row in repo.tracked_powers(conn):
            if row["origin"] == "selected" and row["power"] != power:
                repo.set_tracked_power(conn, row["power"], "selected", False, iso_utc(now))
        known = {row["power"]: row for row in repo.tracked_powers(conn, active_only=False)}
        current = known.get(power)
        if current is None or not current["active"]:
            repo.set_tracked_power(conn, power, "selected", True, iso_utc(now))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return power


def track(
    conn: sqlite3.Connection,
    power: str,
    settings: Settings,
    rules: GameRules,
    now: datetime,
    *,
    confirmed: bool = False,
    extra: Iterable[int] | Callable[[], Iterable[int]] = (),
) -> int:
    """Suit la zone d'une puissance ; renvoie sa taille. Une autre que la tienne exige ta confirmation, car son
    rattrapage télécharge et range deux semaines d'archives. `extra` : ce que la zone de ta puissance suit en plus
    (`update_zone`), ignoré pour une autre."""
    name = str(canonical_power(power) or power)
    if name not in rules.headquarters:
        raise ValueError(f"puissance inconnue : {power}")
    if name != settings.power and not confirmed:
        raise ConfirmationRequired(
            f"suivre {name} télécharge {settings.archive_days} journées d'archive EDDN et range l'historique de sa"
            " zone : confirmation nécessaire"
        )
    conn.execute("BEGIN IMMEDIATE")
    try:
        repo.set_tracked_power(conn, name, "selected" if name == settings.power else "confirmed", True, iso_utc(now))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return update_zone(
        conn, name, rules, now, extra=extra if name == settings.power else (), archive_days=settings.archive_days
    )[0]


def untrack(conn: sqlite3.Connection, power: str, settings: Settings, now: datetime) -> None:
    """Cesse de suivre une puissance : sa zone ne reçoit plus de relevés, son historique reste en place."""
    name = str(canonical_power(power) or power)
    if name == settings.power:
        raise ValueError("ta puissance est suivie d'office : elle ne se retire pas")
    conn.execute("BEGIN IMMEDIATE")
    try:
        repo.set_tracked_power(conn, name, "confirmed", False, iso_utc(now))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def archive_url(day: date, event: str) -> str:
    """Adresse d'une journée d'archive : un dossier par mois, un fichier par type d'événement."""
    return f"{ARCHIVE_ROOT}/{day:%Y-%m}/Journal.{event}-{day:%Y-%m-%d}.jsonl.bz2"


@contextmanager
def _confirmed_files(cache: Path, checks: archive_index.FileChecks | None):
    if checks is None or not checks.checked:
        yield {}
        return
    try:
        lease = usage.Lease(cache.with_name(cache.name + ".transfer"), timeout=0)
    except usage.LeaseBusy:
        yield {}
        return
    with lease, ExitStack() as handles:
        verified = {}
        for path, digest in checks.checked.items():
            stamp = archive_index.hold_verified(handles, path, digest)
            if stamp is not None:
                verified[path] = digest, stamp
        yield verified


@contextmanager
def _receipt_transaction(conn, writer, stage, cache, checks):
    """Verify source bytes outside the shared writer and hold the same files until commit."""
    with (
        _confirmed_files(cache, checks) as held,
        writer(stage) if writer is not None else nullcontext(conn) as target,
    ):
        confirmed = {path: digest for path, (digest, stamp) in held.items() if archive_index.still_held(path, stamp)}
        with _transaction(target, None, stage):
            yield target, confirmed
        archive_factions.confirm_files(checks, confirmed)
        if checks is not None and checks.indexes:
            # A failed cache write must not roll back an ordinary or partial day receipt.
            try:
                with _transaction(target, None, "archive_index"):
                    checks.save(target, confirmed)
            except sqlite3.Error as exc:
                log.warning("archive_index save unavailable reason=%s", type(exc).__name__)


def _previously_checked(row, available, digests):
    try:
        remembered = json.loads(row["file_digests"])
    except (TypeError, ValueError):
        return False
    if not isinstance(remembered, dict):
        return False
    for path, bit in available.items():
        digest = digests[path]
        if not row["read_mask"] & bit or digest is None or remembered.get(path.name) != digest.hex():
            return False
    return True


def _local_replays(conn, settings, powers, since, today, report, should_stop, writer):
    """Read available siblings together and acknowledge only the exact zone request that was processed."""
    tasks = archive_zones.pending(conn, powers, since, today)
    if not tasks:
        return
    members = {power: repo.zone_addresses(conn, [power]) for power in {r["power"] for r in tasks}}
    all_files = (1 << len(ARCHIVE_EVENTS)) - 1
    for label, group in groupby(tasks, key=itemgetter("day")):
        if should_stop is not None and should_stop():
            report.interrupted = True
            return
        day = date.fromisoformat(label)
        cache = settings.data_dir / ARCHIVE_DIR
        folder = cache / label
        paths = {
            folder / archive_url(day, event).rsplit("/", 1)[1]: 1 << index for index, event in enumerate(ARCHIVE_EVENTS)
        }
        available = {path: bit for path, bit in paths.items() if path.is_file()}
        checks = archive_index.FileChecks({path: archive_index.file_digest(path) for path in available})
        mask = sum(available.values())
        requests, empty, by_power = [], [], {}
        for row in group:
            power = row["power"]
            addresses = members[power]
            if row["addresses"] is not None:
                addresses = addresses.intersection(json.loads(row["addresses"]))
            if not addresses:
                empty.append(row)
            elif mask == all_files or not _previously_checked(row, available, checks.available):
                requests.append(row)
                by_power[power] = addresses
        if not (requests or empty):
            continue
        if requests:
            scope = archive_zones.ReplayScope(by_power)
            _, kept, stopped = replay(
                conn,
                list(available),
                scope.addresses(),
                settings,
                should_stop=should_stop,
                writer=writer,
                scope=scope,
                unreadable=set(),
                checks=checks,
            )
            report.local_kept += kept
            if stopped:
                report.interrupted = True
                return
        with _receipt_transaction(conn, writer, "zone_receipt", cache, checks) as (target, confirmed):
            if should_stop is not None and should_stop():
                report.interrupted = True
                return
            read_mask = sum(available[path] for path in confirmed)
            report.local_files += read_mask.bit_count()
            file_digests = json.dumps({path.name: digest.hex() for path, digest in confirmed.items()})
            for row in empty + requests:
                key = (row["power"], label, row["generation"])
                if row["power"] not in by_power or read_mask == all_files:
                    target.execute("DELETE FROM archive_zone_replays WHERE power=? AND day=? AND generation=?", key)
                else:
                    target.execute(
                        "UPDATE archive_zone_replays SET read_mask=(read_mask | ?), file_digests=json_patch("
                        " CASE WHEN json_valid(file_digests) THEN file_digests ELSE '{}' END, ?)"
                        " WHERE power=? AND day=? AND generation=?",
                        (read_mask, file_digests, *key),
                    )
        log.info("archive_zone_replay day=%s powers=%d local_files=%d", label, len(requests), read_mask.bit_count())


@archive_factions.buffering()
def catch_up(
    conn: sqlite3.Connection,
    client: HttpClient | None,
    settings: Settings,
    *,
    today: date,
    powers: Sequence[str] | None = None,
    should_stop: Callable[[], bool] | None = None,
    writer: ArchiveWriter | None = None,
) -> CatchUpReport:
    """Rejoue les journées complètes d'archive qui manquent aux puissances suivies, les plus anciennes d'abord.

    Une journée n'est publiée qu'une fois terminée : aujourd'hui n'en fait jamais partie, et une journée pas
    encore en ligne est retentée au prochain passage. Les fichiers des `CACHE_DAYS` dernières journées restent en
    cache, si bien qu'une puissance ajoutée ensuite s'y rattrape sans nouveau téléchargement ; ceux des journées plus
    anciennes sont effacés sitôt rejoués."""
    report = CatchUpReport()
    cache_days = min(CACHE_DAYS, max(0, settings.archive_days))
    since = (today - timedelta(days=cache_days)).isoformat()
    with _transaction(conn, writer, "zone_expiry") as target:
        if repo.has_archive_faction_rechecks(target) and (
            rechecks := {row[0] for row in target.execute("SELECT system_address FROM archive_faction_rechecks")}
        ):
            archive_zones.schedule_retained(target, archive_zones.retained_receipts(target), rechecks)
            target.execute("DELETE FROM archive_faction_rechecks")
        target.execute("DELETE FROM archive_zone_replays WHERE day<?", (since,))
    try:
        with _transaction(conn, writer, "archive_index_expiry") as target:
            target.execute("DELETE FROM archive_file_indexes WHERE day<?", (since,))
    except sqlite3.Error as exc:
        log.warning("archive_index expiry unavailable reason=%s", type(exc).__name__)
    rows = {str(row["power"]): row for row in repo.tracked_powers(conn)}
    wanted = list(powers) if powers is not None else list(rows)
    # une zone jamais calculée ne garderait rien : ses journées seraient marquées faites pour rien
    names = [power for power in wanted if power in rows and rows[power]["zone_computed_at"]]
    if not names:
        return report
    _local_replays(conn, settings, names, since, today.isoformat(), report, should_stop, writer)
    cache = settings.data_dir / ARCHIVE_DIR
    deferred = set()
    oldest = (today - timedelta(days=settings.archive_days)).isoformat()

    def still_wanted(label: str) -> bool:
        if not oldest <= label < today.isoformat():
            return False
        tracked = [row["power"] for row in repo.tracked_powers(conn)]
        return bool(archive_zones.missing_day(conn, tracked, label))

    for offset in range(settings.archive_days, 0, -1):
        if report.interrupted or (should_stop is not None and should_stop()):
            report.interrupted = True
            break
        day = today - timedelta(days=offset)
        label = day.isoformat()
        if not archive_zones.missing_day(conn, names, label):
            continue

        def still_needed(label=label):
            return (should_stop is None or not should_stop()) and bool(archive_zones.missing_day(conn, names, label))

        try:
            paths = _fetch_day(client, cache, day, report, still_needed=still_needed)
        finally:
            # Another power may have just supplied a sibling for a previously
            # completed day, including the last day before its local expiry.
            if offset <= cache_days:
                _local_replays(
                    conn, settings, names, label, (day + timedelta(days=1)).isoformat(), report, should_stop, writer
                )
        if report.interrupted or (should_stop is not None and should_stop()):
            report.interrupted = True
            break
        waiting = archive_zones.missing_day(conn, names, label)
        if not waiting:
            continue
        if paths == []:
            deferred.add(label)
            continue
        if paths is None:
            report.missing.append(label)
            continue
        scope = archive_zones.ReplayScope({power: repo.zone_addresses(conn, [power]) for power in waiting})
        zone = scope.addresses()
        # Ordinary replay always counts every message, including files already indexed.
        checks = archive_index.FileChecks(index_addresses=offset <= cache_days)
        try:
            messages, kept, stopped = replay(
                conn,
                paths,
                zone,
                settings,
                should_stop=should_stop,
                writer=writer,
                scope=scope,
                checks=checks,
                unreadable=set() if offset <= cache_days else None,
            )
        except FileNotFoundError:
            if all(path.is_file() for path in paths):
                raise
            if archive_zones.missing_day(conn, waiting, label):
                deferred.add(label)
            continue
        report.messages += messages
        report.kept += kept
        if stopped:
            report.interrupted = True
            break
        covered = zone - scope.skipped
        with _receipt_transaction(conn, writer, "complete_day", cache, checks) as (target, confirmed):
            if should_stop is not None and should_stop():
                report.interrupted = True
                break
            if len(confirmed) != len(paths):
                deferred.add(label)
                continue
            completed = False
            for power in archive_zones.missing_day(target, waiting, label):
                remaining = repo.zone_addresses(target, [power]) - covered
                if remaining and offset > cache_days:
                    deferred.add(label)
                    continue
                repo.record_archive_day(target, label, power, iso_utc(datetime.now(UTC)), messages, kept)
                archive_zones.schedule(target, power, label, remaining)
                completed = True
        if completed:
            report.days.append(label)
        if offset > CACHE_DAYS:  # rejouée pour l'historique, pas gardée
            _drop_day(cache / label, keep=still_wanted)
    report.pending_days = len(
        deferred.union(r["day"] for r in archive_zones.pending(conn, names, since, today.isoformat()))
    )
    prune_cache(cache, today, cache_days, keep=still_wanted)
    return report


def _transfer_guard(cache: Path) -> usage.Lease:
    return usage.Lease(cache.with_name(cache.name + ".transfer"), exclusive=True, timeout=0)


def _drop_day(folder: Path, *, keep: Callable[[str], bool] | None = None) -> bool:
    if not folder.is_dir():
        return False
    try:
        with _transfer_guard(folder.parent):
            if keep is not None and keep(folder.name):
                return False
            for item in folder.iterdir():
                item.unlink(missing_ok=True)
            folder.rmdir()
    except (FileNotFoundError, usage.LeaseBusy):
        return False
    except PermissionError as exc:
        if getattr(exc, "winerror", None) not in (32, 33):
            raise
        log.info("archive_prune deferred day=%s", folder.name)
        return False
    return True


class _ArchiveTransferRetired(Exception):
    """The planned file arrived or its last tracked power no longer needs this day."""


def _fetch_day(
    client: HttpClient | None, cache: Path, day: date, report: CatchUpReport, *, still_needed: Callable[[], bool]
) -> list[Path] | None:
    """Les trois fichiers d'une journée, depuis le cache ou l'archive ; None si elle n'est pas encore publiée."""
    urls = [archive_url(day, event) for event in ARCHIVE_EVENTS]
    paths = [cache / day.isoformat() / url.rsplit("/", 1)[1] for url in urls]
    if all(path.is_file() for path in paths):
        return paths
    if client is None:
        return []
    with ExitStack() as leases:
        try:
            # Serialize .part writers. A published sibling stays readable during the transfer.
            leases.enter_context(usage.Lease(cache.with_name(cache.name + ".download"), exclusive=True, timeout=0))
            # Older downloaders and every prune still need this lease exclusively.
            leases.enter_context(usage.Lease(cache.with_name(cache.name + ".transfer"), timeout=0))
        except usage.LeaseBusy:
            return []
        for path, url in zip(paths, urls, strict=True):
            if path.is_file():
                continue
            if not still_needed():
                return []
            partial = path.with_name(path.name + ".part")

            def before_send(target=path):
                if target.is_file() or not still_needed():
                    raise _ArchiveTransferRetired

            try:
                size = client.download(url, partial, before_send=before_send)
            except _ArchiveTransferRetired:
                if path.is_file():
                    continue
                return []
            except HttpError as exc:
                if exc.status == 404:
                    return None
                raise
            if path.is_file():
                partial.unlink(missing_ok=True)
            else:
                partial.replace(path)
            report.downloaded += size
    return paths


def _archive_lines(path: Path, unreadable: set[Path] | None, checks: archive_index.FileChecks | None):
    try:
        with path.open("rb") as stream:
            source = (
                archive_index.FileRead(stream, index_addresses=checks.index_addresses) if checks is not None else None
            )
            with bz2.open(source or stream, "rt", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    yield line, source
            if source is not None:
                checks.finish(path, source)
    except (EOFError, OSError) as exc:
        if unreadable is None:
            raise
        unreadable.add(path)
        log.warning("archive_file unreadable file=%s reason=%s", path.name, type(exc).__name__)


def replay(
    conn: sqlite3.Connection,
    paths: Sequence[Path],
    zone: set[int],
    settings: Settings,
    *,
    should_stop: Callable[[], bool] | None = None,
    writer: ArchiveWriter | None = None,
    scope: archive_zones.ReplayScope | None = None,
    unreadable: set[Path] | None = None,
    checks: archive_index.FileChecks | None = None,
) -> tuple[int, int, bool]:
    """Rejoue des fichiers d'archive EDDN pour les systèmes de `zone` ; renvoie (messages lus, gardés, interrompu)."""
    messages = kept = 0
    batch: list[repo.Op] = []
    day = paths[0].parent.name if paths else "?"
    started = time.monotonic()
    log.info("archive_replay start day=%s files=%d systems=%d", day, len(paths), len(zone))
    cancel = should_stop or (lambda: False)

    def interrupted():
        log.info("archive_replay interrupted day=%s messages=%d kept=%d", day, messages, kept)
        return messages, kept, True

    if cancel():
        return interrupted()
    with closing(ArchiveSamples()) as samples, archive_factions.buffering() as factions:
        current_files = set()

        def apply_packets():
            memberships = {} if scope is not None else None
            admitted = _apply(conn, batch, writer, scope, origins=memberships)
            factions.remember(admitted, memberships)
            batch.clear()

        for path in paths:
            if cancel():
                return interrupted()
            if checks is not None and checks.excludes(conn, path, zone):
                log.info("archive_index absent day=%s file=%s", day, path.name)
                continue
            file_number = factions.file(path, checks)
            received_before = archive_day_end(path)
            for line, source in _archive_lines(path, unreadable, checks):
                messages += 1
                if messages % 256 == 0 and cancel():
                    return interrupted()
                found = _ADDRESS.search(line)
                if found is None:
                    continue
                try:
                    address = int(found.group(1))
                except ValueError:
                    # An integer exceeding Python's input limit cannot name a tracked SQLite address.
                    continue
                if source is not None:
                    source.observe(address)
                if address not in zone:
                    continue
                ops = archive_ops(line, zone, settings, received_before)
                if ops:
                    kept += 1
                for operation, args in ops:
                    if operation is repo.record_pp_archive:
                        samples.add(args[0])
                    else:
                        if operation is repo.record_faction_history:
                            operation, args = factions.record_packet, (*args, file_number)
                        batch.append((operation, args))
                if len(batch) >= BATCH_OPS:
                    apply_packets()
                    if cancel():
                        return interrupted()
            if unreadable is None or path not in unreadable:
                current_files.add(file_number)
        apply_packets()
        if cancel():
            return interrupted()
        state_start = time.monotonic()
        log.info("archive_factions start day=%s changed_factions=%d", day, len(factions.changed))
        rechecked = factions.reconcile(
            conn, lambda ops, origin: _apply(conn, ops, writer, origin), cancel, BATCH_OPS, current_files
        )
        if rechecked is None:
            return interrupted()
        log.info(
            "archive_factions complete day=%s rechecked=%d seconds=%.3f", day, rechecked, time.monotonic() - state_start
        )
        sample_start = time.monotonic()
        sample_count = 0
        log.info("archive_powerplay start day=%s", day)
        for index, (observation, neighbors) in enumerate(samples.ordered()):
            if index % 256 == 0 and cancel():
                return interrupted()
            batch.append((repo.record_pp_archive, (observation, settings.pp_sample_interval_minutes, neighbors)))
            sample_count += 1
            if len(batch) >= BATCH_OPS:
                _apply(conn, batch, writer, scope)
                batch.clear()
                if cancel():
                    return interrupted()
        _apply(conn, batch, writer, scope)
        if cancel():
            return interrupted()
        log.info(
            "archive_powerplay complete day=%s readings=%d seconds=%.3f",
            day,
            sample_count,
            time.monotonic() - sample_start,
        )
    log.info(
        "archive_replay complete day=%s messages=%d kept=%d seconds=%.3f",
        day,
        messages,
        kept,
        time.monotonic() - started,
    )
    return messages, kept, False


def archive_day_end(path: Path) -> datetime:
    """Upper receipt bound of the named UTC archive, including when its header is missing."""
    match = re.fullmatch(r"Journal\.\w+-(\d{4}-\d{2}-\d{2})\.jsonl\.bz2", path.name)
    label = match[1] if match else path.parent.name
    try:
        day = date.fromisoformat(label)
        return datetime.combine(day + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    except (ValueError, OverflowError):
        return datetime.now(UTC)


def archive_stamp(message: dict, header: dict, received_before: datetime, tolerance: float) -> str | None:
    """Keep late reports, bounding the game clock by both the relay and its archive day."""
    stamp = message.get("timestamp")
    if not isinstance(stamp, str):
        return None
    gateway = header.get("gatewayTimestamp")
    if isinstance(gateway, str):
        try:
            received_before = min(received_before, parse_timestamp(gateway))
        except (ValueError, OverflowError):
            pass
    try:
        moment = parse_timestamp(stamp)
        if (moment - received_before).total_seconds() <= tolerance:
            return iso_utc(moment)
    except (ValueError, OverflowError):
        pass
    return None


def archive_ops(
    line: str, zone: set[int], settings: Settings, received_before: datetime | None = None
) -> list[repo.Op]:
    """Opérations d'un message d'archive : état courant des factions s'il est plus récent, historique des
    factions et des conflits, échantillon Powerplay. Hors zone ou hors sujet : rien."""
    try:
        envelope: Any = json.loads(line)
    except ValueError:
        return []
    if not isinstance(envelope, dict):
        return []
    message = envelope.get("message")
    header = envelope.get("header") if isinstance(envelope.get("header"), dict) else {}
    if not isinstance(message, dict) or message.get("event") not in LOCATION_EVENTS or is_legacy(header):
        return []
    address = message.get("SystemAddress")
    if not isinstance(address, int) or isinstance(address, bool) or address not in zone:
        return []
    seen_at = archive_stamp(
        message, header, received_before or datetime.now(UTC), settings.eddn_future_tolerance_seconds
    )
    if seen_at is None:
        return []
    ops: list[repo.Op] = []
    members = message.get("Factions")
    factions = factions_list(message, header.get("gameversion")) if isinstance(members, list) else []
    if factions:
        owner = message.get("SystemFaction") if isinstance(message.get("SystemFaction"), dict) else {}
        controlling = owner.get("Name") if isinstance(owner.get("Name"), str) else None
        complete = roster_names(message) is not None
        owner_reading = faction_controller(message, factions) if complete and controlling else None
        args = (address, factions, seen_at, SOURCE, complete, owner_reading)
        ops.append((repo.set_system_factions, args))
        history = (address, factions, controlling, conflicts_list(message), seen_at, SOURCE, True)
        ops.append((repo.record_faction_history, history))
    gateway = header.get("gatewayTimestamp") if isinstance(header.get("gatewayTimestamp"), str) else None
    observation = pp_observation_from_event(message, source=SOURCE, gateway_at=gateway)
    if observation is not None:
        ops.append((repo.record_pp_archive, (observation, settings.pp_sample_interval_minutes)))
    return ops


def _apply(
    conn: sqlite3.Connection,
    ops: Sequence[repo.Op],
    writer: ArchiveWriter | None = None,
    scope: archive_zones.ReplayScope | None = None,
    *,
    origins: dict[int, set[str]] | None = None,
) -> Sequence[repo.Op]:
    if not ops:
        return ()
    monitor = _batch_monitor.get()
    batch = _BatchTiming() if monitor is not None else None
    phase = batch.phase if batch is not None else nullcontext
    try:
        with _transaction(conn, writer, "observations", batch=batch) as target:
            with phase("admission"):
                admitted = ops if scope is None else scope.admitted(target, ops, origins=origins)
            if batch is not None:
                batch.admitted = len(admitted)
            with phase("apply"):
                repo.apply_many(target, admitted)
        return admitted
    except BaseException:
        if batch is not None and not batch.failed:
            batch.failed = "writer"
        raise
    finally:
        if batch is not None and monitor is not None:
            monitor.info(
                "archive_batch trace=%s batch=%d started_unix_ns=%d offered=%d admitted=%d status=%s failed_phase=%s "
                "begin_ms=%.3f admission_ms=%.3f apply_ms=%.3f commit_ms=%.3f rollback_ms=%.3f",
                monitor.trace,
                next(monitor.numbers),
                batch.started_unix_ns,
                len(ops),
                batch.admitted,
                batch.outcome,
                batch.failed or "-",
                *(batch.durations.get(name, 0.0) for name in ("begin", "admission", "apply", "commit", "rollback")),
            )


def prune_cache(cache: Path, today: date, days: int, *, keep: Callable[[str], bool] | None = None) -> int:
    """Supprime du cache les journées sorties de la fenêtre ; renvoie le nombre de dossiers retirés."""
    if not cache.is_dir():
        return 0
    limit = (today - timedelta(days=days)).isoformat()
    removed = 0
    for folder in cache.iterdir():
        if folder.is_dir() and folder.name < limit:
            removed += int(_drop_day(folder, keep=keep))
    return removed


def status(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Puissances suivies (et naguère suivies), taille de leur zone, journées rejouées, volume d'historique."""
    out: list[dict[str, Any]] = []
    for row in repo.tracked_powers(conn, active_only=False):
        days = sorted(repo.archive_days_done(conn, str(row["power"])))
        out.append(
            {
                "power": row["power"],
                "origin": row["origin"],
                "active": bool(row["active"]),
                "zone_systems": row["zone_systems"],
                "zone_computed_at": row["zone_computed_at"],
                "archive_days": len(days),
                "last_day": days[-1] if days else None,
            }
        )
    return out
