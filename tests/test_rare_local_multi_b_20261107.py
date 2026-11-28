# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic multi-buyer acquisition keeps one canonical global event stream."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import pytest

from emerit import rare_buyer_discovery, rare_local
from emerit.market_facts import RarityBudget
from emerit.rules import load_rules
from tests.test_rare_local import ADDRESS, BASE, NOW, POWER, persist, route, stamp


def _prepare(conn):
    data = route(gains=(100, 150))
    for row in data[0]:
        if row["event"] == "MarketSell":
            row["payload"].update(StolenGoods=False, BlackMarket=False)
    persist(conn, data)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at,controlling_power,powerplay_state) "
        "VALUES(303,'Synthetic Second Buyer',?,?,?,'Fortified')",
        (stamp(BASE), stamp(NOW), POWER),
    )
    conn.execute("UPDATE journal_events SET commander_scope=?", ("a" * 64,))
    conn.commit()
    return data


def _read(conn, addresses=(ADDRESS, 303), **kwargs):
    return rare_local.load_many(
        conn,
        load_rules(),
        now=NOW,
        power=POWER,
        system_addresses=addresses,
        checkpoint=lambda: None,
        cleanup=lambda release: release(),
        **kwargs,
    )


def test_one_capture_matches_canonical_per_system_and_retains_scopes(conn, monkeypatch):
    _prepare(conn)
    calls = []
    original = rare_local._capture_common

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(rare_local, "_capture_common", counted)
    before = conn.total_changes
    shared = rare_buyer_discovery.SharedRarityBudget()
    packet = _read(conn, rarity_budget=shared)
    assert calls == [1] and conn.total_changes == before
    assert packet["coverage"] == {"complete": True, "requested": 2, "examined": 2, "reasons": []}
    assert shared.anchors_used > 0
    for address in (ADDRESS, 303):
        facts = packet["facts_by_system"][address]
        single = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=address)
        scopes = facts.pop("forecast_sale_scopes")
        proofs = facts.pop("forecast_sale_proofs")
        assert facts.pop("power") == POWER
        # Rarity usage reports the shared acquisition, not one B's separate cost.
        shared_usage = facts["coverage"].pop("rarity_usage")
        single["coverage"].pop("rarity_usage")
        assert shared_usage["anchors"] == shared.anchors_used
        assert facts == single
        if address == ADDRESS:
            assert scopes == {lot["sale_event_id"]: "a" * 64 for lot in facts["lots"]}
            assert all(scope == "a" * 64 for scope in facts["forecast_payment_scopes"].values())
            assert all(lot.get("native_sale_quote") for lot in facts["lots"])
            assert set(proofs) == {lot["sale_event_id"] for lot in facts["lots"]}
            assert all(proof["version"] == "native_sale_1" and proof["scope"] == "a" * 64 for proof in proofs.values())
            first = facts["lots"][0]
            assert proofs[first["sale_event_id"]] == {
                "version": "native_sale_1",
                "sale_event_id": first["sale_event_id"],
                "dock_event_id": first["sale_event_id"] - 1,
                "system_address": ADDRESS,
                "market_id": first["market_id"],
                "commodity": first["commodity"],
                "observed_at": first["native_sale_quote"]["observed_at"],
                "price": first["native_sale_quote"]["price"],
                "quantity": first["quantity"],
                "scope": "a" * 64,
            }
        else:
            assert not scopes and not proofs and not facts["lots"]


def test_two_populated_buyers_match_the_canonical_reader(conn):
    events, sales, rarity = route(gains=(100, 150))
    for row in events:
        if row["event_id"] == 16:
            row["payload"]["SystemAddress"] = 303
        if row["event_id"] in {17, 18}:
            row["payload"]["MarketID"] = 33
        if row["event"] == "MarketSell":
            row["payload"].update(StolenGoods=False, BlackMarket=False)
    sales[1].update(system_address=303, market_id=33)
    persist(conn, (events, sales, rarity))
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at,controlling_power,powerplay_state) "
        "VALUES(303,'Synthetic Second Buyer',?,?,?,'Fortified')",
        (stamp(BASE), stamp(NOW), POWER),
    )
    conn.execute("UPDATE journal_events SET commander_scope=?", ("b" * 64,))
    conn.commit()
    packet = _read(conn)
    assert packet["coverage"]["complete"]
    for address in (ADDRESS, 303):
        facts = packet["facts_by_system"][address]
        single = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=address)
        assert facts["lots"] and facts["lots"] == single["lots"]
        assert facts["groups"] == single["groups"]
        assert facts["forecast_payment_scopes"] == single["forecast_payment_scopes"]
        assert set(facts["forecast_sale_scopes"].values()) == {"b" * 64}
        assert set(facts["forecast_sale_proofs"]) == {lot["sale_event_id"] for lot in facts["lots"]}
        assert all(proof["system_address"] == address for proof in facts["forecast_sale_proofs"].values())


