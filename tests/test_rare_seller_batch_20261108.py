"""Bounded seller projections use the real discovery and central forecast."""

import sqlite3
import time
from dataclasses import replace

import pytest

from emerit import market_selection, rare_local, rare_nearby, rare_seller_batch, trials
from emerit.app.engine import RareReadCancelled
from emerit.candidates import CandidateSelectionChanged
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_fleet import add
from tests.test_rare_buyer_discovery import POWER
from tests.test_rare_buyer_discovery import buyer_db as buyer_db
from tests.test_rare_catalogue_plan import AT, NOW, RULES, SHIP, port, quote
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_forecast import evidence
from tests.test_rare_role_reader import context as role_context
from tests.test_rare_ship_plan import AT as NATIVE_AT
from tests.test_ship_roles_engine import owner as owner


def listing(conn):
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)
    conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id IN (10,20)")
    conn.execute("UPDATE stations SET star_system=CASE market_id WHEN 10 THEN 'Destination' ELSE 'Origin' END")
    conn.execute("UPDATE markets SET system_name=CASE market_id WHEN 10 THEN 'Destination' ELSE 'Origin' END")
    return rare_nearby.read(conn, rare_nearby.Request("Departure", 300), now=NOW, include_catalogue=True)


def request(nearby, offers=None, *, mode="visible_batch"):
    return rare_seller_batch.Request(
        nearby, tuple(nearby.seller_offers if offers is None else offers), "panel-a", 1, 0, mode, ("context",)
    )


def read(conn, value, **extra):
    return rare_seller_batch.read(
        conn,
        value,
        RULES,
        now=NOW,
        power=POWER,
        selected=SHIP,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        **extra,
    )


