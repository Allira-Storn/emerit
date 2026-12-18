# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Vues du noyau pour l'interface : dictionnaires sérialisables, calculés sur une connexion en lecture.

Aucune vue n'écrit en base ; les tables dérivées et les candidats sont produits par les tâches du moteur.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

from emerit import (
    applied_rules,
    catalog,
    contribution,
    market_law,
    market_selection,
    mining_loops,
    rank_prose,
    ranking_admission,
    ranking_filters,
    rare_identity,
    sheet,
    ship_role_reader,
    terms,
    trials,
)
from emerit import candidates as candidate_engine
from emerit import rules as rules_module
from emerit.app import local_activities, navigation_trace
from emerit.app.mining_inputs import remote_mining_inputs
from emerit.app.present import (
    ACTIVITY_CHOICES,
    CARRIER_ORDER,
    DEFAULT_SORT,
    STATUS_ORDER,
    CandidateFilter,
    SortSpec,
    commodity_name,
    verif_letters,
)
from emerit.bgs import state_key
from emerit.config import Settings
from emerit.i18n import Lang
from emerit.powerplay import canonical_power, cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.rules import GameRules
from emerit.storage import repo, schema

CANDIDATE_JSON_FIELDS = ("reasons", "checklist", "evidence")
# Champs du candidat rangés dans `evidence` par `Candidate.as_row` (la table n'a pas de colonne dédiée).
CANDIDATE_EVIDENCE_FIELDS = (
    "best_share",
    "best_prior",
    "best_hotspot",
    "best_method",
    "prospected",
    "prospect_summary",
    "mining_methods",
    "site_kind",
    "site_label",
    "planetary_summary",
    "site_names",
    "body_classes",
    "site_body_class",
    "landable_bodies",
    "locations_seen",
    "merit_score",
    "merits_per_hour_est",
    "score_confidence",
    # l'activité retenue et le détail de chacune : sans elles, la colonne « À faire » reste vide et
    # l'infobulle du score dit « aucune activité ne paie ici » (relevé par l'utilisateur le 22/09/2026)
    "best_activity",
    "best_activity_label",
    "activity_scores",
    "chosen_activities",
    "pp_activity",
    "bonus",
    "frontline_distance_ly",
    "frontline_system",
    "frontline_state",
    "population",
    "ssp",
    "bfp",
    "penalties_observed_at",
    "stale_penalties",
    "ssp_estimated",
    "bfp_estimated",
    "penalty_readings",
    "penalties_apply",
    "vulnerability",
    "ethos",
    "system_factor",
    "best_merits_per_ton",
    "system_factor_estimated",
    "system_factor_detail",
    "system_factor_max",
    "system_factor_max_focused",
    "system_factor_max_label",
    "sales_ratio",
    "sales_samples",
    "sales_stale",
    "donation_ratio",
    "donation_samples",
    "controlling_faction",
    "faction_state",
    "faction_states",
    "economy",
    "station_state",
    "station_states",
    "station_state_at",
    "station_faction",
    "station_economy",
    "station_status",
    "state_prices",
    "cargo_capacity",
    "mining_capacity",
    "capacity_source",
    "security",
    "faction_pending_states",
    "hotspot_list",
    "hotspot_best",
    "overlaps",
    "overlap_best",
    # la source et la date du meilleur niveau de RES : l'infobulle de la colonne RES les dit (elle disait « source ? »
    # pour toute ligne relue en base, seul `res_level` ayant sa colonne)
    "res_source",
    "res_seen_at",
)


def _loads(value: Any, default: Any) -> Any:
    if not isinstance(value, str):
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


_ANY_CANDIDATE_PROJECTION = object()


def _decode_candidate(
    row: sqlite3.Row, *, projection_version: int | None | object = _ANY_CANDIDATE_PROJECTION, ship_catalogue=None
) -> dict[str, Any]:
    data = dict(row)
    live = data.pop("distance_live", None)  # distance recalculée depuis le lieu de départ du moment
    if live is not None:
        data["distance_ly"] = round(float(live), 1)
    for name in CANDIDATE_JSON_FIELDS:
        data[name] = _loads(data.get(name), [] if name != "evidence" else {})
    evidence = data["evidence"] if isinstance(data["evidence"], dict) else {}
    received_projection = repo.candidate_projection_version(evidence)
    if projection_version is not _ANY_CANDIDATE_PROJECTION and received_projection != projection_version:
        raise repo.CandidateWriteError("Candidate row projection differs from its run")
    repo.receive_alternative_roles(evidence, expand=True)
    if isinstance(evidence.get("mining_ship_options"), dict):
        evidence["mining_ship_options"] = candidate_engine.recorded_ship_options(
            evidence["mining_ship_options"], ship_catalogue
        )
    data["verified"] = evidence.get("verified") or []
    data["site_summary"] = evidence.get("site_summary")
    data["community_goal"] = evidence.get("community_goal")
    data["alternatives"] = evidence.get("alternatives") or []
    data["ring_classes"] = evidence.get("ring_classes") or []
    trial = evidence.get("trials") or {}
    data["trials"] = trial.get("sessions", 0) if isinstance(trial, dict) else 0
    data["merits_per_ton"] = trial.get("merits_per_ton") if isinstance(trial, dict) else None
    data["tons_per_hour"] = trial.get("tons_per_hour") if isinstance(trial, dict) else None
    for name in CANDIDATE_EVIDENCE_FIELDS:
        data[name] = evidence.get(name)
    data["mining_methods"] = data.get("mining_methods") or ["laser"]
    data["prospected"] = int(data.get("prospected") or 0)
    data["landable_bodies"] = int(data.get("landable_bodies") or 0)
    data["locations_seen"] = int(data.get("locations_seen") or 0)
    return data


def candidates_view(conn: sqlite3.Connection) -> dict[str, Any]:
    """Dernière table de candidats enregistrée, lignes décodées, plus les paramètres de l'exécution."""
    run = repo.latest_candidate_run(conn)
    if run is None:
        return {"run": None, "rows": []}
    run_data = dict(run)
    run_data["parameters"] = _loads(run_data.get("parameters"), {})
    projection_version = repo.candidate_projection_version(run_data["parameters"])
    ship_catalogue = candidate_engine.received_ship_catalogue(
        run_data["parameters"].get(candidate_engine.FLEET_CATALOGUE_PARAMETER)
    )
    rows = [
        _decode_candidate(row, projection_version=projection_version, ship_catalogue=ship_catalogue)
        for row in repo.latest_candidates(conn, int(run["run_id"]))
    ]
    return {"run": run_data, "rows": rows}


def activity_ranges(conn: sqlite3.Connection) -> dict[str, tuple[float, float, float, int]]:
    """Ce que chaque activité rapporte sur la dernière table : (plancher, médiane, plafond, systèmes).

    C'est la fourchette de ce qu'Emerit a réellement estimé, système par système — pas une promesse
    tirée d'une moyenne : elle dit du même coup si l'activité vaut partout pareil ou pas du tout."""
    run = repo.latest_candidate_run(conn)
    if run is None:
        return {}
    values: dict[str, list[float]] = {}
    for row in repo.activity_estimates(conn, int(run["run_id"])):
        values.setdefault(str(row["activity"]), []).append(float(row["merits_per_hour"]))
    ranges: dict[str, tuple[float, float, float, int]] = {}
    for key, found in values.items():
        found.sort()
        ranges[key] = (found[0], median(found), found[-1], len(found))
    return ranges


def resolve_local(conn: sqlite3.Connection, name: str) -> tuple[int, str] | None:
    """Adresse et nom d'un système connu localement (systèmes vus, sites importés), sans réseau."""
    row = repo.system_by_name(conn, name)
    if row is not None:
        return int(row["system_address"]), str(row["name"] or name)
    site = conn.execute(
        "SELECT system_address, system_name FROM site_catalog WHERE system_name = ? COLLATE NOCASE"
        " AND system_address IS NOT NULL LIMIT 1",
        (name,),
    ).fetchone()
    if site is not None:
        return int(site[0]), str(site[1])
    return None


_REMOTE_QUOTE_FIELDS = (
    "obs_id",
    "market_id",
    "commodity",
    "buy_price",
    "sell_price",
    "supply",
    "demand",
    "observed_at",
    "last_confirmed_at",
    "source",
)


