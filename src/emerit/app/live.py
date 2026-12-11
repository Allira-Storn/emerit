# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Suivi temps réel de la partie en cours, à partir des événements retenus par le tailer.

Le même automate que la dérivation des essais (`trials.Deriver`) est alimenté au fil de l'eau : la visite
courante, le honk et le temps de présence, les signaux de carrier, les drops sur RES, la session de minage
(prospections, tonnes raffinées), les ventes et leurs mérites. Le guide s'en sert pour cocher en direct ce
qui vient d'être vérifié, sans attendre la reconstruction des tables dérivées.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any

from emerit import combat, fleet, observed_activity, profile, trials
from emerit.catalog import commodity_symbol
from emerit.config import Settings
from emerit.journal.cargo import (
    LIMPETS,
    CargoSnapshot,
    construction_delivery,
    parse_cargo_snapshot,
    read_cargo_snapshot,
)
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.records import EventRow
from emerit.rules import GameRules

RELEVANT_EVENTS = trials.DERIVED_EVENTS | {"Cargo", "MarketBuy"}
ACTIVITY_CONTEXT_EVENTS = combat.CONTEXT_EVENTS | {"Synthesis"}
# Décision 14 : une session de jeu est en cours quand le jeu ne s'est pas arrêté depuis la dernière position et que le
# dernier événement de journal a moins de quinze minutes. Un horodatage plus en avance que cela sur l'horloge vient
# d'une horloge déréglée : il ne date pas la session (sinon un seul suffisait à ouvrir « Ici » des jours plus tard).
SESSION_RECENT = timedelta(minutes=15)