@pytest.mark.parametrize(
    "problem",
    [
        "scope_missing",
        "scope_different",
        "intermediate_scope",
        "intermediate_missing",
        "carrier_jump",
        "clear",
        "new_commander",
        "same_time",
        "same_time_transition",
    ],
)
def test_price_proof_is_withheld_when_native_dock_context_is_unverified(conn, problem):
    _prepare(conn)
    sale_id = conn.execute("SELECT event_id FROM sales ORDER BY event_id LIMIT 1").fetchone()[0]
    dock_id = sale_id - 1
    conn.execute("BEGIN IMMEDIATE")
    if problem in {"scope_missing", "scope_different"}:
        scope = None if problem == "scope_missing" else "c" * 64
        conn.execute("UPDATE journal_events SET commander_scope=? WHERE event_id=?", (scope, dock_id))
    elif problem == "same_time":
        sale_at = conn.execute("SELECT timestamp FROM journal_events WHERE event_id=?", (sale_id,)).fetchone()[0]
        conn.execute("UPDATE journal_events SET timestamp=? WHERE event_id=?", (sale_at, dock_id))
    elif problem == "same_time_transition":
        dock_at = conn.execute("SELECT timestamp FROM journal_events WHERE event_id=?", (dock_id,)).fetchone()[0]
        conn.execute("UPDATE journal_events SET timestamp=? WHERE event_id=?", (dock_at, dock_id - 1))
    else:
        kind = {
            "intermediate_scope": "Cargo",
            "intermediate_missing": "Cargo",
            "carrier_jump": "CarrierJump",
            "clear": "ClearSavedGame",
            "new_commander": "NewCommander",
        }[problem]
        scope = None if problem == "intermediate_missing" else "c" * 64 if problem == "intermediate_scope" else "a" * 64
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,system_address,payload,"
            "ingested_at,commander_scope) VALUES(998,1,9998,0,?,?,202,'{}',?,?)",
            (stamp(BASE + timedelta(seconds=275)), kind, stamp(NOW), scope),
        )
    conn.commit()
    packet = _read(conn, addresses=(ADDRESS,))
    facts = packet["facts_by_system"].get(ADDRESS)
    assert facts is not None and sale_id not in facts["forecast_sale_proofs"]
    canonical = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS)
    assert facts["lots"] == canonical["lots"] and facts["groups"] == canonical["groups"]


def test_native_price_can_be_proved_without_an_assigned_payment(conn):
    events, sales, rarity = route(gains=(100,))
    events = [row for row in events if row["event"] != "PowerplayMerits"]
    for row in events:
        if row["event"] == "MarketSell":
            row["payload"].update(StolenGoods=False, BlackMarket=False)
    persist(conn, (events, sales, rarity))
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET commander_scope=?", ("a" * 64,))
    conn.commit()
    packet = _read(conn, addresses=(ADDRESS,))
    facts = packet["facts_by_system"][ADDRESS]
    lot = facts["lots"][0]
    assert lot["merits"] is None
    assert facts["forecast_sale_proofs"][lot["sale_event_id"]]["scope"] == "a" * 64


@pytest.mark.parametrize(
    "problem",
    [
        "carrier",
        "megaship",
        "unknown_station",
        "missing_dock_market",
        "boolean_dock_market",
        "stolen",
        "black_market",
        "ambiguous_json",
    ],
)
def test_price_proof_never_upgrades_invalid_native_sale(conn, problem):
    _prepare(conn)
    sale_id = conn.execute("SELECT event_id FROM sales ORDER BY event_id LIMIT 1").fetchone()[0]
    target = (
        sale_id - 1
        if problem in {"carrier", "megaship", "unknown_station", "missing_dock_market", "boolean_dock_market"}
        else sale_id
    )
    raw = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (target,)).fetchone()[0]
    payload = json.loads(raw)
    if problem == "carrier":
        payload["StationType"] = "FleetCarrier"
    elif problem == "megaship":
        payload["StationType"] = "StationMegaShip"
    elif problem == "unknown_station":
        payload["StationType"] = "SyntheticUnknownStation"
    elif problem == "missing_dock_market":
        payload.pop("MarketID")
    elif problem == "boolean_dock_market":
        payload["MarketID"] = True
    elif problem == "stolen":
        payload["StolenGoods"] = True
    elif problem == "black_market":
        payload["BlackMarket"] = True
    raw = json.dumps(payload)
    if problem == "ambiguous_json":
        raw = raw[:-1] + ',"SellPrice":999}'
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (raw, target))
    conn.commit()
    packet = _read(conn, addresses=(ADDRESS,))
    facts = packet["facts_by_system"].get(ADDRESS)
    assert facts is None or sale_id not in facts["forecast_sale_proofs"]
    if problem in {"megaship", "unknown_station"}:
        assert facts is not None and any(lot["sale_event_id"] == sale_id for lot in facts["lots"])