def _remote_native_sale_guard(
    conn: sqlite3.Connection, expected: Any, now: datetime, *, power: str | None = None
) -> dict[str, Any]:
    """Recheck one personal sale without disclosing its payload or commander scope."""
    unknown: dict[str, Any] = {"status": "unknown", "identity": None}
    if not isinstance(expected, Mapping):
        return unknown
    quote, scope, system = expected.get("quote"), expected.get("scope"), expected.get("system_address")
    proof, receipt, current = expected.get("proof"), expected.get("receipt"), expected.get("current_personal")
    if not isinstance(quote, Mapping) or quote.get("source") != "native_personal_sale":
        return unknown
    sale, market, symbol, price = (quote.get(key) for key in ("sale_event_id", "market_id", "commodity", "price"))
    if (
        any(type(value) is not int or not 0 < value < (1 << 63) for value in (sale, market, system, price))
        or not isinstance(symbol, str)
        or not symbol
        or not symbol.isascii()
        or catalog.commodity_symbol(symbol) != symbol
        or not isinstance(scope, str)
        or len(scope) != 64
    ):
        return unknown
    identity = {"sale_event_id": sale, "market_id": market, "commodity": symbol}
    unknown = {"status": "unknown", "identity": identity}
    try:
        if not all(isinstance(value, Mapping) for value in (proof, receipt, current)):
            return unknown
        dock = proof.get("dock_event_id")
        quantity = proof.get("quantity")
        ship_key = receipt.get("ship_key")
        db_identity = receipt.get("database_identity")
        fingerprint = receipt.get("fingerprint")
        if (
            proof.get("version") != "native_sale_1"
            or any(type(proof.get(key)) is not int for key in ("sale_event_id", "system_address", "market_id", "price"))
            or proof.get("sale_event_id") != sale
            or proof.get("system_address") != system
            or proof.get("market_id") != market
            or proof.get("commodity") != symbol
            or proof.get("price") != price
            or proof.get("observed_at") != quote.get("observed_at")
            or proof.get("scope") != scope
            or type(dock) is not int
            or not 0 < dock < (1 << 63)
            or dock == sale
            or type(quantity) is not int
            or quantity <= 0
            or receipt.get("version") != "rare_personal_1"
            or not isinstance(ship_key, (tuple, list))
            or len(ship_key) != 4
            or ship_key[1] != scope
            or not isinstance(power, str)
            or not power
            or receipt.get("power") != power
            or not isinstance(db_identity, (tuple, list))
            or len(db_identity) != 2
            or any(type(value) is not int or value < 0 for value in db_identity)
            or type(receipt.get("database_generation")) is not int
            or receipt["database_generation"] < 0
            or not isinstance(fingerprint, str)
            or not fingerprint
            or current.get("ready") is not True
            or any(
                type(receipt.get(key)) is not int
                or type(current.get(key)) is not int
                or receipt[key] < 0
                or receipt[key] != current[key]
                for key in ("source_revision", "personal_revision")
            )
        ):
            return unknown
        db_rows = conn.execute("PRAGMA database_list").fetchall()
        main_paths = [row[2] for row in db_rows if row[1] == "main" and isinstance(row[2], str) and row[2]]
        if len(main_paths) != 1:
            return unknown
        info = Path(main_paths[0]).stat()
        if (info.st_dev, info.st_ino) != tuple(db_identity) or repo.get_meta(conn, trials.META_KEY) != fingerprint:
            return unknown
        at = parse_timestamp(quote.get("observed_at"))
        received_at = parse_timestamp(receipt.get("observed_at"))
        if at is None or received_at is None or at > received_at or received_at > now:
            return unknown
        sale_rows = conn.execute(
            "SELECT j.event,j.timestamp,j.system_address,j.market_id,j.commander_scope,"
            "CASE WHEN length(CAST(j.payload AS BLOB))<=1048576 THEN j.payload ELSE NULL END AS payload,"
            "s.system_address AS sale_system,s.market_id AS sale_market,s.commodity,s.tons,s.total_sale "
            "FROM journal_events j LEFT JOIN sales s ON s.event_id=j.event_id WHERE j.event_id=? LIMIT 2",
            (sale,),
        ).fetchmany(2)
        if len(sale_rows) != 1 or sale_rows[0]["payload"] is None:
            return unknown
        row = sale_rows[0]
        # Match the native observation owner's strict JSON admission.
        from emerit.rare_local import _reject_constant, _unique_members

        body = json.loads(row["payload"], parse_constant=_reject_constant, object_pairs_hook=_unique_members)
        if not isinstance(body, dict):
            return unknown
        count = body.get("Count")
        if (
            type(count) is not int
            or count <= 0
            or count != quantity
            or any(type(body.get(key)) is not int for key in ("MarketID", "SellPrice", "TotalSale"))
            or market_law.sale_legality(body, row["timestamp"]) is not True
        ):
            return unknown
        dock_row = conn.execute(
            "SELECT event,timestamp,system_address,market_id,commander_scope,"
            "CASE WHEN length(CAST(payload AS BLOB))<=1048576 THEN payload ELSE NULL END AS payload "
            "FROM journal_events WHERE event_id=?",
            (dock,),
        ).fetchone()
        if dock_row is None or dock_row["payload"] is None:
            return unknown
        dock_body = json.loads(dock_row["payload"], parse_constant=_reject_constant, object_pairs_hook=_unique_members)
        from emerit.rare_nearby import _known_fixed_type

        if (
            not isinstance(dock_body, dict)
            or dock_row["event"] != "Docked"
            or parse_timestamp(dock_row["timestamp"]) >= at
            or dock_row["commander_scope"] != scope
            or dock_row["system_address"] not in (None, system)
            or dock_row["market_id"] not in (None, market)
            or type(dock_body.get("MarketID")) is not int
            or dock_body["MarketID"] != market
            or not _known_fixed_type(dock_body.get("StationType"))
            or catalog.classify_station(
                dock_body.get("StationType"),
                dock_body.get("StationName") if isinstance(dock_body.get("StationName"), str) else None,
                market_id=market,
            )[0]
        ):
            return unknown
        same = (
            row["event"] == "MarketSell"
            and parse_timestamp(row["timestamp"]) == at
            and row["system_address"] in (None, system)
            and row["sale_system"] == system
            and row["market_id"] in (None, market)
            and row["sale_market"] == body.get("MarketID") == market
            and row["commander_scope"] == scope
            and catalog.commodity_symbol(str(row["commodity"] or "")) == symbol
            and catalog.commodity_symbol(str(body.get("Type") or "")) == symbol
            and body.get("SellPrice") == price
            and body.get("TotalSale") == row["total_sale"] == price * count
            and row["tons"] == count
        )
        return {"status": "unchanged" if same else "changed", "identity": identity}
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError, RecursionError):
        return unknown


def _remote_quote_guard(conn: sqlite3.Connection, expected: Any, now: datetime | None) -> dict[str, Any]:
    """Compare one previously admitted quote inside the guide's read snapshot."""
    unknown: dict[str, Any] = {"status": "unknown", "identity": None}
    if (
        not isinstance(expected, Mapping)
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
    ):
        return unknown
    market, commodity, observation = expected.get("market_id"), expected.get("commodity"), expected.get("obs_id")
    if (
        type(market) is not int
        or not 0 < market < (1 << 63)
        or type(observation) is not int
        or not 0 < observation < (1 << 63)
        or not isinstance(commodity, str)
        or not commodity
        or len(commodity) > 128
        or not commodity.isascii()
        or commodity != commodity.casefold()
    ):
        return unknown
    identity = {"market_id": market, "commodity": commodity, "obs_id": observation}
    unknown = {"status": "unknown", "identity": identity}
    if any(field not in expected for field in _REMOTE_QUOTE_FIELDS):
        return unknown
    for key in ("buy_price", "sell_price", "supply", "demand"):
        value = expected[key]
        if value is not None and (type(value) is not int or value < 0):
            return unknown
    for key in ("observed_at", "last_confirmed_at", "source"):
        value = expected[key]
        if value is not None and (not isinstance(value, str) or not value or len(value) > 256):
            return unknown
    if expected["observed_at"] is None or expected["source"] is None:
        return unknown

    def instant(value: Any) -> datetime | None:
        if not isinstance(value, str) or len(value) > 64 or "T" not in value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None or parsed > now:
                return None
            return parsed
        except (TypeError, ValueError, OverflowError):
            return None

    original_at = instant(expected["observed_at"])
    original_confirmed = instant(expected["last_confirmed_at"]) if expected["last_confirmed_at"] is not None else None
    if original_at is None or (
        expected["last_confirmed_at"] is not None and (original_confirmed is None or original_confirmed < original_at)
    ):
        return unknown
    try:
        rows = conn.execute(
            "SELECT obs_id,market_id,commodity,buy_price,sell_price,supply,demand,observed_at,last_confirmed_at,source "
            "FROM market_observations WHERE market_id=? AND commodity=? AND is_latest=1 LIMIT 2",
            (market, commodity),
        ).fetchall()
    except sqlite3.Error:
        return unknown
    if len(rows) != 1:
        return unknown
    row = dict(rows[0])
    observed = instant(row.get("observed_at"))
    confirmed = instant(row.get("last_confirmed_at")) if row.get("last_confirmed_at") is not None else None
    if (
        observed is None
        or (row.get("last_confirmed_at") is not None and (confirmed is None or confirmed < observed))
        or (original_confirmed is not None and (confirmed is None or confirmed < original_confirmed))
    ):
        return unknown
    fields = (field for field in _REMOTE_QUOTE_FIELDS if field != "last_confirmed_at")
    status = "unchanged" if all(row.get(field) == expected[field] for field in fields) else "changed"
    return {"status": status, "identity": identity}