class LiveTracker:
    """Alimente un `Deriver` en mémoire et en tire l'état courant du joueur."""

    def __init__(self, settings: Settings, rules: GameRules, clock: Callable[[], datetime] | None = None) -> None:
        self.settings = settings
        self.rules = rules
        self.clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._deriver = trials.Deriver(settings, rules)
        self._counter = 0
        self._departure_revision = 0
        self.cargo_count: int | None = None
        self.hold: dict[str, int] | None = None
        self._hold_at: datetime | None = None
        self._hold_file: CargoSnapshot | None = None
        self._hold_file_ordered = False
        self.last_event_at: str | None = None
        # le dernier événement de journal, quel qu'il soit, retenu ou non (musique, messages, équipement…) : il date la
        # session de jeu (écran d'ouverture, décision 14), là où `last_event_at` ne suit que les événements du suivi
        self.last_journal_at: str | None = None
        self.events_seen = 0
        self._activity_context_revision = 0
        self._observed = observed_activity.Snapshot()
        self._rare_ship: tuple[observed_activity.Source, str, int, str, str | None] | None = None
        self._observed_counter = 0
        self._observed_scope = f"live:{id(self)}"
        self._refresh_hold()

    def _refresh_hold(self) -> None:
        """Accept a newer dated ship snapshot; rereading the same file must not undo later deltas."""
        snapshot = read_cargo_snapshot(self.settings.journal_dir / "Cargo.json")
        if snapshot is None or snapshot == self._hold_file:
            return
        if snapshot.at > self.clock() + SESSION_RECENT or (self._hold_at is not None and snapshot.at < self._hold_at):
            return
        self.hold = dict(snapshot.hold)
        self.cargo_count = snapshot.count
        self._hold_at = snapshot.at
        self._hold_file = snapshot
        self._hold_file_ordered = False
        self._observed = observed_activity.receive_cargo(
            self._observed, self.cargo_count, self.hold, self._hold_at, ordered=False
        )

    def set_settings(self, settings: Settings) -> None:
        """Change les réglages (puissance) du suivi et de la dérivation temps réel."""
        self.settings = settings
        self._deriver.settings = settings

    def set_law(self, law: trials.SaleLawLike | None) -> None:
        """Apply the fitted sale law and observed focus days to the live last-sale estimate."""
        with self._lock:
            self._deriver.set_law(law)

    def feed_rows(
        self, rows: Iterable[EventRow], *, source_refs: Iterable[observed_activity.Source | None] | None = None
    ) -> bool:
        """Consomme des événements retenus ; renvoie True si l'un d'eux concerne le suivi."""
        changed = False
        references = iter(source_refs) if source_refs is not None else None
        missing_reference = object()
        with self._lock:
            self._refresh_hold()
            for row in rows:
                self.events_seen += 1
                self._observed_counter += 1
                reference = next(references, missing_reference) if references is not None else None
                if references is not None and (
                    reference is missing_reference
                    or (reference is not None and not isinstance(reference, observed_activity.Source))
                ):
                    self._observed = replace(self._observed, complete=False, revision=self._observed.revision + 1)
                source = (
                    reference
                    if isinstance(reference, observed_activity.Source)
                    else observed_activity.Source(self._observed_scope, self._observed_counter)
                )
                data = observed_activity.payload(row.payload, row.event, row.timestamp, self.clock(), SESSION_RECENT)
                if data is not None:
                    self._observed = observed_activity.receive_context(
                        self._observed,
                        row.event,
                        data,
                        parse_timestamp(row.timestamp),
                        row.system_address,
                        row.star_system,
                        source,
                    )
                    if row.event == "Loadout" and self._observed.context.configuration == source:
                        signature = fleet.travel_signature(data)
                        self._rare_ship = (
                            (
                                source,
                                row.commander_scope,
                                row.fleet_ship_id,
                                signature,
                                fleet.configuration_signature(data),
                            )
                            if row.commander_scope and type(row.fleet_ship_id) is int and signature
                            else None
                        )
                else:
                    self._observed = replace(self._observed, complete=False, revision=self._observed.revision + 1)
                    when = observed_activity.moment(row.timestamp)
                    previous = self._observed.context
                    if (
                        when is not None
                        and when <= self.clock() + SESSION_RECENT
                        and (previous.at is None or when >= previous.at)
                        and row.event
                        in {
                            "Loadout",
                            "LoadGame",
                            "Location",
                            "FSDJump",
                            "CarrierJump",
                            "ShipyardSwap",
                            "ShipyardNew",
                            "ShipyardBuy",
                            "Shutdown",
                            "Died",
                            "GameModeChange",
                            "Synthesis",
                        }
                    ):
                        self._observed = replace(
                            self._observed,
                            context=replace(
                                previous,
                                visit=previous.visit + 1,
                                active=None,
                                capacity=None,
                                configuration=None,
                                at=when,
                            ),
                            revision=self._observed.revision + 1,
                        )
                self._saw(row.timestamp)
                if row.event in ACTIVITY_CONTEXT_EVENTS:
                    self._activity_context_revision += 1
                if row.event not in RELEVANT_EVENTS:
                    continue
                self._counter += 1
                self.last_event_at = row.timestamp
                cargo_admitted = self._cargo_event(row)
                before_departure = self._departure_name_locked()
                self._deriver.feed(
                    {
                        "event_id": self._counter,
                        "timestamp": row.timestamp,
                        "event": row.event,
                        "system_address": row.system_address,
                        "star_system": row.star_system,
                        "payload": row.payload,
                    }
                )
                if self._departure_name_locked() != before_departure:
                    self._departure_revision += 1
                if data is not None:
                    self._receive_observed(row, data, source, cargo_admitted=cargo_admitted)
                changed = True
            if references is not None and next(references, missing_reference) is not missing_reference:
                self._observed = replace(self._observed, complete=False, revision=self._observed.revision + 1)
        return changed

    def _departure_name_locked(self) -> str:
        visit = self._deriver.visit or (self._deriver.visits[-1] if self._deriver.visits else None)
        return profile.departure(None, visit.star_system if visit else None, self.settings, self.rules)[0]

    def departure_revision(self) -> int:
        """Return a monotonic revision of actual effective automatic departure changes."""
        with self._lock:
            return self._departure_revision

    def activity_snapshot(self) -> observed_activity.Snapshot:
        """Return the immutable admission receipt; no file, SQL, replay or projection work."""
        with self._lock:
            return self._observed

    def rare_activity_ship(self) -> tuple[str, int, str, str | None] | None:
        """Receive only the technical identity of the current native loadout from RAM."""
        with self._lock:
            context = self._observed.context
            if self._rare_ship is None or not context.active or context.mode != "MainGame":
                return None
            source, scope, ship_id, signature, configuration = self._rare_ship
            if source != context.configuration or ship_id != context.ship_id:
                return None
            return scope, ship_id, signature, configuration

    def _receive_observed(
        self,
        row: EventRow,
        data: dict[str, Any],
        source: observed_activity.Source,
        *,
        cargo_admitted: bool,
    ) -> None:
        """Read only this feed's native tails, without rerunning a business producer."""
        oa = observed_activity
        at = parse_timestamp(row.timestamp)
        session = self._deriver.session
        if session is None and self._deriver.sessions:
            session = self._deriver.sessions[-1]
        if session is not None:
            started = oa.moment(session.started_at)
            ended = oa.moment(session.ended_at)
            last = oa.moment(session.last_mining_at)
            if started is not None and all(
                value is None or value <= self.clock() + SESSION_RECENT for value in (started, ended, last)
            ):
                receipt = oa.Session(
                    started,
                    ended,
                    last,
                    session.ended_at is None,
                    oa.integer(session.system_address),
                    oa.text(session.vehicle),
                    oa.text(session.end_reason),
                )
                if receipt != self._observed.session:
                    self._observed = replace(self._observed, session=receipt, revision=self._observed.revision + 1)
        if cargo_admitted and self._hold_at == at and self._hold_at <= self.clock() + SESSION_RECENT:
            self._observed = oa.receive_cargo(
                self._observed, self.cargo_count, self.hold, self._hold_at, inventory=row.event == "Cargo"
            )
        if row.event not in oa.ACTION_EVENTS:
            return
        native = None
        admission = "journal" if row.event in oa.JOURNAL_ACTIONS else None
        for name in ("sales", "handins", "bounties", "donations"):
            values = getattr(self._deriver, name)
            if values and values[-1].event_id == self._counter:
                native, admission = values[-1], name
                break
        if row.event in ("MiningRefined", "ProspectedAsteroid", "LaunchDrone"):
            session = self._deriver.session
            if session is not None and session.last_mining_dt == at:
                admission = "session"
        elif row.event == "MarketBuy" or (
            row.event == "ColonisationContribution" and cargo_admitted and construction_delivery(data)
        ):
            admission = "cargo"
        if admission is None or (row.event == "ShipTargeted" and oa.integer(data.get("ScanStage")) != 3):
            return
        raw_symbol = oa.text(data.get("Type"))
        commodity = (
            commodity_symbol(raw_symbol)
            if raw_symbol is not None and row.event in ("MiningRefined", "MarketBuy", "MarketSell")
            else None
        )
        quantity = oa.integer(data.get("Count"))
        if row.event == "MiningRefined":
            quantity = 1 if commodity else None
        if row.event == "ColonisationContribution":
            delivered = construction_delivery(data)
            quantity = sum(delivered.values())
            commodity = next(iter(delivered)) if len(delivered) == 1 else None
        credits = None
        if row.event == "MarketBuy":
            credits = oa.number(data.get("TotalCost"))
        elif row.event == "MarketSell":
            credits = oa.number(data.get("TotalSale"))
        elif row.event == "Bounty":
            credits = oa.number(data.get("TotalReward"))
            if credits != getattr(native, "amount", None):
                credits = None
        elif row.event in ("SellExplorationData", "MultiSellExplorationData"):
            credits = oa.number(data.get("BaseValue"))
        elif row.event == "MissionCompleted" and admission == "donations":
            credits = oa.number(data.get("Donated"))
        elif row.event in oa.JOURNAL_ACTIONS or row.event == "SearchAndRescue":
            credits = oa.number(data.get("Reward", data.get("Amount")))
        if native is not None and admission in {"sales", "handins", "donations"}:
            amount = getattr(native, {"sales": "total_sale", "handins": "credits", "donations": "amount"}[admission])
            if credits != oa.number(amount):
                credits = None
        context = self._observed.context
        if context.at is not None and at < context.at:
            context = oa.Context(address=oa.integer(row.system_address), system=oa.text(row.star_system), at=at)
        elif oa.integer(row.system_address) != context.address and not (
            self._deriver.operation and context.address is None and context.mode is not None
        ):
            context = oa.Context(address=oa.integer(row.system_address), system=oa.text(row.star_system), at=at)
        action = oa.Action(
            row.event,
            at,
            source,
            context,
            admission,
            kind=getattr(native, "kind", None),
            commodity=commodity,
            quantity=quantity,
            credits=credits,
            market_id=oa.integer(data.get("MarketID")),
        )
        self._observed = oa.receive_action(self._observed, action)

    def _cargo_event(self, row: EventRow) -> bool:
        """Replay ship cargo in journal order, separately from mining history and the SRV total.

        A current Cargo.json already includes older events. At equal timestamps, second precision cannot tell
        whether a movement is included: invalidate the total and composition until an ordered Cargo event or a
        newer file reconciles them. Inline Cargo inventories belong to their position in the journal, so subsequent
        deltas in the same second still count. Unknown composition never supplies an invented empty baseline.
        The return value acknowledges only this branch's cargo receipt; it does not change the historical state.
        """
        try:
            data = json.loads(row.payload)
            moment = parse_timestamp(row.timestamp)
        except ValueError:
            return False
        if not isinstance(data, dict) or moment > self.clock() + SESSION_RECENT:
            return False
        if self._hold_file is not None and moment < self._hold_file.at:
            return False
        if self._hold_at is not None and moment < self._hold_at:
            return False
        event, sortie = row.event, self._deriver.sortie
        admitted = False
        if self._hold_file is not None and moment == self._hold_file.at and not self._hold_file_ordered:
            if event == "Cargo" and data.get("Vessel") in (None, "Ship"):
                if parse_cargo_snapshot(data) is not None or self._cargo_tons(data.get("Count")) is not None:
                    self._hold_file_ordered = True
            else:
                transfers = data.get("Transfers")
                movement = (
                    event in ("MarketSell", "MarketBuy")
                    or (event == "ColonisationContribution" and bool(construction_delivery(data)))
                    or (event in ("MiningRefined", "CollectCargo", "EjectCargo", "LaunchDrone") and sortie is None)
                    or (event == "CargoTransfer" and isinstance(transfers, list) and bool(transfers))
                    or (event == "DockSRV" and sortie is not None and sortie.count != 0)
                )
                if movement:
                    self.hold = None
                    self.cargo_count = None
                    self._hold_at = moment
                    return True
        if event == "Cargo":
            if data.get("Vessel") not in (None, "Ship"):
                return False
            snapshot = parse_cargo_snapshot(data)
            if snapshot is not None:
                self.hold = dict(snapshot.hold)
            count = self._cargo_tons(data.get("Count"))
            admitted = snapshot is not None or count is not None
            if snapshot is None and count is not None and count != self.cargo_count:
                # A change missing from our movements makes the old composition unreliable, even if it fits.
                self.hold = None
            if count is not None:
                self.cargo_count = count
            # A bare total cannot invent a composition, or leave more named goods than the entire hold.
            if self.hold is not None and count is not None and sum(self.hold.values()) > count:
                self.hold = None
        elif event == "CargoTransfer":
            transfers = data.get("Transfers")
            if not isinstance(transfers, list):
                return False
            if sortie is None:
                # Carrier transfers are followed by a ship snapshot; their directions differ from SRV transfers.
                self.hold = None
                self.cargo_count = None
                admitted = True
            else:
                for item in transfers:
                    if not isinstance(item, dict):
                        continue
                    count = self._cargo_tons(item.get("Count"))
                    if count is None or count <= 0 or item.get("Direction") not in ("toship", "tosrv"):
                        continue
                    self._cargo_delta(item.get("Type"), count if item["Direction"] == "toship" else -count)
                    admitted = True
        elif event == "ColonisationContribution":
            for symbol, count in construction_delivery(data).items():
                self._cargo_delta(symbol, -count)
                admitted = True
        elif event in ("MarketSell", "MarketBuy"):
            count = self._cargo_tons(data.get("Count"))
            if count is not None:
                admitted = True
                self._cargo_delta(
                    data.get("Type"), count if event == "MarketBuy" else -count, stolen=bool(data.get("StolenGoods"))
                )
        elif event in ("MiningRefined", "CollectCargo", "EjectCargo"):
            if sortie is not None:
                return False
            count = self._cargo_tons(data.get("Count")) if event == "EjectCargo" else 1
            if count is not None:
                # The refinery may report material that never fits aboard; do not invent space for it.
                full = (
                    self._deriver.capacity is not None
                    and self.cargo_count is not None
                    and (self.cargo_count >= self._deriver.capacity)
                )
                if event != "MiningRefined" or not full:
                    admitted = True
                    self._cargo_delta(
                        data.get("Type"), -count if event == "EjectCargo" else count, stolen=bool(data.get("Stolen"))
                    )
        elif event == "LaunchDrone":
            if sortie is not None:
                return False
            self._cargo_delta(LIMPETS, -1)
            admitted = True
        elif event == "DockSRV":
            if sortie is not None and sortie.count != 0:
                # Its total is known, but mined/refined history does not describe its complete current inventory.
                if sortie.count is None:
                    self.cargo_count = None
                else:
                    self._cargo_delta(None, sortie.count)
                self.hold = None
                admitted = True
        elif event in trials.SHIP_EVENTS:
            if event == "LoadGame" and self._deriver.loaded_vehicle(data):
                return False
            ship = str(data.get("Ship") or "").lower()
            hull = data.get("ShipID", ship or None)
            if self._deriver.hull is not None and hull is not None and hull != self._deriver.hull:
                self.hold = None
                self.cargo_count = None
        else:
            return False
        self._hold_at = moment
        return admitted

    @staticmethod
    def _cargo_tons(value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    def _cargo_delta(self, symbol: Any, change: int, *, stolen: bool = False) -> None:
        """Apply a dated movement without treating an unknown inventory as an empty one."""
        if self.cargo_count is not None:
            self.cargo_count = max(0, self.cargo_count + change)
        name = commodity_symbol(str(symbol or ""))
        if self.hold is None or not name or name == LIMPETS or stolen:
            return
        count = self.hold.get(name, 0) + change
        if count > 0:
            self.hold[name] = count
        else:
            self.hold.pop(name, None)

    def _saw(self, stamp: str | None) -> bool:
        """Retient l'horodatage le plus récent (ISO UTC, comparable comme texte), sauf s'il est trop en avance sur
        l'horloge (`SESSION_RECENT`) ; vrai s'il avance. À appeler sous `_lock`."""
        if not stamp or (self.last_journal_at is not None and stamp <= self.last_journal_at):
            return False
        try:
            if parse_timestamp(stamp) > self.clock() + SESSION_RECENT:
                return False
        except ValueError:
            return False
        self.last_journal_at = stamp
        return True

    def saw(self, stamp: str | None) -> bool:
        """Une ligne de journal lue sans être retenue (le lecteur la signale, `JournalTailer.on_seen`) : elle date la
        session comme les autres ; vrai si le dernier événement de journal avance."""
        with self._lock:
            return self._saw(stamp)

    def seed_from_database(self, conn: sqlite3.Connection, *, limit: int = 3000) -> int:
        """Rejoue les derniers événements retenus déjà en base, pour connaître le système courant sans
        attendre un nouveau saut. Renvoie le nombre d'événements rejoués.

        Les derniers par l'horodatage, pas par le numéro en base : une relecture des journaux (de nouveaux événements
        retenus) ajoute d'anciens événements avec de grands numéros, et l'écran Ici te plaçait alors au lancement
        suivant dans un système quitté depuis dix jours (vérification du 04/10/2026)."""
        names = sorted(RELEVANT_EVENTS)
        placeholders = ", ".join("?" for _ in names)
        rows = conn.execute(
            "SELECT event_id, timestamp, event, system_address, star_system, market_id, body_id, payload"
            f" FROM journal_events WHERE event IN ({placeholders}) ORDER BY timestamp DESC,"
            " file_id DESC, line_no DESC, event_id DESC LIMIT ?",
            [*names, limit],
        ).fetchall()
        bounded = len(rows) >= limit
        # la capacité de soute vient du dernier Loadout, qui peut précéder la fenêtre rejouée : on le rejoue d'abord
        loadout = conn.execute(
            "SELECT event_id, timestamp, event, system_address, star_system, market_id, body_id, payload"
            " FROM journal_events WHERE event = 'Loadout' ORDER BY timestamp DESC, event_id DESC LIMIT 1"
        ).fetchone()
        if (
            loadout is not None
            and rows
            and (loadout["timestamp"], loadout["event_id"])
            < (
                rows[-1]["timestamp"],
                rows[-1]["event_id"],
            )
        ):
            rows = [*rows, loadout]
        events = [
            EventRow(
                line_no=0,
                byte_offset=0,
                timestamp=row["timestamp"],
                event=row["event"],
                system_address=row["system_address"],
                star_system=row["star_system"],
                market_id=row["market_id"],
                body_id=row["body_id"],
                payload=row["payload"],
            )
            for row in reversed(rows)
        ]
        self.feed_rows(
            events,
            source_refs=(
                observed_activity.Source("sql", int(row["event_id"]), (int(row["event_id"]),)) for row in reversed(rows)
            ),
        )
        # le dernier événement retenu, de toute sorte, sauf ceux datés trop loin dans l'avenir (horloge déréglée) ;
        # index sur l'horodatage : une lecture, même sur une grosse base
        bound = iso_utc(self.clock() + SESSION_RECENT)
        latest = conn.execute(
            "SELECT timestamp FROM journal_events WHERE timestamp <= ? ORDER BY timestamp DESC LIMIT 1", (bound,)
        ).fetchone()
        with self._lock:
            self._saw(latest[0] if latest is not None else None)
            if events:
                # The native startup window does not replay every retained hull/configuration anchor.
                # Keep historical receipts, but require a newly received live anchor for current certainty.
                context = self._observed.context
                if context.configuration is None or context.configuration.scope == "sql":
                    context = replace(
                        context, ship=None, ship_id=None, configuration=None, configuration_at=None, capacity=None
                    )
                self._observed = replace(
                    self._observed, context=context, complete=False, revision=self._observed.revision + 1
                )
            if bounded:
                self._observed = replace(self._observed, complete=False, revision=self._observed.revision + 1)
        return len(events)

    @classmethod
    def last_system(
        cls,
        conn: sqlite3.Connection,
        settings: Settings,
        rules: GameRules,
        clock: Callable[[], datetime] | None = None,
    ) -> str | None:
        """Le dernier système relevé dans tes journaux en base, tel que la fenêtre le connaît à son ouverture : les
        mêmes événements, rejoués de même (`seed_from_database`). La ligne de commande en fait ta position pour ton
        point de départ (`profile.departure`) ; None sans événement."""
        tracker = cls(settings, rules, clock)
        tracker.seed_from_database(conn)
        current = tracker.snapshot(tracker.clock()).get("star_system")
        return str(current) if current else None

    def feed_events(self, events: Iterable[dict[str, Any]]) -> bool:
        """Variante pour des événements déjà décodés (tests, rejeu) : le système est celui de l'événement."""
        rows = []
        for ev in events:
            address = ev.get("SystemAddress")
            rows.append(
                EventRow(
                    line_no=0,
                    byte_offset=0,
                    timestamp=str(ev.get("timestamp", "")),
                    event=str(ev.get("event", "")),
                    system_address=address if isinstance(address, int) and not isinstance(address, bool) else None,
                    star_system=ev.get("StarSystem") if isinstance(ev.get("StarSystem"), str) else None,
                    market_id=None,
                    body_id=None,
                    payload=json.dumps(ev, ensure_ascii=False),
                )
            )
        return self.feed_rows(rows)

    # --- état courant ---------------------------------------------------------------------------------

    def sortie(self) -> dict[str, Any] | None:
        """La sortie du véhicule planétaire en cours, sans le reste de l'état : son véhicule, son lancement, le système
        où elle a lieu (la portée des foreuses en direct, D229). None hors sortie."""
        with self._lock:
            sortie = self._deriver.sortie
            if sortie is None:
                return None
            visit = self._deriver.visit
            return {
                "vehicle": sortie.vehicle,
                "launched_at": sortie.launched_at,
                "system_address": visit.system_address if visit is not None else None,
                "body": sortie.body_name,
            }

    def try_markets_hold(self, *, max_entries: int, max_chars: int) -> tuple[tuple[str, int], ...] | None:
        """Copy a bounded hold without waiting, or refuse uncertain inputs.

        The empty tuple follows the existing Markets value for an unknown or
        empty hold; it does not assert that the player's cargo is known empty.
        """
        if type(max_entries) is not int or type(max_chars) is not int or min(max_entries, max_chars) < 0:
            raise ValueError("Invalid hold limits")
        if not self._lock.acquire(blocking=False):
            return None
        try:
            hold = self.hold
            if hold is None:
                return ()
            if type(hold) is not dict or len(hold) > max_entries:
                return None
            items = tuple(hold.items())
        finally:
            self._lock.release()
        values: dict[str, int] = {}
        chars = 0
        for key, tons in items:
            if not isinstance(tons, int):
                continue
            if type(tons) not in (int, bool):
                return None
            if tons <= 0:
                continue
            if type(key) not in (str, int, bool):
                return None
            try:
                item = str(key)
            except (ValueError, OverflowError):
                return None
            chars += len(item)
            if chars > max_chars:
                return None
            values[item] = int(tons)
        return tuple(sorted(values.items()))

    def snapshot(self, now: datetime | None = None) -> dict[str, Any]:
        """État courant sérialisable : système, visite, vérifications en cours, session, dernière vente."""
        moment = now if now is not None else self.clock()
        with self._lock:
            deriver = self._deriver
            in_game = deriver.visit is not None
            visit = deriver.visit or (deriver.visits[-1] if deriver.visits else None)
            session = deriver.session
            if session is None and deriver.sessions and visit is not None:
                last = deriver.sessions[-1]
                session = last if last.visit_id == visit.visit_id else None
            vehicle = self._vehicle_state(deriver, session)
            state: dict[str, Any] = {
                "at": iso_utc(moment),
                "last_event_at": self.last_event_at,
                "last_journal_at": self.last_journal_at,
                "events_seen": self.events_seen,
                "activity_context_revision": self._activity_context_revision,
                "cargo_count": self.cargo_count,
                "vehicle": vehicle,
                "hold": dict(self.hold) if self.hold else None,
                "hold_known": self.hold is not None,
                # tonnes en soute rendues sans mérite par la raffinerie : à quai, ou après soute pleine
                "quay_cargo": {k: v for k, v in deriver.quay_cargo.items() if v > 0},
                "backlog_cargo": {k: v for k, v in deriver.backlog_cargo.items() if v > 0},
                "ship": deriver.ship,
                "mined_here": self._mined_here(deriver, visit),
                "in_game": in_game,
                "system_address": visit.system_address if visit else None,
                "star_system": visit.star_system if visit else None,
                "controlling_power": visit.controlling_power if visit else None,
                "powerplay_state": visit.powerplay_state if visit else None,
                "arrived_at": visit.arrived_at if visit else None,
                "docked": (visit.docked[-1] if visit and visit.docked and deriver.station else None),
                "visit": self._visit_state(visit, moment) if visit else None,
                "session": self._session_state(session, moment) if session else None,
                # la dernière vente de la visite, avec tout son amarrage : jamais celle d'un autre système (décision 16)
                "docking_sales": self._docking_sales(deriver, visit, moment),
                "goals": list(deriver.goals.values()),
            }
        return state

    def _visit_state(self, visit: trials.Visit, moment: datetime) -> dict[str, Any]:
        verification = self.rules.verification
        dwell = None
        carrier = "inconnu"
        if visit.carrier_seen_at:
            carrier = "présent"
        elif visit.honk_at:
            try:
                dwell = int((moment - parse_timestamp(visit.honk_at)).total_seconds())
            except ValueError:
                dwell = None
            if dwell is not None and dwell >= verification.carrier_absence_min_dwell_seconds:
                carrier = "absent"
            else:
                carrier = "en cours"
        elif not verification.carrier_absence_requires_honk:
            carrier = "en cours"
        drops = [dict(d) for d in visit.res_drop_list]
        return {
            "honk_at": visit.honk_at,
            "dwell_seconds": dwell,
            "dwell_required_seconds": verification.carrier_absence_min_dwell_seconds,
            "carrier_status": carrier,
            "carrier_seen_at": visit.carrier_seen_at,
            "carrier_name": visit.carrier_name,
            "res_classes": list(visit.res_classes),
            "res_drops": drops,
            "docked": list(visit.docked),
            "cycle_id": visit.cycle_id,
        }

    def _vehicle_state(self, deriver: trials.Deriver, session: trials.Session | None) -> dict[str, Any] | None:
        """La sortie du véhicule en cours : sa soute, celle du vaisseau, la place qui reste à bord pour lui (le Rhino ne
        s'amarre qu'avec ce que la soute du vaisseau peut prendre, `[mining.rhino] dock_fits_ship_hold`), ses foreuses
        lues jusqu'ici, l'instant où le vaisseau et lui portaient ensemble ce que la soute du vaisseau peut prendre et
        le minerai déjà largué. None hors sortie."""
        sortie = deriver.sortie
        if sortie is None:
            return None
        rhino = self.rules.rhino
        mining = bool(
            session is not None
            and deriver.visit is not None
            and not session.end_reason
            and session.visit_id == deriver.visit.visit_id
            and session.vehicle == sortie.vehicle
            and session.started_at
            and session.started_at == sortie.segment_started_at
        )
        rigs = None
        if mining and session is not None:
            starts = list(session.collection_starts)
            if session.burst_start is not None and session.burst_tons >= rhino.full_collection_tons:
                starts.append(session.burst_start)
            gaps = [(b - a).total_seconds() / 60.0 for a, b in zip(starts, starts[1:], strict=False)]
            rigs = rhino.rigs(gaps)
        room = None
        if (
            rhino.dock_fits_ship_hold
            and deriver.capacity is not None
            and self.cargo_count is not None
            and sortie.count is not None
        ):
            room = deriver.capacity - self.cargo_count - sortie.count
        return {
            "vehicle": sortie.vehicle,
            "launched_at": sortie.launched_at,
            "segment_started_at": sortie.segment_started_at,
            "count": sortie.count,
            "capacity": sortie.capacity,
            "ship_count": self.cargo_count,
            "ship_capacity": deriver.capacity,
            "room": room,
            "rigs": rigs,
            "rig_tons": rhino.rig_chunks,
            "hold_full_at": session.hold_full_at if mining and session is not None else None,
            "ejected": dict(session.ejected) if mining and session is not None else {},
            "session_started_at": session.started_at if mining and session is not None else None,
        }

    @staticmethod
    def _session_state(session: trials.Session, moment: datetime) -> dict[str, Any]:
        try:
            end = parse_timestamp(session.last_mining_at) if session.last_mining_at else moment
            duration = int((end - parse_timestamp(session.started_at)).total_seconds())
        except ValueError:
            duration = 0
        aggregate = session.prospect_events
        aligned = aggregate.events == session.prospected
        materials: dict[str, dict[str, Any]] = {}
        observations: dict[str, dict[str, Any]] = {}
        names = aggregate.materials.keys() | session.prospect_summary.keys()
        for name in names:
            item = aggregate.materials.get(name)
            cores = int(session.prospect_summary.get(name, {}).get("motherlode", 0))
            known = item.known_events if item is not None else 0
            positive = item.positive_events if item is not None else 0
            unknown = item.unknown_named_events if item is not None else 0
            mean: float | None = None
            if item is not None and known:
                mean = float(Fraction(item.known_sum_units, (1 << 1074) * known))
                if item.known_sum_units and mean == 0.0:
                    mean = None  # A positive exact mean underflowed; it is not a measured zero.
            presence = aggregate.presence(name) if aligned else None
            share = aggregate.mass_fraction(name) if aligned else None
            maximum = item.known_max if item is not None else None
            observations[name] = {
                "known_events": known,
                "positive_events": positive,
                "unknown_named_events": unknown,
                "mean_known": mean,
                "maximum": maximum,
                "presence": presence,
                "mass_fraction": share,
                "cores": cores,
            }
            # Keep the old consumer shape only where every event is covered and
            # both displayed quantities are representable. A mention is never a hit.
            if presence is not None and share is not None and mean is not None:
                materials[name] = {
                    "hits": positive,
                    "mean": mean,
                    "max": maximum,
                    "share": share,
                    "cores": cores,
                }
        return {
            "body_name": session.body_name,
            "res_class": session.res_class,
            "threat": session.threat,
            "started_at": session.started_at,
            "last_mining_at": session.last_mining_at,
            "open": session.end_reason == "",
            "duration_s": duration,
            "tons": session.tons,
            "refined": dict(session.refined),
            "tons_per_hour": trials.tons_per_hour(session.tons, duration),
            "prospected": session.prospected,
            "prospectors": session.prospectors,
            "collectors": session.collectors,
            "materials": materials,
            "prospect_events": {
                "source": "live",
                "events": aggregate.events,
                "unattributable_events": aggregate.unattributable_events,
                "aligned": aligned,
                "materials": observations,
            },
            "vehicle": session.vehicle,
            "ejected": dict(session.ejected),
            "hold_full_at": session.hold_full_at,
        }

    @staticmethod
    def _mined_here(deriver: trials.Deriver, visit: trials.Visit | None) -> dict[str, int] | None:
        """Tonnes extraites dans le système courant pendant cette visite, par marchandise, moins ce qui y est vendu."""
        if visit is None:
            return None
        mined: dict[str, int] = {}
        sessions = [*deriver.sessions, *([deriver.session] if deriver.session is not None else [])]
        for session in sessions:
            if session.visit_id == visit.visit_id:
                for commodity, tons in session.refined.items():
                    mined[commodity] = mined.get(commodity, 0) + int(tons)
        for sale in deriver.sales:
            if sale.visit_id == visit.visit_id and sale.commodity in mined:
                mined[sale.commodity] = max(0, mined[sale.commodity] - int(sale.tons))
        return mined

    @staticmethod
    def _docking_sales(deriver: trials.Deriver, visit: trials.Visit | None, now: datetime) -> dict[str, Any] | None:
        """Les ventes du dernier amarrage où tu as vendu pendant cette visite : même marché, depuis l'amarrage qui les
        précède. Une cale se vend souvent en plusieurs fois (une tonne, deux, puis le reste ; la raffinerie qui sort
        son reliquat à quai) : la ligne « Dernière vente » les résume ensemble. None sans vente dans la visite."""
        if visit is None:
            return None
        sales = [sale for sale in deriver.sales if sale.visit_id == visit.visit_id]
        if not sales:
            return None
        last = sales[-1]
        # l'amarrage de la dernière vente ; faute de l'avoir vu (rejeu commencé à quai), toute la visite à ce marché
        docked_at = max(
            (
                str(d.get("at") or "")
                for d in visit.docked
                if d.get("market_id") == last.market_id and str(d.get("at") or "") <= last.sold_at
            ),
            default="",
        )
        chosen = [s for s in sales if s.market_id == last.market_id and s.sold_at >= docked_at]
        for sale in chosen:
            # avec la loi du moment : elle a pu être posée ou réajustée depuis la vente (`set_law`)
            if sale.mined or deriver.resold_cheap(sale):
                sale.expected_merits, sale.expected_focused = deriver.expectation(sale)
        return {
            "system_address": last.system_address,
            "star_system": last.star_system,
            "market_id": last.market_id,
            "station_name": last.station_name,
            "docked_at": docked_at or None,
            "sold_at": last.sold_at,
            "sales": deriver.live_sale_rows(chosen, now),
        }
