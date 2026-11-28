# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole factual three-stop packets from independent synthetic market inputs."""

from __future__ import annotations

import hashlib
import json
import zlib
from copy import deepcopy
from dataclasses import replace

import pytest

from emerit import market_selection, rare_circuits, rare_ship_plan
from emerit.journal.market_snapshot import snapshot_ops
from emerit.storage import repo
from tests.test_rare_ship_plan import AT, COLLECTION, NOW, RULES, selected, station

FIRST = "zsyntheticrare"
SECOND = "asyntheticrare"
SEED_PACKET = {
    "basket_id": "received-two-origin-basket",
    "purchases": (
        {
            "origin_key": (2, 11),
            "commodity": FIRST,
            "purchase_event_id": 101,
            "purchase_at": "2026-09-12T10:00:00.000000Z",
        },
        {
            "origin_key": (3, 12),
            "commodity": SECOND,
            "purchase_event_id": 102,
            "purchase_at": "2026-09-12T11:00:00.000000Z",
        },
    ),
    "sale_key": (1, 10),
    "sale_event_ids": (201, 202, 203),
    "last_sale_at": "2026-09-12T12:30:00.000000Z",
}


def route(packet=SEED_PACKET):
    return rare_circuits.HistoryTwoOriginRouteSeed(
        packet["basket_id"],
        tuple(rare_circuits.HistoryRoutePurchase(**purchase) for purchase in packet["purchases"]),
        packet["sale_key"],
        packet["sale_event_ids"],
        packet["last_sale_at"],
    )


def session_context():
    """Literal source receipt for the existing public selected() fixture."""
    return {
        "source_kind": "session",
        "selection_key": (COLLECTION, "owner", 0, "save"),
        "loadout_ref": (
            ("file_name", None),
            ("line_no", None),
            ("timestamp", None),
            ("sha256", "synthetic"),
            ("event_id", 1),
        ),
        "equipment_at": AT,
        "ship_name": None,
        "ship_model": None,
        "scenario": "empty_hold_assumption",
        "nominal_capacity": 20,
        "usable_space": 20,
        "retained_cargo": 0,
        "cargo_at": None,
        "required_pad": "M",
        "reference_maximum_range": 40.0,
        "required_pad_source": "selected_input",
        "future_budget": None,
    }