def _remote_rarity_guard(conn, expected, now):
    """Check immutable capture identities without reopening their compressed contents."""
    unknown = {"status": "unknown", "identity": None}
    if not isinstance(expected, Mapping) or now is None:
        return unknown
    identity, symbol = expected.get("identity"), expected.get("commodity")
    try:
        at = parse_timestamp(expected["source_at"])
        if not isinstance(symbol, str) or not at or at > now or not rare_identity.admitted(identity, symbol, at):
            return unknown
        window = expected.get("window_id")
        if type(window) is not int or window < 0:
            return unknown
        current_window = rare_identity.window_id(conn)
        matches = True
        for key, digest in zip(identity["snapshot_ids"], identity["sha256s"], strict=True):
            row = conn.execute(
                "SELECT market_id,captured_at,sha256 FROM market_snapshots WHERE snapshot_id=?", (key,)
            ).fetchone()
            matches = (
                matches
                and row is not None
                and tuple(row) == (identity["market_id"], iso_utc(parse_timestamp(identity["observed_at"])), digest)
            )
        if matches and identity.get("conflicting_report"):
            matches = (
                conn.execute(
                    "SELECT 1 FROM market_snapshots WHERE market_id=? AND captured_at=? LIMIT 1",
                    (identity["conflicting_market_id"], iso_utc(parse_timestamp(identity["conflicting_at"]))),
                ).fetchone()
                is not None
            )
    except (ValueError, TypeError, KeyError, OverflowError, sqlite3.Error):
        return unknown
    status = "changed" if not matches else "unchanged" if current_window == window else "recheck"
    return {"status": status, "identity": expected, "window_id": current_window}


def _remote_powerplay_guard(
    conn: sqlite3.Connection, expected: Any, rules: GameRules, player_power: Any
) -> dict[str, Any]:
    """Compare the exact buyer-system facts and the admitted Powerplay decision."""
    from emerit import rare_eligibility
    from emerit.powerplay import activity_for, stored_powers

    unknown: dict[str, Any] = {"status": "unknown", "identity": None}
    if not isinstance(expected, Mapping) or rules is None:
        return unknown
    fields = (
        "system_address",
        "power",
        "controlling_power",
        "powerplay_state",
        "powers",
        "conflict_progress",
        "pp_activity",
        "rare_acquisition_power_present",
        "eligibility",
    )
    if any(field not in expected for field in fields):
        return unknown
    address, power = expected["system_address"], expected["power"]
    if (
        type(address) is not int
        or not 0 < address < (1 << 63)
        or not isinstance(power, str)
        or not power.strip()
        or len(power) > 256
        or power != player_power
    ):
        return unknown
    for field, limit in (
        ("controlling_power", 256),
        ("powerplay_state", 256),
        ("powers", 65536),
        ("conflict_progress", 65536),
        ("pp_activity", 256),
    ):
        value = expected[field]
        if value is not None and (not isinstance(value, str) or len(value) > limit):
            return unknown
    if expected["rare_acquisition_power_present"] not in (True, False, None) or type(
        expected["rare_acquisition_power_present"]
    ) not in (bool, type(None)):
        return unknown
    if not isinstance(expected["eligibility"], str) or expected["eligibility"] not in {
        "eligible",
        "ineligible",
        "unknown",
    }:
        return unknown
    identity = {field: expected[field] for field in fields}
    unknown = {"status": "unknown", "identity": identity}

    def valid_lists(facts: Mapping[str, Any]) -> bool:
        try:
            powers = json.loads(facts["powers"]) if facts["powers"] is not None else None
            conflict = json.loads(facts["conflict_progress"]) if facts["conflict_progress"] is not None else None
        except (ValueError, TypeError, RecursionError):
            return False
        return (
            powers is None or isinstance(powers, list) and all(isinstance(item, str) and item for item in powers)
        ) and (
            conflict is None
            or isinstance(conflict, list)
            and all(
                isinstance(item, dict) and isinstance(item.get("Power"), str) and item["Power"] for item in conflict
            )
        )

    def decision(facts: Mapping[str, Any]) -> tuple[Any, Any, str]:
        effect = activity_for(
            facts["controlling_power"],
            facts["powerplay_state"],
            power,
            rules.hostile_states,
            stored_powers(facts["powers"], facts["conflict_progress"]),
        )
        present = rare_eligibility.acquisition_presence(
            facts["powerplay_state"], power, facts["powers"], facts["conflict_progress"]
        )
        eligibility, _reason = rare_eligibility.decision(
            rules.activities.get("sell_rare_goods"),
            effect,
            facts["controlling_power"],
            state=facts["powerplay_state"],
            acquisition_power_present=present,
        )
        return effect, present, eligibility

    if not valid_lists(expected) or decision(expected) != (
        expected["pp_activity"],
        expected["rare_acquisition_power_present"],
        expected["eligibility"],
    ):
        return unknown
    try:
        rows = conn.execute(
            "SELECT controlling_power,powerplay_state,powers,conflict_progress "
            "FROM systems WHERE system_address=? LIMIT 2",
            (address,),
        ).fetchall()
    except sqlite3.Error:
        return unknown
    if len(rows) != 1:
        return unknown
    current = dict(rows[0])
    for field, limit in (
        ("controlling_power", 256),
        ("powerplay_state", 256),
        ("powers", 65536),
        ("conflict_progress", 65536),
    ):
        value = current[field]
        if value is not None and (not isinstance(value, str) or len(value) > limit):
            return unknown
    if not valid_lists(current):
        return unknown
    baseline = (expected["controlling_power"], expected["powerplay_state"], decision(expected))
    latest = (current["controlling_power"], current["powerplay_state"], decision(current))
    status = "unchanged" if latest == baseline else "changed"
    return {"status": status, "identity": identity}