def test_concurrent_reward_outside_b_remains_in_global_stream(conn):
    data = route(gains=(100,))
    data[0].append(
        {
            "event_id": 998,
            "event": "MissionCompleted",
            "timestamp": stamp(BASE + timedelta(seconds=300)),
            "payload": {"Reward": 4800},
        }
    )
    persist(conn, data)
    packet = _read(conn, addresses=(ADDRESS,))
    facts = packet["facts_by_system"][ADDRESS]
    single = rare_local.load(conn, load_rules(), now=NOW, power=POWER, system_address=ADDRESS)
    assert facts["lots"] == single["lots"]
    assert "payment_unmeasured" in facts["lots"][0]["limitations"]
    assert facts["lots"][0]["merits"] is None


def test_partial_global_budget_withholds_facts_instead_of_claiming_no_payment(conn):
    _prepare(conn)
    packet = _read(conn, budget=rare_local.ReadBudget(max_events=2))
    assert not packet["coverage"]["complete"]
    assert "event_limit" in packet["coverage"]["reasons"]
    assert packet["facts_by_system"] == {}


def test_system_budget_is_shared_and_deduplicated_in_request_order(conn):
    _prepare(conn)
    packet = _read(conn, addresses=(303, ADDRESS, 303), max_systems=1)
    assert list(packet["facts_by_system"]) == [303]
    assert packet["coverage"] == {"requested": 2, "examined": 1, "complete": False, "reasons": ["system_limit"]}


def test_exhausted_rarity_cannot_become_catalogue_payment_evidence(conn):
    _prepare(conn)
    shared = rare_buyer_discovery.SharedRarityBudget(limit=RarityBudget(anchors=0))
    packet = _read(conn, addresses=(ADDRESS,), rarity_budget=shared)
    assert ADDRESS not in packet["facts_by_system"]
    assert packet["coverage"]["complete"] is False
    assert "rarity_unverified" in packet["coverage"]["reasons"]


@pytest.mark.parametrize("conflict", ["other_b", "outside_prefix_old_mined", "missing"])
def test_shared_or_missing_payment_owner_is_refused_globally(conn, conflict):
    _prepare(conn)
    original = conn.execute(
        "SELECT merits_event_id,event_id,system_address,sold_at,mined FROM sales "
        "WHERE merits_event_id IS NOT NULL ORDER BY event_id"
    ).fetchall()
    assert len(original) >= 2
    payment, sale = original[0][0], original[0][1]
    native_other = 999
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,system_address,payload,ingested_at) "
        "VALUES(?,1,9000,0,?,'MarketSell',?,'{}',?)",
        (native_other, stamp(BASE - timedelta(days=60)), 303 if conflict == "other_b" else 999, stamp(NOW)),
    )
    conn.commit()
    rows = [tuple(row) for row in original]
    if conflict == "missing":
        rows = [row for row in rows if row[0] != payment]
    else:
        rows.append((payment, native_other, 303 if conflict == "other_b" else 999, stamp(BASE - timedelta(days=60)), 1))

    class SyntheticConflict:
        """Substitute only the ownership query; never write to the derived table."""

        def __init__(self, inner):
            self.inner = inner
            self.checked = False

        def execute(self, sql, params=()):
            if sql.startswith("SELECT merits_event_id,COUNT(*) AS owner_count"):
                self.checked = True
                values = ",".join("(?,?,?,?,?)" for _ in rows)
                prefix = "WITH sales(merits_event_id,event_id,system_address,sold_at,mined) AS (VALUES " + values + ") "
                return self.inner.execute(prefix + sql, tuple(value for row in rows for value in row) + tuple(params))
            return self.inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    proxy = SyntheticConflict(conn)
    packet = _read(proxy, addresses=(ADDRESS, 303))
    assert proxy.checked and sale > 0
    assert ADDRESS not in packet["facts_by_system"]
    assert packet["coverage"]["complete"] is False
    assert "payment_identity_unverified" in packet["coverage"]["reasons"]
    assert conn.execute("SELECT count(*) FROM sales WHERE event_id=?", (native_other,)).fetchone()[0] == 0