def capture(conn, market, name, items):
    payload = {
        "timestamp": AT,
        "MarketID": market,
        "StationName": f"Port {market}",
        "StarSystem": name,
        "StationType": "Coriolis",
        "Items": items,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    for operation, arguments in snapshot_ops(raw, payload, "synthetic", None):
        operation(conn, *arguments)
    digest = hashlib.sha256(raw).hexdigest()
    identity = conn.execute(
        "SELECT rowid FROM market_snapshots WHERE market_id=? AND sha256=?", (market, digest)
    ).fetchone()[0]
    return {
        "snapshot_id": identity,
        "sha256": digest,
        "raw_bytes": len(raw),
        "compressed_bytes": len(zlib.compress(raw, 6)),
    }


def fixture(conn, *, stock=32, second_rare=True):
    """Ingest real current captures, including attractive wrong-origin decoys."""
    repo.set_meta(conn, "fleet:dataset_id", COLLECTION)
    for address, name, x, market in ((1, "Sale", 0, 10), (2, "First", 120, 11), (3, "Second", 60, 12)):
        repo.upsert_system(conn, address, name, x, 0, 0, AT)
        station(conn, market, address, name)
        conn.execute("UPDATE stations SET status='Normal',status_at=? WHERE market_id=?", (AT, market))
    snapshots = {
        11: capture(
            conn,
            11,
            "First",
            [
                {"Name": FIRST, "Rare": True, "BuyPrice": 111, "Stock": stock, "SellPrice": 2, "Demand": 5},
                {"Name": SECOND, "Rare": True, "BuyPrice": 9900, "Stock": 99, "SellPrice": 2, "Demand": 5},
            ],
        ),
        12: capture(
            conn,
            12,
            "Second",
            [
                {"Name": SECOND, "Rare": second_rare, "BuyPrice": 222, "Stock": 47, "SellPrice": 3, "Demand": 6},
                {"Name": FIRST, "Rare": True, "BuyPrice": 8800, "Stock": 88, "SellPrice": 3, "Demand": 6},
            ],
        ),
        10: capture(
            conn,
            10,
            "Sale",
            [
                {"Name": FIRST, "Rare": True, "BuyPrice": 0, "Stock": 0, "SellPrice": 555, "Demand": 70},
                {"Name": SECOND, "Rare": True, "BuyPrice": 0, "Stock": 0, "SellPrice": 666, "Demand": 80},
            ],
        ),
    }
    # IDs are inputs allocated by public ingestion, never extracted from a draft.
    quote_ids = {
        (row["market_id"], row["commodity"]): row["obs_id"]
        for row in conn.execute("SELECT obs_id,market_id,commodity FROM market_observations WHERE is_latest=1")
    }
    return {"snapshots": snapshots, "quote_ids": quote_ids}


# Stable shared inputs for UI consumer tests; each fixture needs fresh market tables.
seed = route
fixture_three = fixture


def rarity(inputs, market, *, value=True):
    received = inputs["snapshots"][market]
    return {
        "observed_at": AT,
        "snapshot_ids": (received["snapshot_id"],),
        "sha256s": (received["sha256"],),
        "status": "explicit",
        "value": value,
        "relation": "at_or_before",
    }


def identity(inputs, market, symbol):
    return {
        **rarity(inputs, market),
        "market_id": market,
        "commodity": symbol,
        "conflicting_report": False,
        "conflicting_market_id": None,
        "conflicting_at": None,
    }


def usage(inputs, markets=(11, 12, 10)):
    # One native payload per exact port; the two sale members share its payload.
    received = [inputs["snapshots"][market] for market in markets]
    compressed = sum(item["compressed_bytes"] for item in received)
    return {
        "anchors": len(markets),
        "payloads": len(markets),
        "compressed_reserved": compressed,
        "compressed_read": compressed,
        "decompressed_bytes": sum(item["raw_bytes"] for item in received),
        "blob_opens": len(markets),
        "decompressions": len(markets),
        "parses": len(markets),
        "peak_cached_maps": len(markets),
    }


def port(address, market, name, x):
    return {
        "system_address": address,
        "market_id": market,
        "system_name": name,
        "station_name": f"Port {market}",
        "coordinates": (float(x), 0.0, 0.0),
        "max_pad": "L",
        "approach_ls": None,
        "closed": False,
        "station_at": AT,
        "station_source": "synthetic",
        "access": None,
        "legal": None,
        "status": "Normal",
        "status_at": AT,
        "coordinates_record_at": AT,
    }


def quote(inputs, market, key, price, quantity):
    return {
        "commodity": key,
        "price": price,
        "quantity": quantity,
        "observed_at": AT,
        "observation_id": inputs["quote_ids"][(market, key)],
        "source": "local",
    }


def expected_packet(inputs, *, stock=32, context=None):
    """An explicit oracle from the fixture's inputs, not from reader output."""
    return {
        "kind": "history_route",
        "version": 2,
        "status": "conditional",
        "reasons": [],
        "seed": deepcopy(SEED_PACKET),
        "at": "2026-09-14T20:00:00Z",
        "source_context": session_context() if context is None else deepcopy(context),
        "source_dataset_id": None,
        "stops": [
            {
                "side": "buy",
                "system_address": 2,
                "market_id": 11,
                "port": port(2, 11, "First", 120),
                "status": "conditional",
                "reasons": [],
                "pad_fit": True,
                "index": 0,
            },
            {
                "side": "buy",
                "system_address": 3,
                "market_id": 12,
                "port": port(3, 12, "Second", 60),
                "status": "conditional",
                "reasons": [],
                "pad_fit": True,
                "index": 1,
            },
            {
                "side": "sell",
                "system_address": 1,
                "market_id": 10,
                "port": port(1, 10, "Sale", 0),
                "status": "conditional",
                "reasons": [],
                "pad_fit": True,
                "index": 2,
            },
        ],
        "lines": [
            {
                "commodity": FIRST,
                "status": "conditional",
                "reasons": [],
                "purchase_quote": quote(inputs, 11, FIRST, 111, stock),
                "sale_quote": quote(inputs, 10, FIRST, 555, 70),
                "commodity_identity": identity(inputs, 11, FIRST),
                "purchase_rarity": rarity(inputs, 11),
                "sale_rarity": rarity(inputs, 10),
                "purchase_status": "conditional",
                "sale_status": "conditional",
                "purchase_reasons": [],
                "sale_reasons": [],
                "purchase_pad_fit": True,
                "sale_pad_fit": True,
                "purchase_stop_index": 0,
                "origin_key": [2, 11],
            },
            {
                "commodity": SECOND,
                "status": "conditional",
                "reasons": [],
                "purchase_quote": quote(inputs, 12, SECOND, 222, 47),
                "sale_quote": quote(inputs, 10, SECOND, 666, 80),
                "commodity_identity": identity(inputs, 12, SECOND),
                "purchase_rarity": rarity(inputs, 12),
                "sale_rarity": rarity(inputs, 10),
                "purchase_status": "conditional",
                "sale_status": "conditional",
                "purchase_reasons": [],
                "sale_reasons": [],
                "purchase_pad_fit": True,
                "sale_pad_fit": True,
                "purchase_stop_index": 1,
                "origin_key": [3, 12],
            },
        ],
        "coverage": {"scope": "exact_history_ports", "complete": True, "quote_count": 4, "rarity_usage": usage(inputs)},
    }


def unavailable_packet(*, reasons, source_kind, context=None, dataset=None):
    """The complete refusal shell, including both unavailable purchase members."""
    source = {"source_kind": source_kind} if context is None else {**deepcopy(context), "source_kind": source_kind}
    return {
        "kind": "history_route",
        "version": 2,
        "status": "unavailable",
        "reasons": list(reasons),
        "seed": deepcopy(SEED_PACKET),
        "at": None,
        "source_context": source,
        "source_dataset_id": dataset,
        "stops": [
            {
                "side": "buy",
                "system_address": 2,
                "market_id": 11,
                "port": None,
                "status": "unavailable",
                "reasons": list(reasons),
                "pad_fit": None,
                "index": 0,
            },
            {
                "side": "buy",
                "system_address": 3,
                "market_id": 12,
                "port": None,
                "status": "unavailable",
                "reasons": list(reasons),
                "pad_fit": None,
                "index": 1,
            },
            {
                "side": "sell",
                "system_address": 1,
                "market_id": 10,
                "port": None,
                "status": "unavailable",
                "reasons": list(reasons),
                "pad_fit": None,
                "index": 2,
            },
        ],
        "lines": [
            {
                "commodity": FIRST,
                "status": "unavailable",
                "reasons": list(reasons),
                "purchase_quote": None,
                "sale_quote": None,
                "purchase_rarity": None,
                "sale_rarity": None,
                "purchase_status": "unavailable",
                "sale_status": "unavailable",
                "purchase_reasons": list(reasons),
                "sale_reasons": list(reasons),
                "purchase_pad_fit": None,
                "sale_pad_fit": None,
                "purchase_stop_index": 0,
                "origin_key": [2, 11],
            },
            {
                "commodity": SECOND,
                "status": "unavailable",
                "reasons": list(reasons),
                "purchase_quote": None,
                "sale_quote": None,
                "purchase_rarity": None,
                "sale_rarity": None,
                "purchase_status": "unavailable",
                "sale_status": "unavailable",
                "purchase_reasons": list(reasons),
                "sale_reasons": list(reasons),
                "purchase_pad_fit": None,
                "sale_pad_fit": None,
                "purchase_stop_index": 1,
                "origin_key": [3, 12],
            },
        ],
        "coverage": {"scope": "exact_history_ports", "complete": False, "quote_count": 0, "rarity_usage": {}},
    }


def read(conn, *, seed=None, ship=None, **kwargs):
    return rare_ship_plan.load_history_draft(
        conn,
        RULES,
        now=NOW,
        seed=route() if seed is None else seed,
        selected=selected() if ship is None else ship,
        **kwargs,
    )


def assert_packet(actual, expected):
    assert rare_circuits._typed_fact_key(actual) == rare_circuits._typed_fact_key(expected)


@pytest.mark.parametrize("cargo", ["other_ship", "current_empty", "current_full", "current_unknown"])
@pytest.mark.parametrize(
    "stock,purchase_status,whole_status,reasons",
    [
        (32, "conditional", "conditional", []),
        (0, "unavailable", "partial", ["stock_zero"]),
        (None, "partial", "partial", ["stock_unknown"]),
    ],
)
def test_whole_current_packet_keeps_chronological_members_and_queries_only_four_exact_quotes(
    conn, monkeypatch, cargo, stock, purchase_status, whole_status, reasons
):
    inputs = fixture(conn, stock=stock)
    ship = selected()
    context = session_context()
    if cargo == "current_empty":
        ship.update(is_current=True, cargo_qualified=True, cargo_count=0, free_capacity=20, cargo_at=AT)
        context.update(
            scenario="received_cargo",
            usable_space=20,
            retained_cargo=0,
            cargo_at=AT,
            required_pad_source="session_setting",
        )
    elif cargo == "current_full":
        ship.update(is_current=True, cargo_qualified=True, cargo_count=20, free_capacity=0, cargo_at=AT)
        context.update(
            scenario="received_cargo",
            usable_space=0,
            retained_cargo=20,
            cargo_at=AT,
            required_pad_source="session_setting",
        )
    elif cargo == "current_unknown":
        ship.update(is_current=True, cargo_qualified=False, free_capacity=7)
        context.update(
            scenario="unknown_current_hold",
            usable_space=None,
            retained_cargo=None,
            required_pad_source="session_setting",
        )
    expected = expected_packet(inputs, stock=stock, context=context)
    expected["status"] = whole_status
    expected["reasons"] = reasons.copy()
    expected["lines"][0].update(
        status=purchase_status, purchase_status=purchase_status, reasons=reasons.copy(), purchase_reasons=reasons.copy()
    )
    before = deepcopy(ship)
    seed = route()
    monkeypatch.setattr(rare_ship_plan, "_discover_origins", lambda *_args, **_kwargs: pytest.fail("Global discovery"))
    monkeypatch.setattr(
        rare_circuits, "plan_two_port", lambda *_args, **_kwargs: pytest.fail("Unproved loop or allocation")
    )
    traces = []
    changes = conn.total_changes
    conn.set_trace_callback(traces.append)
    try:
        result = read(conn, seed=seed, ship=ship)
    finally:
        conn.set_trace_callback(None)
    assert_packet(result, expected)
    assert conn.total_changes == changes and ship == before and seed.packet() == SEED_PACKET
    queries = [sql for sql in traces if "FROM market_observations" in sql]
    assert len(queries) == 4
    for query, (market, key) in zip(queries, ((11, FIRST), (12, SECOND), (10, FIRST), (10, SECOND)), strict=True):
        assert f"market_id={market}" in query and f"commodity='{key}'" in query
    assert len([sql for sql in traces if "FROM markets m" in sql]) == 3


def test_three_distinct_markets_in_one_system_keep_both_purchase_indices(conn):
    inputs = fixture_three(conn)
    conn.execute("UPDATE stations SET system_address=1,star_system='Sale' WHERE market_id IN (11,12)")
    packet = deepcopy(SEED_PACKET)
    packet["purchases"][0]["origin_key"] = (1, 11)
    packet["purchases"][1]["origin_key"] = (1, 12)
    expected = expected_packet(inputs)
    expected["seed"] = packet
    for index, market in ((0, 11), (1, 12)):
        expected["stops"][index]["system_address"] = 1
        expected["stops"][index]["port"].update(system_address=1, system_name="Sale", coordinates=(0.0, 0.0, 0.0))
        expected["lines"][index]["origin_key"] = [1, market]
    assert_packet(read(conn, seed=route(packet)), expected)


@pytest.mark.parametrize("index", [0, 1, 2])
def test_changed_identity_keeps_all_stops_and_members_without_a_substitute(conn, index):
    inputs = fixture(conn)
    market = (11, 12, 10)[index]
    conn.execute("UPDATE stations SET system_address=999 WHERE market_id=?", (market,))
    expected = expected_packet(inputs)
    expected["stops"][index].update(
        port=None, status="refused", reasons=["history_port_identity_changed"], pad_fit=None
    )
    if index < 2:
        affected = [expected["lines"][index]]
        prefix, unknown = "purchase", "origin_quote_unknown"
        expected["status"] = "partial"
        expected["coverage"].update(quote_count=3, rarity_usage=usage(inputs))
    else:
        affected = expected["lines"]
        prefix, unknown = "sale", "sale_quote_unknown"
        expected["status"] = "refused"
        expected["coverage"].update(quote_count=2, rarity_usage=usage(inputs))
    expected["reasons"] = ["history_port_identity_changed", unknown]
    for line in affected:
        line.update(status="refused", reasons=expected["reasons"].copy())
        line.update(
            {
                f"{prefix}_quote": None,
                f"{prefix}_rarity": None,
                f"{prefix}_status": "refused",
                f"{prefix}_reasons": expected["reasons"].copy(),
                f"{prefix}_pad_fit": None,
            }
        )
    assert_packet(read(conn), expected)


@pytest.mark.parametrize(
    "case",
    ["unknown_port", "missing_purchase", "missing_sale", "conflict", "excluded", "pad", "rarity", "future_quote"],
)
def test_whole_packet_retains_missing_or_refused_current_facts_for_the_right_member(conn, case):
    inputs = fixture(conn, second_rare=case != "rarity")
    expected = expected_packet(inputs)
    line = expected["lines"][1]
    kwargs = {}
    if case == "unknown_port":
        conn.execute("UPDATE stations SET system_address=NULL WHERE market_id=12")
        reasons = ["history_port_unknown", "origin_quote_unknown"]
        expected["stops"][1].update(port=None, status="unavailable", reasons=["history_port_unknown"], pad_fit=None)
        line.update(
            purchase_quote=None,
            purchase_rarity=None,
            purchase_status="unavailable",
            purchase_reasons=reasons.copy(),
            purchase_pad_fit=None,
        )
        expected["coverage"].update(quote_count=3, rarity_usage=usage(inputs))
        status = "unavailable"
    elif case in {"missing_purchase", "conflict"}:
        if case == "missing_purchase":
            conn.execute("DELETE FROM market_observations WHERE market_id=12 AND commodity=?", (SECOND,))
            reasons = ["origin_quote_unknown"]
        else:
            conn.execute(
                "INSERT INTO market_observations(market_id,commodity,buy_price,supply,observed_at,last_confirmed_at,source,is_latest,change_kind) VALUES (12,?,777,77,?,?,'synthetic',1,'change')",
                (SECOND, AT, AT),
            )
            reasons = ["latest_quote_conflict", "origin_quote_unknown"]
        line.update(
            purchase_quote=None, purchase_rarity=None, purchase_status="unavailable", purchase_reasons=reasons.copy()
        )
        expected["coverage"].update(quote_count=3, rarity_usage=usage(inputs))
        status = "unavailable"
    elif case == "missing_sale":
        conn.execute("DELETE FROM market_observations WHERE market_id=10 AND commodity=?", (SECOND,))
        reasons = ["sale_quote_unknown"]
        line.update(sale_quote=None, sale_rarity=None, sale_status="unavailable", sale_reasons=reasons.copy())
        expected["coverage"]["quote_count"] = 3
        status = "unavailable"
    elif case == "excluded":
        kwargs["selection"] = market_selection.Snapshot({3: frozenset({12})})
        reasons = ["origin_market_unavailable"]
        expected["stops"][1].update(status="refused", reasons=reasons.copy())
        line.update(purchase_status="refused", purchase_reasons=reasons.copy())
        status = "refused"
    elif case == "pad":
        conn.execute("UPDATE stations SET max_pad='S' WHERE market_id=12")
        reasons = ["pad_incompatible"]
        expected["stops"][1]["port"]["max_pad"] = "S"
        expected["stops"][1].update(status="refused", reasons=reasons.copy(), pad_fit=False)
        line.update(purchase_status="refused", purchase_reasons=reasons.copy(), purchase_pad_fit=False)
        status = "refused"
    elif case == "rarity":
        reasons = ["rarity_sources_disagree"]
        line.update(purchase_rarity=rarity(inputs, 12, value=False))
        line["commodity_identity"] = {
            **identity(inputs, 11, SECOND),
            "conflicting_report": True,
            "conflicting_market_id": 12,
            "conflicting_at": AT,
        }
        status = "partial"
    else:
        conn.execute(
            "UPDATE market_observations SET observed_at='2026-09-14T21:00:00Z' WHERE market_id=12 AND commodity=?",
            (SECOND,),
        )
        reasons = ["origin_quote_date_unknown"]
        line["purchase_quote"]["observed_at"] = None
        line.update(purchase_status="unavailable", purchase_reasons=reasons.copy())
        status = "unavailable"
    line.update(status=status, reasons=reasons.copy())
    expected.update(status="partial", reasons=reasons.copy())
    assert_packet(read(conn, **kwargs), expected)


def role_context():
    capacity = rare_circuits.BudgetEvidence(200, "user", "t", AT, "declared")
    reserves = rare_circuits.BudgetEvidence(20, "user", "t", AT, "declared")
    context = replace(
        rare_circuits.PlanningContext(**session_context()),
        source_kind="role",
        selection_key=None,
        loadout_ref=(),
        equipment_at=None,
        scenario="future_configuration_budget",
        nominal_capacity=200,
        usable_space=None,
        retained_cargo=None,
        reference_maximum_range=None,
        required_pad_source="user",
        future_budget=rare_circuits.FutureCargoBudget(capacity, reserves, "rare", "declared", "synthetic-role"),
    )
    evidence = {"value": 200, "origin": "user", "unit": "t", "at": AT, "source": "declared", "reference": ()}
    expected = session_context()
    expected.update(
        source_kind="role",
        selection_key=None,
        loadout_ref=(),
        equipment_at=None,
        scenario="future_configuration_budget",
        nominal_capacity=200,
        usable_space=None,
        retained_cargo=None,
        reference_maximum_range=None,
        required_pad_source="user",
        future_budget={
            "capacity": evidence,
            "reserves": {**evidence, "value": 20},
            "role_key": "rare",
            "mode": "declared",
            "role_fingerprint": "synthetic-role",
            "role_fields": (),
            "rejected_budget_evidence": (),
        },
    )
    return context, expected


def test_explicit_role_without_a_fleet_dataset_keeps_its_complete_context(conn):
    inputs = fixture(conn)
    repo.set_meta(conn, "fleet:dataset_id", "a-different-session-dataset")
    context, expected_context = role_context()
    expected = expected_packet(inputs, context=expected_context)
    traces = []
    conn.set_trace_callback(traces.append)
    try:
        result = read(conn, ship={"status": "pending"}, planning_context=context, source_dataset_id=None)
    finally:
        conn.set_trace_callback(None)
    assert_packet(result, expected)
    assert not any("fleet:dataset_id" in sql for sql in traces)


def test_explicit_role_dataset_change_keeps_the_complete_unavailable_route_without_fallback(conn):
    fixture(conn)
    context, expected_context = role_context()
    traces = []
    conn.set_trace_callback(traces.append)
    try:
        result = read(conn, planning_context=context, source_dataset_id="replaced-role-dataset")
    finally:
        conn.set_trace_callback(None)
    assert_packet(
        result,
        unavailable_packet(
            reasons=["selected_dataset_changed"],
            source_kind="role",
            context=expected_context,
            dataset="replaced-role-dataset",
        ),
    )
    assert not any("FROM market_observations" in sql or "FROM markets m" in sql for sql in traces)


def test_pending_role_factory_is_pure_and_keeps_the_entire_three_stop_shell(monkeypatch):
    monkeypatch.setattr(
        rare_ship_plan, "_session_planning_context", lambda *_args, **_kwargs: pytest.fail("Session fallback")
    )
    context = {"status": "pending", "selection_key": ("rare", "pending-role")}
    before = deepcopy(context)
    result = rare_ship_plan.unavailable_history_draft(
        route(),
        reasons=("rare_role_pending",),
        source_kind="role",
        source_context=context,
        source_dataset_id="role-dataset",
    )
    assert_packet(
        result,
        unavailable_packet(reasons=["rare_role_pending"], source_kind="role", context=context, dataset="role-dataset"),
    )
    assert context == before


@pytest.mark.parametrize("bad_seed", [{}, [], True])
def test_unowned_seed_shapes_are_refused_before_any_sql(conn, bad_seed):
    traces = []
    conn.set_trace_callback(traces.append)
    try:
        with pytest.raises(TypeError):
            rare_ship_plan.load_history_draft(conn, RULES, now=NOW, seed=bad_seed, selected=selected())
    finally:
        conn.set_trace_callback(None)
    assert traces == []


def test_cancellation_releases_only_the_reader_savepoint_and_preserves_the_caller(conn):
    fixture(conn)
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO meta(key,value) VALUES ('synthetic:two-origin-caller','retained')")
    traces = []
    conn.set_trace_callback(traces.append)

    def cancelled_after_an_actual_quote():
        if any("FROM market_observations" in sql for sql in traces):
            raise RuntimeError("Synthetic history cancellation")

    try:
        with pytest.raises(RuntimeError, match="Synthetic history cancellation"):
            read(conn, checkpoint=cancelled_after_an_actual_quote)
    finally:
        conn.set_trace_callback(None)
    assert conn.in_transaction
    assert conn.execute("SELECT value FROM meta WHERE key='synthetic:two-origin-caller'").fetchone()[0] == "retained"
    assert any("SAVEPOINT rare_history_draft_read" in sql for sql in traces)
    assert any("RELEASE SAVEPOINT rare_history_draft_read" in sql for sql in traces)
    assert not any(sql.strip().upper() in {"COMMIT", "ROLLBACK"} for sql in traces)