def guide_view(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    address: int,
    name: str | None,
    now: datetime | None = None,
    methods: frozenset[str] | None = None,
    hold: dict[str, int] | None = None,
    mined_here: dict[str, int] | None = None,
    reference: str | None = None,
    *,
    selection: market_selection.Snapshot | None = None,
    prose: rank_prose.RankProseContext | None = None,
    rules_source: rank_prose.RuleSource | None = None,
    local_context: dict[str, Any] | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    include_rare_plan: bool = True,
    include_activity_history: bool = True,
    document_lang: Lang | None = None,
    document_terms_code: str | None = None,
    remote_purchase_guard: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a guide with captured terms and optional document language, keeping the native hook."""
    scope = terms.using(prose.terms_code) if prose is not None else nullcontext()
    if local_context is not None:
        conn.execute("SAVEPOINT emerit_local_guide")
    try:
        with scope:
            result = _guide_view(
                conn,
                settings,
                rules,
                address,
                name,
                now,
                methods,
                hold,
                mined_here,
                reference,
                selection=selection,
                prose=prose,
                rules_source=rules_source,
                local_context=local_context,
                role_snapshot=role_snapshot,
                include_rare_plan=include_rare_plan,
                **({"include_activity_history": False} if not include_activity_history else {}),
                **(
                    {"document_lang": document_lang, "document_terms_code": document_terms_code}
                    if document_lang is not None
                    else {}
                ),
            )
            here = ((local_context or {}).get("current") or {}).get("system_address")
            if document_lang is not None and type(here) is int and here > 0 and here != address:
                with navigation_trace.phase("mining_inputs"):
                    result["remote_mining_inputs"] = remote_mining_inputs(
                        conn, address, rules, now or datetime.now(UTC), settings
                    )
            if remote_purchase_guard is not None:
                guards = {}
                requested = remote_purchase_guard if isinstance(remote_purchase_guard, Mapping) else {}
                for side in ("purchase", "sale"):
                    if side == "purchase" or requested.get(side) is not None:
                        guards[side] = (
                            _remote_quote_guard(conn, requested.get(side), now)
                            if local_context is not None
                            else {"status": "unknown", "identity": None}
                        )
                if requested.get("powerplay") is not None:
                    guards["powerplay"] = (
                        _remote_powerplay_guard(conn, requested["powerplay"], rules, local_context.get("power"))
                        if local_context is not None
                        else {"status": "unknown", "identity": None}
                    )
                if requested.get("rarity") is not None:
                    guards["rarity"] = _remote_rarity_guard(conn, requested["rarity"], now)
                if requested.get("personal_sale") is not None:
                    guards["personal_sale"] = (
                        _remote_native_sale_guard(
                            conn, requested["personal_sale"], now, power=local_context.get("power")
                        )
                        if local_context is not None
                        else {"status": "unknown", "identity": None}
                    )
                result["remote_purchase_guard"] = guards
            return result
    finally:
        if local_context is not None:
            conn.execute("RELEASE emerit_local_guide")


def _guide_view(
    conn: sqlite3.Connection,
    settings: Settings,
    rules: GameRules,
    address: int,
    name: str | None,
    now: datetime | None = None,
    methods: frozenset[str] | None = None,
    hold: dict[str, int] | None = None,
    mined_here: dict[str, int] | None = None,
    reference: str | None = None,
    *,
    selection: market_selection.Snapshot | None = None,
    prose: rank_prose.RankProseContext | None = None,
    rules_source: rank_prose.RuleSource | None = None,
    local_context: dict[str, Any] | None = None,
    role_snapshot: ship_role_reader.Snapshot | None = None,
    include_rare_plan: bool = True,
    include_activity_history: bool = True,
    document_lang: Lang | None = None,
    document_terms_code: str | None = None,
) -> dict[str, Any]:
    """Fiche d'essai d'un système : évaluation à jour, données de fiche, plan de vente de la soute, rendus.

    `reference` : lieu de départ des distances (sinon celui du profil). Les acheteurs de la fiche s'en tiennent au pad
    de ton vaisseau (`settings.required_pad`), comme l'évaluation : aucun filtre d'affichage n'y entre.
    """
    moment = now or datetime.now(UTC)
    selection = selection if selection is not None else market_selection.load(conn)
    evaluate = candidate_engine.evaluate_one if prose is None else candidate_engine.evaluate_one_messages
    arguments = {} if prose is None else {"rules_source": rules_source}
    activity_target_rules: dict[str, tuple[applied_rules.ActivityTargetRule, ...]] = {}
    if role_snapshot is not None:
        arguments["role_snapshot"] = role_snapshot
    with navigation_trace.phase("estimate"):
        evaluated = evaluate(
            conn,
            address,
            name,
            settings,
            rules,
            now=moment,
            methods=methods,
            reference_system=reference,
            selection=selection,
            activity_target_rules=activity_target_rules,
            **arguments,
        )
    # The structured facade has reset its mode before any canonical document
    # helper runs. The document and the UI row share one native evaluation.
    routine_drop_advice = evaluated.evidence.get("drop_advice") if document_lang is not None else None
    candidate = evaluated if prose is None else candidate_engine.canonical_candidate(evaluated, prose.terms_code)
    data = sheet.build(conn, candidate, moment, settings=settings, rules=rules, selection=selection)
    data["activity_target_rules"] = activity_target_rules
    data["reference_system"] = reference or settings.reference_system
    # Cargo already on board belongs to the current ship, independently of the outfit that won the estimate.
    current_ship = ((local_context or {}).get("current") or {}).get("ship")
    cargo_pad = rules.hull_pads.get(current_ship.lower()) if isinstance(current_ship, str) else None
    cargo_settings = replace(settings, required_pad=cargo_pad) if cargo_pad else settings
    data["sale_plan"] = (
        candidate_engine.sale_plan(
            conn, address, hold, cargo_settings, rules, candidate, moment, mined_here=mined_here, selection=selection
        )
        if hold
        else None
    )
    data["cycle"] = cycle_view(conn, moment, rules, settings.power)
    # référence : tes meilleures boucles mesurées, au taux de minage, partout puis dans ce système
    floor = rules.score.min_session_seconds
    data["best_loops"] = trials.best_loops(conn, limit=3, min_seconds=floor)
    data["best_loops_here"] = trials.best_loops(conn, address, limit=1, min_seconds=floor)
    # reliquat sorti de la raffinerie à quai, ou rendu après soute pleine, encore en soute : aucun mérite
    data["quay_cargo"] = trials.quay_cargo(conn)
    data["backlog_cargo"] = trials.backlog_cargo(conn)
    if local_context is not None:
        data["local_context_stamp"] = local_activities.context_stamp(
            local_context.get("current") or {}, str(local_context["power"])
        )
    if local_context is not None and include_activity_history:
        active_power = str(local_context["power"])
        current = local_context.get("current") or {}
        ship_plans = None
        if local_context.get("fleet") is not None:
            from copy import deepcopy

            from emerit import agent_ship_plan, rare_catalogue_plan, rare_ship_plan

            selected_ship = deepcopy(local_context["fleet"].get("selected") or {})
            ship_plans = {}
            for family, reader in (("sell_rare_goods", rare_ship_plan), ("power_kills", agent_ship_plan)):
                if family == "sell_rare_goods" and not include_rare_plan:
                    reader = rare_catalogue_plan
                try:
                    with navigation_trace.phase(
                        "rare_reference" if family == "sell_rare_goods" else "combat_reference"
                    ):
                        ship_plans[family] = reader.load(
                            conn,
                            rules,
                            now=moment,
                            system_address=address,
                            selected=selected_ship,
                            candidate=data.get("candidate") or {},
                            **({"selection": selection} if family == "sell_rare_goods" else {}),
                            **({"role_snapshot": role_snapshot} if reader is rare_catalogue_plan else {}),
                        )
                except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
                    ship_plans[family] = {"status": "unknown", "reasons": ["local_plan_unavailable"]}
            if include_rare_plan:
                try:
                    forecast_plan = rare_catalogue_plan.load(
                        conn,
                        rules,
                        now=moment,
                        system_address=address,
                        selected=selected_ship,
                        candidate=data.get("candidate") or {},
                        selection=selection,
                        role_snapshot=role_snapshot,
                    )
                    ship_plans["sell_rare_goods"]["catalogue_plan"] = forecast_plan
                except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
                    pass
        with navigation_trace.phase("activity_history"):
            data["local_activities"] = local_activities.load(
                conn,
                rules,
                now=moment,
                power=active_power,
                system_address=address,
                current=current,
                candidate=data.get("candidate") or {},
                fleet_snapshot=local_context.get("fleet"),
            )
        data["local_activity_evaluations"] = local_activities.evaluations(
            data["local_activities"],
            rules,
            now=moment,
            power=active_power,
            system_address=address,
            current=current,
            candidate=data.get("candidate") or {},
            fleet_snapshot=local_context.get("fleet"),
            ship_plans=ship_plans,
        )
        if not include_rare_plan:
            for evaluation in data["local_activity_evaluations"]:
                if evaluation.get("activity_key") == "sell_rare_goods":
                    evaluation["rare_plan_owner"] = "native_circuit"
    # la fiche structurée : `emerit sheet` en écrit le texte entier ; l'écran Ici la filtre avant de la rendre, de ce
    # que ses propres zones portent (`present.here_documents`), et la rend lui-même : rien n'est rendu ici en HTML pour
    # rien toutes les cinq secondes
    document_options = {} if document_lang is None else {"lang": document_lang, "terms_code": document_terms_code}
    if document_lang is not None and rank_prose.is_owned(routine_drop_advice):
        document_options["routine_drop_advice"] = routine_drop_advice
    document_data = data
    row = data.get("candidate")
    if document_lang is not None and isinstance(row, dict) and isinstance(row.get("evidence"), dict):
        context = rank_prose.RankProseContext(document_lang, document_terms_code or document_lang.code)
        facts = candidate_engine.sheet_evidence(evaluated, row["evidence"], context)
        document_data = {**data, "candidate": {**row, "evidence": facts}}
    document = sheet.document(document_data, settings, rules, moment, **document_options)
    data["text"] = sheet.render_text(document)
    data["document"] = document
    data["system_address"] = address
    data["system_name"] = candidate.system_name
    if prose is not None:
        data["candidate"] = candidate_engine.candidate_row(evaluated, prose)
    return data


def trials_view(
    conn: sqlite3.Connection,
    address: int | None = None,
    *,
    limit: int = 30,
    rules: GameRules | None = None,
    since: str | None = None,
    commodity: str | None = None,
    prose: rank_prose.RankProseContext | None = None,
) -> dict[str, Any]:
    """Tes sessions de minage, ventes, boucles et prédictions, les plus récentes d'abord (`limit` à 0 : toutes),
    d'un système (`address`) ou de tous, depuis `since` (UTC ISO) ou de tout l'historique ; `commodity` ne filtre que
    les ventes. La synthèse suit le système et la période, pas la marchandise."""
    sessions = trials.list_sessions(conn, address, limit=limit, since=since)
    sales = trials.list_sales(conn, address, limit=limit, since=since, commodity=commodity)
    summary = trials.summarize(conn, address, since=since)
    ledger = trials.prediction_ledger(conn, address, limit=limit, since=since, rules=rules)
    # tes boucles de minage mesurées (2 octobre 2026) : drones, reconnexions, décomposition du temps, reprise soute
    # pleine de drones
    measured = mining_loops.measure(conn, rules) if rules is not None else mining_loops.MiningLoopMeasures()
    if prose is None:
        loops = mining_loops.rows(measured, rules, address, limit=limit, since=since) if rules is not None else []
        canonical_loops = loops
    else:
        entries = (
            mining_loops.rows(measured, rules, address, limit=limit, since=since, prose_context=prose)
            if rules is not None
            else []
        )
        loops, canonical_loops = [], []
        for entry in entries:
            shown = dict(entry)
            canonical_texts = shown.pop("_canonical_texts")
            if set(canonical_texts) != set(mining_loops.LOOP_TEXT_FIELDS) or not all(
                isinstance(value, str) for value in canonical_texts.values()
            ):
                raise ValueError("Invalid canonical mining-loop text fields")
            canonical_loops.append({**shown, **canonical_texts})
            loops.append(shown)
    with terms.using(prose.terms_code) if prose is not None else nullcontext():
        text = trials.render(sessions, sales, summary)
        if canonical_loops:
            text += "\n\nBoucles de minage, les plus récentes d'abord\n" + "\n".join(
                mining_loops.render_lines(canonical_loops)
            )
        if ledger:
            text += "\n\nPrédictions contre réalité, une ligne par boucle mesurée\n" + "\n".join(
                trials.render_ledger(ledger)
            )
    view = {
        "summary": summary.as_dict(),
        "sessions": [dict(r) for r in sessions],
        "sales": [dict(r) for r in sales],
        "ledger": ledger,
        "loops": loops,
        "loops_summary": mining_loops.summary(measured, address, since=since),
        "text": text,
    }
    return view


OPEN_GAME_GRACE = timedelta(minutes=30)  # un jeu encore ouvert compte jusqu'à 30 min après son dernier événement


def _merit_chain(events: list[tuple[int, int | None]], base: int) -> int:
    """Total de mérites atteint après `events` (gain, total écrit par le jeu) en partant de `base`.

    Le jeu écrit parfois un `PowerplayMerits` en double : son total continue le total précédent, mais l'événement
    réel suivant, lui, continue le total d'avant le doublon. Le total réel se retrouve donc en remontant la chaîne
    depuis le dernier total écrit (chaque maillon est l'événement dont le total vaut le total courant, le maillon
    précédent vaut ce total moins le gain) ; ce qui n'est pas sur la chaîne est un doublon. Sans total écrit, ou si
    la chaîne ne rejoint pas la base, la somme brute des gains est rendue.
    """
    if not events:
        return base
    if any(total is None for _gain, total in events):
        return base + sum(gain for gain, _total in events)
    by_total: dict[int, list[int]] = {}
    for index, (_gain, total) in enumerate(events):
        by_total.setdefault(int(total), []).append(index)  # type: ignore[arg-type]
    current, limit = int(events[-1][1]), len(events) - 1  # type: ignore[arg-type]
    while current != base:
        links = [i for i in by_total.get(current, []) if i <= limit]
        if not links or current < base:
            return base + sum(gain for gain, _total in events)
        current -= int(events[links[-1]][0])
        limit = links[-1] - 1
    return int(events[-1][1])  # type: ignore[arg-type]


def _merit_events(conn: sqlite3.Connection, start: str, end: str) -> list[tuple[int, int | None]]:
    return [
        (int(gain or 0), None if total is None else int(total))
        for gain, total in conn.execute(
            "SELECT json_extract(payload, '$.MeritsGained'), json_extract(payload, '$.TotalMerits') FROM journal_events"
            " WHERE event = 'PowerplayMerits' AND timestamp >= ? AND timestamp <= ? ORDER BY timestamp, event_id",
            (start, end),
        )
    ]


def merits_at(conn: sqlite3.Connection, moment: str) -> int | None:
    """Total de mérites à l'instant `moment` (ISO UTC) : le dernier relevé `Powerplay` antérieur (total fiable, écrit à
    chaque chargement du jeu), puis les `PowerplayMerits` jusqu'à `moment`, doublons écartés ; sans relevé antérieur,
    le premier relevé postérieur moins les gains d'entre-temps ; None sans aucun relevé."""
    snapshot = conn.execute(
        "SELECT timestamp, json_extract(payload, '$.Merits') FROM journal_events WHERE event = 'Powerplay'"
        " AND timestamp <= ? AND json_extract(payload, '$.Merits') IS NOT NULL ORDER BY timestamp DESC, event_id DESC"
        " LIMIT 1",
        (moment,),
    ).fetchone()
    if snapshot is not None:
        return _merit_chain(_merit_events(conn, str(snapshot[0]), moment), int(snapshot[1]))
    later = conn.execute(
        "SELECT timestamp, json_extract(payload, '$.Merits') FROM journal_events WHERE event = 'Powerplay'"
        " AND timestamp > ? AND json_extract(payload, '$.Merits') IS NOT NULL ORDER BY timestamp, event_id LIMIT 1",
        (moment,),
    ).fetchone()
    if later is None:
        return None
    between = _merit_events(conn, moment, str(later[0]))
    return int(later[1]) - sum(gain for gain, _total in between)