def test_global_payment_query_error_refuses_facts_and_releases_savepoint(conn):
    _prepare(conn)

    class BrokenOwnership:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, sql, params=()):
            if sql.startswith("SELECT merits_event_id,COUNT(*) AS owner_count"):
                raise sqlite3.OperationalError("synthetic ownership read failed")
            return self.inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    with pytest.raises(sqlite3.OperationalError, match="ownership read failed"):
        _read(BrokenOwnership(conn), addresses=(ADDRESS,))
    assert not conn.in_transaction


class SyntheticDerivedAmount:
    """Change only the test's sale SELECT; never write to the derived table."""

    def __init__(self, inner, event_id, amount):
        self.inner, self.event_id, self.amount = inner, event_id, amount
        columns = [row["name"] for row in inner.execute("PRAGMA table_info(sales)")]
        fields = [
            'CASE WHEN event_id=? THEN ? ELSE "merits" END AS "merits"' if name == "merits" else f'"{name}"'
            for name in columns
        ]
        self.subquery = "FROM (SELECT " + ",".join(fields) + " FROM sales) s"

    def execute(self, sql, params=()):
        if sql.startswith("SELECT s.*,j.timestamp AS native_sold_at FROM sales s"):
            sql = sql.replace("FROM sales s", self.subquery, 1)
            params = (self.event_id, self.amount, *params)
        return self.inner.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self.inner, name)


@pytest.mark.parametrize("amount", [99, -1, None])
def test_unproved_derived_payment_correction_is_not_used(conn, amount):
    _prepare(conn)
    event_id = conn.execute("SELECT event_id FROM sales ORDER BY event_id LIMIT 1").fetchone()[0]
    packet = _read(SyntheticDerivedAmount(conn, event_id, amount), addresses=(ADDRESS, 303))
    assert ADDRESS not in packet["facts_by_system"]
    assert 303 in packet["facts_by_system"]
    assert "payment_correction_unverified" in packet["coverage"]["reasons"]


def test_equal_native_and_derived_zero_remains_a_known_zero(conn):
    _prepare(conn)
    event_id, payment_id = conn.execute(
        "SELECT event_id,merits_event_id FROM sales WHERE merits_event_id IS NOT NULL ORDER BY event_id LIMIT 1"
    ).fetchone()
    row = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (payment_id,)).fetchone()
    payload = json.loads(row[0])
    payload["MeritsGained"] = 0
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(payload), payment_id))
    conn.commit()
    packet = _read(SyntheticDerivedAmount(conn, event_id, 0), addresses=(ADDRESS,))
    facts = packet["facts_by_system"][ADDRESS]
    lot = next(lot for lot in facts["lots"] if lot["sale_event_id"] == event_id)
    assert lot["merits"] == 0 and lot["merits_event_id"] == payment_id
    assert packet["coverage"]["complete"]


@pytest.mark.parametrize("problem", ["wrong_event", "wrong_scope", "boolean", "negative"])
def test_native_payment_must_have_matching_scope_type_and_amount(conn, problem):
    _prepare(conn)
    payment_id = conn.execute(
        "SELECT merits_event_id FROM sales WHERE merits_event_id IS NOT NULL ORDER BY event_id LIMIT 1"
    ).fetchone()[0]
    row = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (payment_id,)).fetchone()
    payload = json.loads(row[0])
    conn.execute("BEGIN IMMEDIATE")
    if problem == "wrong_event":
        conn.execute("UPDATE journal_events SET event='MarketBuy' WHERE event_id=?", (payment_id,))
    elif problem == "wrong_scope":
        conn.execute("UPDATE journal_events SET commander_scope=? WHERE event_id=?", ("c" * 64, payment_id))
    else:
        payload["MeritsGained"] = True if problem == "boolean" else -1
        conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(payload), payment_id))
    conn.commit()
    packet = _read(conn, addresses=(ADDRESS,))
    assert ADDRESS not in packet["facts_by_system"]
    assert "payment_correction_unverified" in packet["coverage"]["reasons"]