def test_real_seller_buyer_forecast_uses_dated_quotes(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    selected = next(item for item in near.seller_offers if item.market_id == 20)
    result = read(conn, request(near, [selected], mode="selected_row"))
    row = result["rows"][0]
    assert row["status"] == "estimated" and row["rate_source"] == "model_c" and row["rate"] > 0
    assert row["best"]["offer"]["port"]["market_id"] == 10
    assert row["best"]["forecast"]["quantity"] == 456
    assert result["actions_current"] is False and result["coverage"]["complete"] is False
    assert row["best"]["trips"]["repeat"]["duration_seconds"] > 0


def test_sixteen_offers_share_one_later_witness_even_outside_the_radius(conn, monkeypatch):
    from tests.test_rare_remote_search import witness_route
    from tests.test_rare_ship_plan import capture

    witness_route(conn, sellers=16)
    when = NOW.replace(hour=20)
    capture(conn, market=999, name="Distant witness", commodity="newrare", at="2026-11-06T18:00:00Z", stock=0, ask=0)
    near = rare_nearby.read(conn, rare_nearby.Request("Departure", 200), now=when, include_catalogue=True)
    sellers = tuple(item for item in near.seller_offers if item.commodity == "newrare")
    assert len(sellers) == 16 and all(item.rarity_market_id == 999 for item in sellers)
    opened = []
    original = repo.MarketSnapshotSource.open_payload

    def open_payload(source, snapshot_id):
        opened.append(snapshot_id)
        return original(source, snapshot_id)

    monkeypatch.setattr(repo.MarketSnapshotSource, "open_payload", open_payload)
    for order in (sellers, tuple(reversed(sellers))):
        opened.clear()
        result = rare_seller_batch.read(
            conn,
            request(near, order),
            RULES,
            now=when,
            power=POWER,
            selected=SHIP,
            selection=market_selection.load(conn),
            checkpoint=lambda: None,
        )
        assert len(opened) == 1
        assert len(result["rows"]) == 16
        for row in result["rows"]:
            assert row["status"] == "estimated" and row["best"]["forecast"]["quantity"] == 20
            quotes = row["best"]["circuit"]["evidence"]
            assert (quotes["sale_quote"]["price"] - quotes["purchase_quote"]["price"]) * 20 == 8000


def test_excluded_buying_destination_never_produces_positive_rate(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    conn.execute(
        "UPDATE systems SET controlling_power='Edmund Mahon',powerplay_state='Exploited' WHERE system_address=1"
    )
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["status"] == "unavailable" and row["rate"] is None
    assert row["coverage"]["refusals"].get("buyer_powerplay_ineligible") == 1


def test_unoccupied_destination_with_own_power_can_use_model(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    conn.execute(
        "UPDATE systems SET controlling_power=NULL,powerplay_state='Unoccupied',powers=? WHERE system_address=1",
        ('["Arissa Lavigny-Duval"]',),
    )
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["status"] == "estimated" and row["rate_source"] == "model_c" and row["rate"] > 0


def test_changed_quote_is_never_mixed_with_prior_list(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    selected = next(item for item in near.seller_offers if item.market_id == 20)
    conn.execute("UPDATE market_observations SET supply=supply-1 WHERE market_id=20")
    row = read(conn, request(near, [selected]))["rows"][0]
    assert row["status"] == "quote_changed" and row["best"] is None


@pytest.mark.parametrize("mutation", ["station", "system", "coordinates", "approach"])
def test_changed_seller_location_is_not_mixed_with_old_list(buyer_db, mutation):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    if mutation == "station":
        conn.execute("UPDATE stations SET station_name='Renamed port' WHERE market_id=20")
    elif mutation == "system":
        conn.execute("UPDATE systems SET name='Renamed system' WHERE system_address=2")
    elif mutation == "coordinates":
        conn.execute("UPDATE systems SET x=x+1 WHERE system_address=2")
    else:
        conn.execute("UPDATE stations SET dist_from_star_ls=1234 WHERE market_id=20")
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["status"] == "unavailable" and row["reason"] == "seller_location_changed"
    assert row["best"] is None and row["rate"] is None


@pytest.mark.parametrize("mutation", ["closed", "carrier"])
def test_seller_that_becomes_inaccessible_is_refused(buyer_db, mutation):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    if mutation == "closed":
        conn.execute("UPDATE stations SET status='Damaged',status_at=? WHERE market_id=20", (AT,))
    else:
        conn.execute("UPDATE stations SET is_carrier=1 WHERE market_id=20")
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["status"] == "unavailable" and row["best"] is None and row["rate"] is None


def test_lot_cap_keeps_rows_and_targeted_request_can_select_small_offer(buyer_db, monkeypatch):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    entries = tuple(replace(item, market_id=100 + i, stock=50 if i == 16 else 81) for i in range(17))
    near = replace(near, seller_offers=entries)
    monkeypatch.setattr(rare_seller_batch.rare_buyer_discovery, "_quote", lambda *args: None)
    rows = read(conn, request(near))["rows"]
    assert len(rows) == 17 and rows[-1]["status"] == "not_examined_budget"
    assert read(conn, request(near, [entries[-1]], mode="selected_row"))["rows"][0]["status"] == "quote_changed"


def test_unadmitted_or_duplicate_rows_are_rejected(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = near.seller_offers[0]
    with pytest.raises(ValueError):
        request(near, [item, item]).checked()
    with pytest.raises(ValueError):
        request(near, [replace(item, market_id=999)]).checked()


def test_one_grouped_personal_capture_is_used_for_a_compatible_sale(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    facts, selected, _ = evidence()
    selected.update(required_pad="L", capacity=456)
    facts.update(system_address=1, power=POWER, at=NOW.isoformat(), forecast_sale_scopes={})
    context = {"effect": "reinforcement", "state": "Fortified", "target_power": POWER, "player_power": POWER}
    facts["current"] = context
    facts["groups"][0].update(context=context, source_market_id=20, sale_market_id=10, observed_merits_per_ton=1000)
    captures = []

    def personal(addresses, budget):
        captures.append((addresses, budget))
        return {"facts_by_system": {1: facts}, "coverage": {"complete": True, "examined": 1}}

    result = rare_seller_batch.read(
        conn,
        request(near, [item]),
        RULES,
        now=NOW,
        power=POWER,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=personal,
    )
    assert len(captures) == 1 and captures[0][0] == (1,)
    assert result["rows"][0]["rate_source"] == "measured"
    assert result["rows"][0]["best"]["forecast"]["reference"]["merits_per_ton"] == 1000
    assert result["coverage"]["personal"]["complete"] is True


def test_fifty_tonnes_can_outrank_eighty_without_a_fixed_volume_cutoff(buyer_db):
    conn, _ = buyer_db
    conn.execute("UPDATE systems SET x=400 WHERE system_address=2")
    conn.execute("UPDATE market_observations SET supply=80 WHERE market_id=20")
    repo.upsert_system(conn, 4, "Fast seller", 40, 0, 0, AT)
    port(conn, 30, 4)
    conn.execute("UPDATE stations SET station_type='Coriolis',star_system='Fast seller' WHERE market_id=30")
    conn.execute("UPDATE markets SET system_name='Fast seller' WHERE market_id=30")
    quote(conn, 30, stock=50, ask=100, bid=0)
    repo.upsert_system(conn, 3, "Departure", 100, 0, 0, AT)
    conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id IN (10,20)")
    conn.execute(
        "UPDATE stations SET star_system=CASE market_id WHEN 10 THEN 'Destination' ELSE 'Origin' END WHERE market_id IN (10,20)"
    )
    conn.execute(
        "UPDATE markets SET system_name=CASE market_id WHEN 10 THEN 'Destination' ELSE 'Origin' END WHERE market_id IN (10,20)"
    )
    near = rare_nearby.read(conn, rare_nearby.Request("Departure", 500), now=NOW, include_catalogue=True)
    items = sorted((item for item in near.seller_offers if item.market_id in (20, 30)), key=lambda item: item.market_id)
    rows = read(conn, request(near, items))["rows"]
    assert [row["status"] for row in rows] == ["estimated", "estimated"]
    assert rows[1]["rate"] > rows[0]["rate"] and rows[1]["rank_key"] < rows[0]["rank_key"]


def engine_listing(owner):
    engine, settings, _ = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id IN (10,11)")
        repo.upsert_market(conn, 11, "Origin", "Port 11", False, NATIVE_AT, "synthetic")
        repo.record_market_observations(
            conn, 11, NATIVE_AT, None, "synthetic", [MarketItem("soontillrelics", 0, 100, 0, 80)], None
        )
        repo.record_market_observations(
            conn, 10, NATIVE_AT, None, "synthetic", [MarketItem("soontillrelics", 1000, 0, 100, 0)], None
        )
        conn.execute("COMMIT")
    finally:
        conn.close()
    near = engine.search_rare_nearby(rare_nearby.Request("Target", 300), include_catalogue=True)
    item = next(row for row in near.seller_offers if row.market_id == 11 and row.commodity == "soontillrelics")
    req = rare_seller_batch.Request(near, (item,), "panel-a", 1, 0, "selected_row", engine.rare_circuit_context_stamp)
    return engine, settings, req


def test_engine_returns_same_request_and_database_snapshot(owner):
    engine, _settings, req = engine_listing(owner)
    result = engine.estimate_rare_sellers(req)
    assert result["request"] == req and result["context_stamp"] == req.context_stamp
    assert result["database_identity"] == req.nearby.database_identity
    assert result["rows"][0]["status"] == "estimated" and result["rows"][0]["rate"] > 0
    assert result["actions_current"] is False


def test_engine_cancellation_and_changed_context_refuse_return(owner, monkeypatch):
    engine, _settings, req = engine_listing(owner)
    with pytest.raises(RareReadCancelled):
        engine.estimate_rare_sellers(req, cancelled=lambda: True)
    original = rare_seller_batch.read

    def change(*args, **kwargs):
        value = original(*args, **kwargs)
        with engine._rare_source_lock:
            engine._rare_source_revision += 1
        return value

    monkeypatch.setattr(rare_seller_batch, "read", change)
    with pytest.raises(CandidateSelectionChanged):
        engine.estimate_rare_sellers(req)


def test_engine_rejects_commit_during_snapshot(owner, monkeypatch):
    engine, settings, req = engine_listing(owner)
    original = rare_seller_batch.read

    def concurrent_commit(*args, **kwargs):
        value = original(*args, **kwargs)
        other = db.connect(settings.db_path)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("UPDATE market_observations SET supply=supply-1 WHERE market_id=11")
            other.execute("COMMIT")
        finally:
            other.close()
        return value

    monkeypatch.setattr(rare_seller_batch, "read", concurrent_commit)
    with pytest.raises(CandidateSelectionChanged):
        engine.estimate_rare_sellers(req)


@pytest.mark.parametrize("foreign", [False, True])
def test_unproven_personal_sale_never_becomes_market_quote(buyer_db, foreign):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    facts, selected, _ = evidence()
    selected.update(required_pad="L", capacity=456)
    scope = selected["selection_key"][1]
    facts.update(
        system_address=1,
        power=POWER,
        at=NOW.isoformat(),
        forecast_sale_scopes={50: "z" * 64 if foreign else scope},
        groups=[],
    )
    facts["lots"] = [
        {
            "sale_event_id": 50,
            "native_sale_quote": {"sale_event_id": 50, "price": 5000, "source": "native_personal_sale"},
        }
    ]

    def measurements(_addresses, _budget):
        return {"facts_by_system": {1: facts}, "coverage": {"complete": True, "reasons": []}}

    result = rare_seller_batch.read(
        conn,
        request(near, [item]),
        RULES,
        now=NOW,
        power=POWER,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=measurements,
    )
    forecast = result["rows"][0]["best"]["forecast"]
    assert forecast["sale_quote"]["price"] == 900
    assert forecast["sale_quote"].get("source") != "native_personal_sale"
    assert result["rows"][0]["rate_source"] == "model_c"
    if not foreign:
        assert "personal_sale_proof_missing" in result["coverage"]["personal"]["reasons"]


def test_personal_limit_coverage_is_preserved_for_grouped_buyers(buyer_db, monkeypatch):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    offers = tuple(replace(item, market_id=100 + index) for index in range(9))
    near = replace(near, seller_offers=offers)
    observations = []

    def quoted(_conn, market, symbol, _now):
        return {
            "obs_id": market,
            "buy_price": item.price,
            "supply": item.stock,
            "observed_at": item.quote_at,
            "source": item.quote_source,
            "last_confirmed_at": item.confirmed_at,
        }

    def buyers(_conn, _rules, *, purchase, **kwargs):
        number = purchase["market_id"] - 100
        observations.append((kwargs["rarity_budget"], kwargs["identifications"]))
        return {
            "offers": [{"port": {"system_address": 1 + number * 2}}, {"port": {"system_address": 2 + number * 2}}],
            "coverage": {},
            "purchase": {},
        }

    seen = []

    def personal(addresses, budget):
        seen.append((addresses, budget))
        return {
            "facts_by_system": {},
            "coverage": {"complete": False, "requested": len(addresses), "examined": 16, "reasons": ["system_limit"]},
        }

    monkeypatch.setattr(rare_seller_batch.rare_buyer_discovery, "_quote", quoted)
    monkeypatch.setattr(rare_seller_batch.rare_buyer_discovery, "read", buyers)
    monkeypatch.setattr(rare_seller_batch.rare_remote_forecast, "estimate", lambda *a, **kw: {"best": None})
    result = read(conn, request(near), facts_for_bs=personal)
    assert len(seen) == 1 and len(seen[0][0]) == 18
    parent = seen[0][1]
    assert parent.strict_probe is True
    assert len(observations) == 9 and all(budget is parent for budget, _ in observations)
    common = observations[0][1]
    assert all(identity is common for _, identity in observations)
    assert parent.anchors_used == common.usage.anchors == 9
    assert parent.payloads_used == common.usage.payloads == 0
    assert result["coverage"]["personal"]["reasons"] == ["system_limit"]


def test_future_role_never_receives_personal_facts(buyer_db, settings):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    role = role_context(conn, settings)
    assert role.status == "received"
    selected = {
        "status": "received",
        "source_kind": "role",
        "capacity": role.planning.nominal_capacity,
        "required_pad": role.planning.required_pad,
        "role_identity": role.semantic_key,
        "selection_key": None,
        "maximum_jump_range": None,
    }
    result = rare_seller_batch.read(
        conn,
        request(near, [item]),
        RULES,
        now=NOW,
        power=POWER,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        role_context=role,
    )
    assert result["coverage"]["personal"]["reasons"] == ["personal_measurements_unavailable"]
    assert result["rows"][0]["best"] is not None
    assert result["rows"][0]["rate_source"] != "measured"
    with pytest.raises(ValueError, match="cannot borrow"):
        rare_seller_batch.read(
            conn,
            request(near, [item]),
            RULES,
            now=NOW,
            power=POWER,
            selected=SHIP,
            selection=market_selection.load(conn),
            checkpoint=lambda: None,
            role_context=role,
            facts_for_bs=lambda *_: pytest.fail("unexpected personal read"),
        )


def personal_ready(monkeypatch):
    original = repo.get_meta
    monkeypatch.setattr(trials, "fingerprint", lambda *_args: "synthetic-fingerprint")
    monkeypatch.setattr(
        repo, "get_meta", lambda conn, key: "synthetic-fingerprint" if key == trials.META_KEY else original(conn, key)
    )


def test_personal_deadline_releases_snapshot_and_uses_model(owner, monkeypatch):
    engine, _settings, req = engine_listing(owner)
    personal_ready(monkeypatch)

    def delayed(conn, *_args, checkpoint, cleanup, **_kwargs):
        conn.execute("SAVEPOINT synthetic_personal")
        try:
            time.sleep(1.05)
            checkpoint()
        finally:
            cleanup(lambda: conn.execute("RELEASE synthetic_personal"))

    monkeypatch.setattr(rare_local, "load_many", delayed)
    result = engine.estimate_rare_sellers(req)
    assert result["rows"][0]["rate_source"] == "model_c"
    assert result["coverage"]["personal"]["reasons"] == ["personal_deadline"]


def test_failed_personal_cleanup_refuses_entire_batch(owner, monkeypatch):
    engine, _settings, req = engine_listing(owner)
    personal_ready(monkeypatch)

    def broken(_conn, *_args, cleanup, **_kwargs):
        def release():
            raise sqlite3.OperationalError("synthetic cleanup failure")

        cleanup(release)

    monkeypatch.setattr(rare_local, "load_many", broken)
    with pytest.raises(RuntimeError, match="cleanup failed"):
        engine.estimate_rare_sellers(req)


def test_ship_change_during_personal_capture_refuses_batch(owner, monkeypatch):
    engine, _settings, req = engine_listing(owner)
    personal_ready(monkeypatch)

    def change(_conn, *_args, **_kwargs):
        with engine._estimate_ship_lock:
            engine._estimate_ship_revision += 1
        return {"facts_by_system": {}, "coverage": {"complete": False}}

    monkeypatch.setattr(rare_local, "load_many", change)
    with pytest.raises(CandidateSelectionChanged):
        engine.estimate_rare_sellers(req)


@pytest.mark.parametrize("history_count", [0, 5000])
def test_sixteen_sellers_five_buyers_and_real_personal_reader_are_bounded(owner, history_count):
    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for index in range(20):
            address, market = 100 + index, 1000 + index
            name, station = f"Synthetic {address}", f"Synthetic Port {market}"
            repo.upsert_system(conn, address, name, 20 + 5 * index, 0, 0, NATIVE_AT)
            conn.execute(
                "UPDATE systems SET controlling_power=?,powerplay_state='Fortified' WHERE system_address=?",
                (settings.power, address),
            )
            conn.execute(
                "INSERT INTO stations(market_id,system_address,star_system,station_name,max_pad,is_carrier,"
                "station_type,first_seen_at,last_seen_at,last_source) VALUES (?,?,?,?,?,0,'Coriolis',?,?,?)",
                (market, address, name, station, "L", NATIVE_AT, NATIVE_AT, "synthetic"),
            )
            repo.upsert_market(conn, market, name, station, False, NATIVE_AT, "synthetic")
            seller = index < 16
            repo.record_market_observations(
                conn,
                market,
                NATIVE_AT,
                None,
                "synthetic",
                [
                    MarketItem(
                        "soontillrelics",
                        0 if seller else 900,
                        100 if seller else 0,
                        0 if seller else 100,
                        80 if seller else 0,
                    )
                ],
                None,
            )
        repo.record_market_observations(
            conn, 10, NATIVE_AT, None, "synthetic", [MarketItem("soontillrelics", 900, 0, 100, 0)], None
        )
        conn.execute("COMMIT")
        if history_count:
            add(
                conn,
                [("MarketSell", {"Type": "soontillrelics", "Count": 80, "SellPrice": 900})] * history_count,
                file="Journal.benchmark.synthetic.log",
                start=-6000,
            )
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, trials.META_KEY, trials.fingerprint(conn, settings, engine.rules))
        conn.execute("COMMIT")
    finally:
        conn.close()
    near = engine.search_rare_nearby(rare_nearby.Request("Target", 300), include_catalogue=True)
    offers = tuple(item for item in near.seller_offers if 1000 <= item.market_id < 1016)
    assert len(offers) == 16
    req = rare_seller_batch.Request(
        near, offers, "benchmark-panel", 1, 0, "visible_batch", engine.rare_circuit_context_stamp
    )
    start = time.perf_counter()
    result = engine.estimate_rare_sellers(req)
    elapsed = time.perf_counter() - start
    assert result["coverage"]["examined"] == 16
    assert result["coverage"]["personal"]["requested"] == 5
    assert result["coverage"]["personal"]["reasons"] != ["personal_derivation_pending"]
    assert all(row["status"] == "estimated" for row in result["rows"])
    print(f"16 sellers / 5 buyers / {history_count} synthetic events / personal reader: {elapsed:.3f} s")