def _open_game_seconds(conn: sqlite3.Connection, since: str, now: datetime) -> int:
    """Total each journal's open time in this cycle, including the current session's grace period."""
    total = 0.0
    latest = conn.execute("SELECT MAX(timestamp) FROM journal_events").fetchone()[0]
    for first, last, shutdowns in conn.execute(
        # Start at the tick. Grouping by file alone can scan the entire journal archive.
        "SELECT MIN(timestamp), MAX(timestamp), SUM(event = 'Shutdown') FROM journal_events"
        " INDEXED BY ix_journal_events_timestamp WHERE timestamp >= ? GROUP BY file_id",
        (since,),
    ):
        try:
            opened, closed = parse_timestamp(first), parse_timestamp(last)
        except ValueError:
            continue
        if not shutdowns and last == latest:
            closed = min(now, closed + OPEN_GAME_GRACE)
        total += max(0.0, (closed - opened).total_seconds())
    return int(total)


def _latest_promotion(conn: sqlite3.Connection, snapshot: sqlite3.Row, moment: str, power: str | None) -> int | None:
    """Follow rank changes since this commander's snapshot, within one pledge only."""
    _, _, reported, owner, at, file_id, line_no = snapshot
    if not owner or not isinstance(reported, str) or not reported or owner != repo.active_journal_scope(conn):
        return None
    if power and canonical_power(power) != canonical_power(reported):
        return None
    rank = None
    for event, payload in conn.execute(
        "SELECT event,payload FROM journal_events WHERE commander_scope=?"
        " AND event IN ('PowerplayRank','PowerplayLeave','PowerplayDefect','PowerplayJoin',"
        " 'ClearSavedGame','NewCommander')"
        " AND (timestamp,file_id,line_no)>(?,?,?) AND timestamp<=? ORDER BY timestamp,file_id,line_no,event_id",
        (owner, at, file_id, line_no, moment),
    ):
        if event != "PowerplayRank":
            return None
        try:
            data = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        value, source = data.get("Rank"), data.get("Power")
        if (
            type(value) is int
            and 0 <= value < 2**31
            and isinstance(source, str)
            and canonical_power(source) == canonical_power(reported)
        ):
            rank = value
    return rank


def cycle_view(
    conn: sqlite3.Connection, now: datetime, rules: GameRules | None = None, power: str | None = None
) -> dict[str, Any]:
    """Cycle Powerplay courant : mérites gagnés depuis son début, doublons du journal écartés (le chiffre de l'écran
    Bilan sur « depuis le tick » et du bandeau de contexte, `contribution.cycle_merits`, une seule règle : D175,
    contradiction 11 du contrôle de la proposition), part du minerai (ventes appariées), minage et boucles du cycle,
    temps de jeu ouvert, rang et total (le dernier relevé `Powerplay` et les gains qui suivent) ; avec `rules` et ta
    puissance, les points de déstabilisation apportés par les seuls mérites de déstabilisation."""
    cycle = cycle_id(now)
    since = iso_utc(cycle_start(cycle))
    moment = iso_utc(now)
    current_total = merits_at(conn, moment)
    merits = contribution.cycle_merits(conn, now)
    sessions, mined_tons, mining_seconds = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(tons), 0), COALESCE(SUM(duration_s), 0) FROM mining_sessions"
        " WHERE started_at >= ? AND tons > 0",
        (since,),
    ).fetchone()
    mined_merits, sold_tons = conn.execute(
        "SELECT COALESCE(SUM(merits), 0), COALESCE(SUM(tons), 0) FROM sales WHERE mined = 1 AND merits IS NOT NULL"
        " AND sold_at >= ? AND (station_type IS NULL OR station_type != 'FleetCarrier')",
        (since,),
    ).fetchone()
    loop_seconds = loop_merits = 0
    for seconds, gained in conn.execute(
        "SELECT MAX(loop_s), SUM(merits) FROM sales WHERE merits IS NOT NULL AND loop_s >= 60 AND sold_at >= ?"
        " AND session_id IS NOT NULL GROUP BY session_id",
        (since,),
    ):
        loop_seconds += int(seconds or 0)
        loop_merits += int(gained or 0)
    # rang et total : la méta écrite au dernier événement `Powerplay` traité, sinon le dernier `Powerplay` du journal
    # (une base relue par une version antérieure n'a pas la méta avant le prochain chargement du jeu)
    latest = conn.execute(
        "SELECT json_extract(payload, '$.Rank'), json_extract(payload, '$.Merits'),"
        " json_extract(payload, '$.Power') AS power,commander_scope,timestamp,file_id,line_no FROM journal_events"
        " WHERE event = 'Powerplay' AND timestamp<=? ORDER BY timestamp DESC,file_id DESC,line_no DESC LIMIT 1",
        (moment,),
    ).fetchone()
    rank = repo.get_meta(conn, repo.POWERPLAY_RANK_META_KEY)
    if not (rank and rank.isdigit()) and latest is not None and latest[0] is not None:
        rank = str(latest[0])
    if latest is not None and (promotion := _latest_promotion(conn, latest, moment, power)) is not None:
        rank = str(promotion)
    meta_total = repo.get_meta(conn, repo.POWERPLAY_MERITS_META_KEY)
    if not (meta_total and meta_total.isdigit()) and latest is not None and latest[1] is not None:
        meta_total = str(latest[1])
    total = (
        current_total
        if current_total is not None
        else (int(meta_total) if meta_total and meta_total.isdigit() else None)
    )
    if latest is not None and latest[3] != repo.active_journal_scope(conn):
        # The previous commander's rank and lifetime total are not a fallback for a new session.
        rank = total = None
    points = undermining = None
    if rules is not None and power:
        # des points de SAPE : seuls les mérites gagnés en sape, chacun converti par le taux de la sape (4,6
        # mérites par point, mesuré ; 5,06 avec l'avantage de mérites de l'escadron, 6,16 avec lui dans la cible du jour
        # relevée) ; le jeu convertit chaque événement à part, d'où la somme des parties entières. Les mérites de
        # renfort ou d'acquisition n'en apportent aucun.
        gains = contribution.undermining_gains(conn, rules, power=power, start=cycle_start(cycle), end=now)
        points = sum(rules.control_points(merits, squadron=sq, focus=fo) or 0 for merits, sq, fo in gains) or None
        undermining = sum(merits for merits, _sq, _fo in gains) or None
    return {
        "cycle": cycle,
        "since": since,
        "merits": merits,
        "control_points": points,
        "undermining_merits": undermining,
        "play_seconds": _open_game_seconds(conn, since, now),
        "mining_sessions": int(sessions or 0),
        "mined_tons": int(mined_tons or 0),
        "mining_seconds": int(mining_seconds or 0),
        "mined_merits": int(mined_merits or 0),
        "sold_tons": int(sold_tons or 0),
        "loop_seconds": loop_seconds,
        "loop_merits": loop_merits,
        "loop_merits_per_hour": round(loop_merits / (loop_seconds / 3600.0), 1) if loop_seconds >= 600 else None,
        "rank": int(rank) if rank and rank.isdigit() else None,
        "total_merits": total,
    }