def test_python_work_budget_is_shared_across_buyers(conn):
    _prepare(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany(
        "INSERT INTO systems(system_address,name,first_seen_at,last_seen_at) VALUES(?,?,?,?)",
        [(address, "Synthetic buyer", stamp(BASE), stamp(NOW)) for address in range(304, 319)],
    )
    conn.executemany(
        "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,payload,ingested_at) "
        "VALUES(1,?,0,?,'Shutdown','{}',?)",
        [(5000 + index, stamp(BASE), stamp(NOW)) for index in range(3000)],
    )
    conn.commit()
    packet = _read(conn, addresses=tuple(range(303, 319)), budget=rare_local.ReadBudget(max_events=4000))
    assert packet["coverage"]["complete"] is False
    assert "shared_work_limit" in packet["coverage"]["reasons"]
    assert 0 < packet["coverage"]["examined"] < 16


def test_cancellation_during_derive_releases_savepoint(conn, monkeypatch):
    _prepare(conn)
    original = rare_local._contexts

    def cancel_during_context(events, *, checkpoint=None):
        def stop():
            raise TimeoutError("synthetic context cancellation")

        return original(events, checkpoint=stop)

    monkeypatch.setattr(rare_local, "_contexts", cancel_during_context)
    with pytest.raises(TimeoutError, match="synthetic context cancellation"):
        _read(conn, addresses=(ADDRESS,))
    assert not conn.in_transaction


def test_cancellation_inside_python_capture_releases_savepoint(conn):
    _prepare(conn)
    count = 0

    def cancelled():
        nonlocal count
        count += 1
        if count == 3:
            raise TimeoutError("synthetic cancellation")

    with pytest.raises(TimeoutError, match="synthetic cancellation"):
        rare_local.load_many(
            conn,
            load_rules(),
            now=NOW,
            power=POWER,
            system_addresses=[ADDRESS],
            checkpoint=cancelled,
            cleanup=lambda release: release(),
        )
    assert not conn.in_transaction
    assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] >= 2


def test_sqlite_one_shot_interruption_releases_savepoint_and_reuses_connection(conn):
    _prepare(conn)
    calls = 0
    interrupted = False

    def progress():
        nonlocal calls, interrupted
        calls += 1
        if calls >= 20 and not interrupted:
            interrupted = True
            return 1
        return 0

    conn.set_progress_handler(progress, 1)
    try:
        with pytest.raises(sqlite3.OperationalError, match="interrupt"):
            _read(conn, addresses=(ADDRESS,))
        assert interrupted and not conn.in_transaction
        assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] >= 2
    finally:
        conn.set_progress_handler(None, 0)


@pytest.mark.parametrize("phase", ["select", "release"])
def test_external_cleanup_suspends_persistent_sqlite_handler_and_restores_it(conn, phase):
    _prepare(conn)
    armed = False
    cancelled = False

    def progress():
        return int(armed)

    class Proxy:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, sql, *args):
            nonlocal armed, cancelled
            if phase == "select" and sql.startswith("SELECT event_id,timestamp,event,system_address"):
                armed = cancelled = True
                conn.set_progress_handler(progress, 1)
            return self.inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    def cleanup(release):
        nonlocal armed, cancelled
        if phase == "release":
            armed = cancelled = True
            conn.set_progress_handler(progress, 1)
        conn.set_progress_handler(None, 0)
        try:
            release()
        finally:
            conn.set_progress_handler(progress, 1)

    def outer_checkpoint():
        if cancelled:
            raise TimeoutError("synthetic cancelled generation")

    try:
        if phase == "select":
            with pytest.raises(sqlite3.OperationalError, match="interrupt"):
                rare_local.load_many(
                    Proxy(conn),
                    load_rules(),
                    now=NOW,
                    power=POWER,
                    system_addresses=[ADDRESS],
                    checkpoint=outer_checkpoint,
                    cleanup=cleanup,
                )
        else:
            rare_local.load_many(
                Proxy(conn),
                load_rules(),
                now=NOW,
                power=POWER,
                system_addresses=[ADDRESS],
                checkpoint=outer_checkpoint,
                cleanup=cleanup,
            )
        assert not conn.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="interrupt"):
            conn.execute("SELECT count(*) FROM systems").fetchone()
        with pytest.raises(TimeoutError, match="cancelled generation"):
            outer_checkpoint()
    finally:
        conn.set_progress_handler(None, 0)
    assert conn.execute("SELECT count(*) FROM systems").fetchone()[0] >= 2


@pytest.mark.parametrize("invalid", [[True], [0], [-1], [1.5], [1] * 81])
def test_invalid_address_requests_are_refused_before_capture(conn, invalid):
    with pytest.raises(ValueError):
        _read(conn, addresses=invalid)


def test_wrong_native_scope_never_becomes_owner(conn):
    _prepare(conn)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET commander_scope='bad' WHERE event='MarketSell'")
    conn.commit()
    packet = _read(conn, addresses=(ADDRESS,))
    assert ADDRESS not in packet["facts_by_system"]
    assert "payment_correction_unverified" in packet["coverage"]["reasons"]
    json.dumps(packet, allow_nan=False)