def status_view(conn: sqlite3.Connection) -> dict[str, Any]:
    summary = repo.status_summary(conn)
    summary["job_runs"] = [dict(r) for r in repo.recent_job_runs(conn, 20)]
    return summary


def settings_view(settings: Settings) -> dict[str, str]:
    data = settings.describe()
    data["rules_file"] = str(settings.rules_file) if settings.rules_file else "(règles embarquées)"
    data["log_dir"] = str(settings.log_dir)
    return data


# --- table des candidats : filtres, tri et limite appliqués par la base ---------------------------------------------

_JSON = "json_extract(evidence, '$.{key}')"
_VERIF_SQL = {
    "C": "carrier_status = 'absent'",
    "R": "json_extract(evidence, '$.res_source') IN ('drop', 'note')"
    " AND COALESCE(json_extract(evidence, '$.site_kind'), '') != 'body'",
    "T": "json_extract(evidence, '$.best_share') IS NOT NULL",
    "E": "COALESCE(json_extract(evidence, '$.locations_seen'), 0) > 0",
    "V": "json_extract(evidence, '$.trials.merits_per_ton') IS NOT NULL",
}


def _j(key: str) -> str:
    return _JSON.format(key=key)


def _case(column: str, mapping: dict[str, int]) -> str:
    branches = " ".join(f"WHEN '{value}' THEN {rank}" for value, rank in mapping.items())
    return f"CASE {column} {branches} END"


# ligne où SSP et BFP sont sans objet (hors sape), d'après l'évaluation : `candidates.penalties_apply`
_OUT_OF_PENALTIES = f"COALESCE({_j('penalties_apply')}, 1) = 0"


def _commodity_symbols(needle: str) -> list[str]:
    """Les marchandises que désigne une recherche : les deux clients, les formes courtes et les alias, accents et casse
    pliés, quel que soit le réglage (« platine », « PLATINUM », « hematite »), et le symbole d'une marchandise que les
    termes ne connaissent pas."""
    folded = terms.fold(needle)
    found = terms.match("commodity", needle)
    found.update(symbol for symbol in catalog.MINEABLE_COMMODITIES if folded and folded in symbol)
    return sorted(found)


def _ring_classes_matching(needle: str) -> list[str]:
    """Les classes d'anneau que désigne une recherche, dans les deux clients (« métal », « metallic », « Metal Rich »),
    accents pliés."""
    found = terms.match("ring_class", needle)
    return [klass for klass in rules_module.RING_CLASSES if klass in found]


def _body_classes_matching(needle: str) -> list[str]:
    """Les classes de corps posable que désigne une recherche, dans les deux clients (« rocheux », « Rocky body »,
    « haute teneur »), accents pliés."""
    return sorted(terms.match("body_class", needle))


def candidates_where(
    spec: CandidateFilter,
    now: datetime | None = None,
    *,
    distance: str = "distance_ly",
    _owned_stable_distance: bool = False,
) -> tuple[str, list[Any]]:
    """Clause WHERE (sans le mot-clé) et ses paramètres pour `spec`, mêmes prédicats que `present.filter_candidates` ;
    `distance` : expression SQL de la distance (recalculée en direct quand un lieu de départ est donné)."""
    clauses: list[str] = []
    params: list[Any] = []
    if spec.status:
        clauses.append("status = ?")
        params.append(spec.status)
    elif spec.hide_excluded:
        clauses.append("status != 'exclu'")
    if spec.commodity.strip():
        symbols = _commodity_symbols(spec.commodity)
        if not symbols:
            clauses.append("0")
        else:
            marks = ", ".join("?" for _ in symbols)
            clauses.append(
                f"(best_commodity IN ({marks}) OR EXISTS (SELECT 1 FROM"
                f" json_each(json_extract(evidence, '$.alternatives')) AS alt"
                f" WHERE json_extract(alt.value, '$.commodity') IN ({marks})))"
            )
            params.extend(symbols)
            params.extend(symbols)
    if spec.max_distance:
        if _owned_stable_distance and distance in (
            "distance_ly",
            "d.distance_live",
            "COALESCE(d.distance_live, distance_ly)",
        ):
            # In WHERE, a NULL distance remains eligible; known distances need only one comparison.
            clauses.append(f"COALESCE({distance}<=?, {distance} IS NULL)")
        else:
            clauses.append(f"({distance} IS NULL OR {distance} <= ?)")
        params.append(float(spec.max_distance))
    if spec.power:
        clauses.append("LOWER(COALESCE(controlling_power, '')) = LOWER(?)")
        params.append(spec.power)
    if spec.power_not:
        clauses.append("LOWER(COALESCE(controlling_power, '')) != LOWER(?)")
        params.append(spec.power_not)
    if spec.state:
        clauses.append("LOWER(COALESCE(powerplay_state, '')) = LOWER(?)")
        params.append(spec.state)
    if spec.res == "any":
        clauses.append("res_level IS NOT NULL AND res_level != ''")
    elif spec.res:
        clauses.append("res_level = ?")
        params.append(spec.res)
    if spec.site.strip():
        # les noms des anneaux et des corps se comparent pliés, accents compris (`emerit_unaccent`, `terms.fold`), un
        # classement d'avant par sa prose rangée ; les classes d'anneau et de corps, par leurs clés (les deux clients)
        needle = terms.fold(spec.site)
        names = _j("site_names")
        prose = " OR ".join(
            f"instr(emerit_unaccent({_j(key)}), ?) > 0" for key in ("site_label", "site_summary", "planetary_summary")
        )
        parts = [
            f"(CASE WHEN {names} IS NULL THEN ({prose}) ELSE EXISTS (SELECT 1 FROM json_each({names}) AS n"
            " WHERE instr(emerit_unaccent(n.value), ?) > 0) END)"
        ]
        params.extend([needle, needle, needle, needle])
        for klass in _ring_classes_matching(spec.site):
            parts.append(f"{_j('ring_classes')} LIKE ?")
            params.append(f'%"{klass}"%')
        for klass in _body_classes_matching(spec.site):
            parts.append(f"{_j('body_classes')} LIKE ?")
            params.append(f'%"{klass}"%')
        clauses.append("(" + " OR ".join(parts) + ")")
    if spec.hotspot.strip():
        symbols = _commodity_symbols(spec.hotspot)
        if not symbols:
            clauses.append("0")
        else:
            marks = ", ".join("?" for _ in symbols)
            clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(json_extract(evidence, '$.hotspot_list')) AS h"
                f" WHERE json_extract(h.value, '$.commodity') IN ({marks}))"
            )
            params.extend(symbols)
    if spec.overlap:
        clauses.append(
            "EXISTS (SELECT 1 FROM json_each(COALESCE(json_extract(evidence, '$.overlaps'), '[]')) AS overlap"
            " WHERE json_extract(overlap.value, '$.proof') IS NOT 'mesuré')"
        )
    if spec.vulnerable:
        clauses.append(f"COALESCE({_j('vulnerability')}, 1.0) > 1.0")
    if spec.price_min is not None:
        clauses.append("best_sell_price >= ?")
        params.append(int(spec.price_min))
    if spec.price_max is not None:
        clauses.append("best_sell_price <= ?")
        params.append(int(spec.price_max))
    if spec.demand_min is not None:
        clauses.append("best_demand >= ?")
        params.append(int(spec.demand_min))
    if spec.pad_min:
        pads = [pad for pad, rank in catalog.PAD_RANK.items() if rank >= catalog.PAD_RANK.get(spec.pad_min, 0)]
        clauses.append("best_station_pad IN (" + ", ".join("?" for _ in pads) + ")")
        params.extend(pads)
    if spec.carrier == "non présent":
        clauses.append("COALESCE(carrier_status, 'inconnu') != 'présent'")
    elif spec.carrier:
        clauses.append("COALESCE(carrier_status, 'inconnu') = ?")
        params.append(spec.carrier)
    if spec.method:
        clauses.append(f"{_j('best_method')} = ?")
        params.append(spec.method)
    for letter in verif_letters(spec.verif):
        clauses.append(f"({_VERIF_SQL[letter]})")
    if spec.max_age_hours is not None:
        moment = now or datetime.now(UTC)
        cutoff = iso_utc(moment - timedelta(hours=float(spec.max_age_hours)))
        clauses.append("best_price_observed_at IS NOT NULL AND best_price_observed_at >= ?")
        params.append(cutoff)
    if spec.activity:
        clauses.append(f"{_j('pp_activity')} = ?")
        params.append(spec.activity)
    if spec.max_front is not None:
        clauses.append(f"({_j('frontline_distance_ly')} IS NULL OR {_j('frontline_distance_ly')} <= ?)")
        params.append(float(spec.max_front))
    if spec.max_population is not None:
        clauses.append(f"({_j('population')} IS NULL OR {_j('population')} <= ?)")
        params.append(int(spec.max_population))
    for kind, maximum in (("ssp", spec.ssp_max), ("bfp", spec.bfp_max)):
        if maximum in rules_module.PENALTY_LEVELS:
            # hors sape, les pénalités sont sans objet : la ligne passe, comme `present.filter_candidates`
            allowed = rules_module.PENALTY_LEVELS[: rules_module.PENALTY_LEVELS.index(maximum) + 1]
            clauses.append(
                f"({_OUT_OF_PENALTIES} OR {_j(kind)} IS NULL OR {_j(kind)} IN ({', '.join('?' for _ in allowed)}))"
            )
            params.extend(allowed)
    if spec.bgs_state:
        # toutes les écritures rangées de l'état (« Civil Liberty » et « CivilLiberty », « Terrorism »), à la casse
        # près : la liste montre une entrée par clé (`candidate_choices`)
        forms = sorted({form.casefold() for form in terms.spellings("bgs_state", state_key(spec.bgs_state))})
        marks = ", ".join("?" for _ in forms)
        clauses.append(
            f"(LOWER({_j('faction_state')}) IN ({marks}) OR LOWER({_j('station_state')}) IN ({marks})"
            f" OR EXISTS (SELECT 1 FROM json_each(COALESCE({_j('faction_states')}, '[]')) AS s"
            f" WHERE LOWER(s.value) IN ({marks})))"
        )
        params.extend(forms * 3)
    if spec.search.strip():
        # un nom de système ou de station contenu dans le nom, sans égard à la casse : le système, la station retenue
        # et les autres stations d'achat évaluées (`instr` : ni « % » ni « _ » à échapper). Le LOWER de SQLite ne plie
        # que l'ASCII : `emerit_fold` (`fold_case`, posée sur la connexion par `candidates_page`) plie comme Python,
        # « Élysée », « ТВОЙ ПРИЮТ » compris
        needle = fold_case(spec.search.strip())
        clauses.append(
            "(instr(emerit_fold(system_name), ?) > 0 OR instr(emerit_fold(best_station), ?) > 0"
            " OR EXISTS (SELECT 1 FROM json_each(json_extract(evidence, '$.alternatives')) AS alt"
            " WHERE instr(emerit_fold(json_extract(alt.value, '$.station')), ?) > 0))"
        )
        params.extend([needle, needle, needle])
    if spec.doing:
        clauses.append(f"{_j('best_activity')} = ?")
        params.append(spec.doing)
    return " AND ".join(clauses), params


def _sort_expression(key: str, distance: str = "distance_ly") -> str | None:
    """Expression SQL de tri d'une colonne, alignée sur `present.sort_value`."""
    if key == "rank":
        return "rank"
    if key == "score":
        return _j("merits_per_hour_est")
    if key == "system":
        return "LOWER(system_name)"
    if key == "ship":
        return _j("best_ship_sort")
    if key == "distance":
        return distance
    if key == "front":
        return _j("frontline_distance_ly")
    if key == "power":
        return "LOWER(controlling_power)"
    if key == "state":
        return "LOWER(powerplay_state)"
    if key == "activity":
        return _j("pp_activity")
    if key == "rate":
        return _j("system_factor")
    if key == "doing":
        return _j("best_activity")
    if key == "per_ton":
        return _j("best_merits_per_ton")
    if key == "res":
        return _case("res_level", {level: rank for level, rank in rules_module.RES_RANK.items()})
    if key == "site":
        return (
            f"CASE WHEN {_j('site_kind')} = 'body' THEN LOWER({_j('site_label')})"
            f" WHEN json_array_length({_j('ring_classes')}) > 0 THEN LOWER({_j('ring_classes')}) END"
        )
    if key == "hotspots":
        return _j("hotspot_best.price")
    if key == "overlap":
        return (
            "(SELECT MAX(json_extract(overlap.value, '$.price'))"
            " FROM json_each(COALESCE(json_extract(evidence, '$.overlaps'), '[]')) AS overlap"
            " WHERE json_extract(overlap.value, '$.proof') IS NOT 'mesuré'"
            " AND json_type(overlap.value, '$.price') IN ('integer', 'real')"
            " AND json_extract(overlap.value, '$.price') != 0)"
        )
    if key == "station":
        return "LOWER(best_station)"
    if key == "pad":
        return _case("best_station_pad", catalog.PAD_RANK)
    if key == "commodity":
        # l'ordre du nom affiché, dans les termes actifs (la colonne montre la forme courte), accents pliés comme le
        # tri en Python (`present._sort_value`) ; le CASE se rebâtit à chaque requête, il suit donc le réglage
        names = {
            symbol: terms.fold(commodity_name(symbol, short=True)).replace("'", "''")
            for symbol in sorted(set(terms.keys("commodity")) | catalog.MINEABLE_COMMODITIES)
        }
        branches = " ".join(f"WHEN '{symbol}' THEN '{name}'" for symbol, name in names.items())
        return f"CASE best_commodity {branches} ELSE LOWER(best_commodity) END"
    if key == "price":
        return "best_sell_price"
    if key == "share":
        return f"COALESCE({_j('best_share')}, {_j('best_prior')})"
    if key == "demand":
        return "best_demand"
    if key == "observed":
        return "best_price_observed_at"
    if key == "penalties":
        levels = {level: rank for rank, level in enumerate(rules_module.PENALTY_LEVELS)}
        return (
            f"CASE WHEN {_OUT_OF_PENALTIES} THEN NULL"
            f" ELSE ({_case(_j('ssp'), levels)}) + ({_case(_j('bfp'), levels)}) END"
        )
    if key == "population":
        return _j("population")
    if key == "carrier":
        return _case("COALESCE(carrier_status, 'inconnu')", CARRIER_ORDER)
    if key == "verif":
        return " + ".join(f"(CASE WHEN {expr} THEN 1 ELSE 0 END)" for expr in _VERIF_SQL.values())
    if key == "status":
        # statut inconnu : même rang qu'en Python (après les statuts connus), pas une valeur absente
        ranks = {status: rank for rank, status in enumerate(STATUS_ORDER)}
        return f"COALESCE({_case('status', ranks)}, {len(STATUS_ORDER)})"
    if key == "bgs":
        return f"LOWER(COALESCE({_j('station_state')}, {_j('faction_state')}))"
    if key == "notes":
        # même texte que la colonne « À confirmer / notes » : les points à vérifier puis les raisons, « ; » entre eux
        # (concaténer les deux JSON bruts trierait sur les crochets)
        joined = (
            "TRIM(COALESCE((SELECT group_concat(n.value, ' ; ') FROM json_each(candidates.checklist) AS n), '')"
            " || CASE WHEN json_array_length(candidates.checklist) > 0 AND json_array_length(candidates.reasons) > 0"
            " THEN ' ; ' ELSE '' END"
            " || COALESCE((SELECT group_concat(r.value, ' ; ') FROM json_each(candidates.reasons) AS r), ''))"
        )
        return f"NULLIF(LOWER({joined}), '')"
    return None


def candidates_order(sort: SortSpec, *, distance: str = "distance_ly") -> str:
    """Clause ORDER BY (sans le mot-clé) : valeurs absentes en fin, puis le rang comme départage."""
    terms: list[str] = []
    for key, descending in sort or DEFAULT_SORT:
        expression = _sort_expression(key, distance)
        if expression is None:
            continue
        terms.append(f"({expression}) IS NULL")
        terms.append(f"({expression}){' DESC' if descending else ''}")
    terms.append("rank")
    # The stored rank is neither unique nor guaranteed non-null.  A stable
    # final key keeps adjacent pages disjoint when all visible keys tie.
    terms.append("candidates.candidate_id")
    return ", ".join(terms)


def fold_case(text: Any) -> str:
    """Un texte sans égard à la casse, comme la recherche des Destinations le compare (`str.casefold`, toutes les
    écritures) ; vide pour une valeur absente."""
    return str(text).casefold() if text else ""


def candidates_page(
    conn: sqlite3.Connection,
    spec: CandidateFilter,
    sort: SortSpec = DEFAULT_SORT,
    limit: int = 150,
    *,
    now: datetime | None = None,
    reference: tuple[float, float, float] | None = None,
    offset: int = 0,
    neutral_historical: bool = False,
    preview_activities: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Read one filtered and sorted page of the latest ranking and its counts.

    A reference supplies live distances for filtering, sorting and display. Only
    ordinary pages fall back to stored distances for systems without coordinates.
    Activity previews can return a lower bound for the filtered count, identified
    by filtered_lower_bound, when at least one more match exists.
    """
    if type(offset) is not int or not 0 <= offset <= 2**31 - 1:
        raise ValueError("Invalid candidate page offset")
    if neutral_historical:
        spec = replace(spec, doing=None)
        return _candidates_page(
            conn,
            spec,
            sort,
            limit,
            now=now,
            reference=reference,
            offset=offset,
            indexed=False,
            neutral_historical=True,
        )
    indexed = (
        bool(sort)
        and sort[0][0] in {"rate", "score", "ship"}
        and int(conn.execute("PRAGMA user_version").fetchone()[0]) >= schema.CANDIDATE_SORT_INDEX_VERSION
    )
    if indexed:
        key, descending = sort[0]
        name = f"ix_candidates_{key}_{'desc' if descending else 'asc'}"
        indexed = (
            conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'index' AND tbl_name = 'candidates'"
                " AND name IN (?, ?)",
                ("ix_candidates_invalid_json", name),
            ).fetchone()[0]
            == 2
        )
    if not indexed:
        return _candidates_page(
            conn,
            spec,
            sort,
            limit,
            now=now,
            reference=reference,
            offset=offset,
            indexed=False,
            preview_activities=preview_activities,
        )
    # Keep the run, invalid-JSON check and page on one read snapshot. This also
    # nests safely inside an existing reader or writer transaction.
    conn.execute("SAVEPOINT candidate_page_sort")
    try:
        return _candidates_page(
            conn,
            spec,
            sort,
            limit,
            now=now,
            reference=reference,
            offset=offset,
            indexed=True,
            preview_activities=preview_activities,
        )
    finally:
        conn.execute("RELEASE SAVEPOINT candidate_page_sort")


def _candidates_page(
    conn: sqlite3.Connection,
    spec: CandidateFilter,
    sort: SortSpec,
    limit: int,
    *,
    now: datetime | None,
    reference: tuple[float, float, float] | None,
    offset: int,
    indexed: bool,
    neutral_historical: bool = False,
    preview_activities: frozenset[str] | None = None,
) -> dict[str, Any]:
    run = repo.latest_candidate_run(conn)
    if run is None:
        return {"run": None, "rows": [], "total": 0, "filtered": 0}
    run_id = int(run["run_id"])
    conn.create_function("emerit_fold", 1, fold_case, deterministic=True)  # la recherche par nom (`candidates_where`)
    # la recherche d'un site dans la prose rangée : accents, casse et apostrophes pliés comme les termes du jeu
    conn.create_function("emerit_unaccent", 1, terms.fold, deterministic=True)
    join, select, head, distance = "", "candidates.*", [], "distance_ly"
    if reference is not None:
        origin = tuple(float(v) for v in reference)

        def live_distance(x: Any, y: Any, z: Any) -> float | None:
            if x is None or y is None or z is None:
                return None
            return math.dist((float(x), float(y), float(z)), origin)

        conn.create_function("emerit_dist", 3, live_distance, deterministic=True)
        join = (
            " LEFT JOIN (SELECT system_address AS live_address, emerit_dist(x, y, z) AS distance_live FROM systems"
            " WHERE x IS NOT NULL)"
            " AS d ON d.live_address = candidates.system_address"
        )
        select = "candidates.*, d.distance_live"
        # A preview can use a different departure. Unknown positions must not
        # inherit a distance from the old departure, even just for sorting.
        distance = "d.distance_live" if preview_activities is not None else "COALESCE(d.distance_live, distance_ly)"
    where, params = candidates_where(spec, now, distance=distance, _owned_stable_distance=True)
    suffix = f" AND {where}" if where else ""
    if (
        indexed
        and conn.execute(
            "SELECT 1 FROM candidates WHERE run_id = ? AND json_valid(evidence) IS NOT 1 LIMIT 1", (run_id,)
        ).fetchone()
        is None
    ):
        # The partial index covers every row of this run. If any row is not
        # canonical JSON, retain the old query and its existing error behavior.
        suffix += " AND json_valid(evidence)"
    parameters = _loads(run["parameters"], {})
    if preview_activities is not None:
        eligible = sorted(preview_activities)
        proof = ranking_admission.parse_proof(parameters)
        mask = None
        if (
            isinstance(proof, ranking_admission.StoredProof)
            and proof.run_id == run_id
            and proof.count == run["candidate_count"]
            and proof.count <= candidate_engine.RANKING_MAX_ROWS
        ):
            mask = ranking_filters.leading_activity_mask(
                parameters.get(ranking_filters.PARAMETER), proof.payload_digest, proof.count, preview_activities
            )
        if (
            not eligible
            or (spec.doing and spec.doing not in preview_activities)
            or (mask is not None and not any(mask))
        ):
            suffix += " AND 0"
        else:
            # The summary skips expensive JSON reads for discarded rows. Verify
            # the actual winner on every match, including on pre-summary runs.
            predicate = f"{_j('best_activity')} IN ({','.join('?' for _ in eligible)})"
            if mask is not None:
                conn.create_function(
                    "emerit_keep_rank",
                    1,
                    lambda rank: mask[rank - 1] if type(rank) is int and 1 <= rank <= len(mask) else 1,
                    deterministic=True,
                )
                predicate = f"CASE WHEN emerit_keep_rank(rank) THEN {predicate} ELSE 0 END"
            suffix += " AND " + predicate
            params.extend(eligible)
    projection_version = repo.candidate_projection_version(parameters)
    ship_catalogue = candidate_engine.received_ship_catalogue(
        parameters.get(candidate_engine.FLEET_CATALOGUE_PARAMETER)
    )
    order = (
        "candidates.system_name COLLATE NOCASE, candidates.candidate_id"
        if neutral_historical
        else candidates_order(sort, distance=distance)
    )
    cursor = conn.execute(
        f"SELECT {select} FROM candidates{join} WHERE run_id = ?{suffix} ORDER BY {order} LIMIT ? OFFSET ?",
        (*head, run_id, *params, int(limit) + int(preview_activities is not None), offset),
    )
    rows = []
    more = False
    for row in cursor:
        if preview_activities is not None and len(rows) == limit:
            more = True
            break
        decoded = _decode_candidate(row, projection_version=projection_version, ship_catalogue=ship_catalogue)
        if preview_activities is not None and reference is not None and row["distance_live"] is None:
            decoded["distance_ly"] = None
        rows.append(decoded)
    if preview_activities is not None and (rows or not offset):
        # One extra hit enables Next without scanning all the remaining evidence.
        filtered = offset + len(rows) + int(more)
    else:
        filtered = conn.execute(
            f"SELECT COUNT(*) FROM candidates{join} WHERE run_id = ?{suffix}", (*head, run_id, *params)
        ).fetchone()[0]
    run_data = dict(run)
    run_data["parameters"] = parameters
    page = {"run": run_data, "rows": rows, "total": int(run["candidate_count"] or 0), "filtered": int(filtered)}
    if more:
        page["filtered_lower_bound"] = True
    return page


def candidate_choices(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read the latest ranking's filter values and exact activity medians, falling back to its rows."""
    run = conn.execute(
        "SELECT run_id, candidate_count, CASE WHEN length(CAST(parameters AS BLOB)) <= ? THEN parameters END"
        " AS parameters FROM candidate_runs ORDER BY run_id DESC LIMIT 1",
        (candidate_engine.RANKING_MAX_PARAMETERS_BYTES,),
    ).fetchone()
    if run is None:
        return ranking_filters.FilterValues().result()
    recorded = None
    raw = run["parameters"]
    if isinstance(raw, str) and f'"{ranking_filters.PARAMETER}"' in raw:
        try:
            parameters = json.loads(raw)
        except (ValueError, RecursionError):
            parameters = None
        proof = ranking_admission.parse_proof(parameters)
        if (
            isinstance(proof, ranking_admission.StoredProof)
            and proof.run_id == run["run_id"]
            and proof.count == run["candidate_count"]
        ):
            with navigation_trace.phase("choices_summary"):
                recorded = ranking_filters.unpack(
                    parameters.get(ranking_filters.PARAMETER), proof.payload_digest, proof.count
                )
    if recorded is None:
        with navigation_trace.phase("choices_rows"):
            recorded = _candidate_choice_rows(conn, int(run["run_id"]))
    return {
        **recorded,
        "method": [key for key in rules_module.METHOD_LABELS if key in recorded["method"]],
        "activity": [key for key in ACTIVITY_CHOICES if key in recorded["activity"]],
        "bgs": sorted({key for value in recorded["bgs"] if (key := state_key(value))}),
    }


def _candidate_choice_rows(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    values = ranking_filters.FilterValues()
    query = (
        f"SELECT status, controlling_power, powerplay_state, {_j('best_method')}, {_j('pp_activity')},"
        f" {_j('faction_state')}, {_j('station_state')}, {_j('best_activity')},"
        " json_extract(evidence, '$.activity_scores') FROM candidates WHERE run_id = ?"
    )
    for row in conn.execute(query, (run_id,)):
        scores = _loads(row[-1], None) if row[0] != "exclu" else None
        values.add(row[0], row[1:-1], scores)
    return values.result()


def lead_activity_stats(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Pour le menu « Activité en tête » des Destinations : ce que chaque activité rapporte sur la dernière table
    (médiane et nombre de systèmes chiffrés, comme la table « Ce que chaque activité rapporte » de l'écran Règles) et
    dans combien de systèmes elle est en tête, non écartés (`lead`) ou tous (`rows`) ; `candidate_choices` le lit dans
    la même passe que les listes."""
    return dict(candidate_choices(conn)["lead"])
