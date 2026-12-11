# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Time dependencies of an incrementally refreshed destination."""

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from emerit import candidates, i18n, loops, rank_prose, ranking_refresh
from emerit.powerplay import cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.records import MarketItem
from emerit.rules import load_rules
from emerit.storage import db, faction_states, repo

NOW = datetime(2026, 3, 5, 12, tzinfo=UTC)
pytest_plugins = ("tests.test_ship_roles_engine",)


@pytest.mark.parametrize("reader", ["quotes", "supplies", "excluded_supplies"])
def test_cached_loop_offer_keeps_its_expiration_for_each_destination(reader):
    remaining = timedelta(hours=2)
    window = timedelta(hours=24)
    observed = iso_utc(NOW - window + remaining)

    def context(moment):
        ctx = loops.LoopContext(
            None,
            power="Test power",
            own=[],
            capacity=30,
            required_pad="M",
            max_age_hours=24,
            now=moment,
            selection=loops.market_selection.Snapshot({42: {7}} if reader == "excluded_supplies" else {}),
        )
        ctx._station_rows = lambda address: [
            {
                "market_id": 7,
                "station_name": "Test station",
                "is_carrier": False,
                "is_stronghold_carrier": False,
                "status": None,
                "max_pad": "M",
                "commodity": "water",
                "supply": 10,
                "buy_price": 5,
                "sell_price": 7,
                "observed_at": observed,
                "last_confirmed_at": None,
            }
        ]
        return ctx

    def offers(ctx):
        return ctx.quotes(42, 100) if reader == "quotes" else getattr(ctx, reader)(42)

    cached = context(NOW)
    assert offers(cached)
    for _ in range(2):
        validity = ranking_refresh.Validity(NOW, ())
        mark = ranking_refresh.observing.set(validity)
        try:
            assert offers(cached)
        finally:
            ranking_refresh.observing.reset(mark)
        assert validity.until == (NOW + remaining).timestamp()
    assert offers(context(NOW + remaining))
    assert not offers(context(NOW + remaining + timedelta(seconds=1)))


def test_projected_ages_use_each_observations_timestamp():
    quote_at = iso_utc(NOW - timedelta(hours=24))
    older = iso_utc(NOW - timedelta(days=4))
    quote = {"age_hours": 24.0, "observed_at": older, "confirmed_at": quote_at}
    undated = {"age_hours": None, "observed_at": None}
    drop = {"age_days": 4.0, "at": older, "valid": True}
    evidence = {"alternatives": [quote, undated], "verification": {"res_drop": drop}}
    later = NOW + timedelta(hours=5)
    assert ranking_refresh._redate(evidence, later)
    assert quote == {"age_hours": 29.0, "observed_at": older, "confirmed_at": quote_at}
    assert drop == {"age_days": 4.2, "at": older, "valid": True}
    assert undated["age_hours"] is None
    assert not ranking_refresh._redate(evidence, later)


def test_recorded_res_visit_matches_a_full_evaluation_as_the_proof_ages(settings):
    from tests.test_trials import NOW as journey_end
    from tests.test_trials import _prepare

    projection = rank_prose.RankProseContext(i18n.lang("fr"), "fr")
    rules = load_rules()
    with closing(_prepare(settings)) as conn:

        def evaluate(moment):
            candidate = candidates.evaluate_system(conn, 1002, "Target", settings, rules, moment, None)
            return candidates.ranking_candidate_row(candidate, projection)

        initial = evaluate(journey_end)
        drop = initial["evidence"]["verification"]["res_drop"]
        expiry = parse_timestamp(drop["at"]) + timedelta(days=rules.verification.res_drop_valid_days)
        start = expiry - timedelta(hours=5)
        validity = ranking_refresh.Validity(start, ())
        mark = ranking_refresh.observing.set(validity)
        try:
            retained = evaluate(start)
        finally:
            ranking_refresh.observing.reset(mark)
        assert validity.until == expiry.timestamp()
        later = expiry - timedelta(hours=1)
        assert ranking_refresh._redate(retained["evidence"], later)
        assert repo.encode_candidate_frame(1, retained) == repo.encode_candidate_frame(1, evaluate(later))
        assert evaluate(expiry)["evidence"]["verification"]["res_drop"]["valid"] is True
        assert evaluate(expiry + timedelta(seconds=1))["evidence"]["verification"]["res_drop"]["valid"] is False


def test_future_state_is_revisited_at_its_observation():
    later = NOW + timedelta(minutes=3)
    state = {"states": ["InfrastructureFailure"], "complete": True, "at": iso_utc(later)}
    row = {"commodity": "platinum", "sell_price": 400000, "observed_at": iso_utc(NOW - timedelta(days=8))}
    rules = load_rules()
    validity = ranking_refresh.Validity(NOW, ())
    mark = ranking_refresh.observing.set(validity)
    try:
        assert candidates.state_price(row, state, rules, {"platinum": 55000}, NOW) is None
    finally:
        ranking_refresh.observing.reset(mark)
    assert validity.until == later.timestamp()
    assert candidates.state_price(row, state, rules, {"platinum": 55000}, later)["price"] < row["sell_price"]


@pytest.mark.parametrize(
    "age,remaining",
    [(5.25, 0.25), (47.75, 0.25), (49, 11), (60, 0), (61, 23)],
)
def test_sibling_quote_label_is_valid_until_its_hour_day_or_rounding_boundary(age, remaining):
    seen = iso_utc(NOW - timedelta(hours=age))
    sibling = {"station": "Synthetic", "seen_at": seen, "seen_price": 100, "price": 90}
    validity = ranking_refresh.Validity(NOW, ())
    mark = ranking_refresh.observing.set(validity)
    try:
        original = candidates.sibling_price_text(sibling, NOW)
    finally:
        ranking_refresh.observing.reset(mark)
    boundary = NOW + timedelta(hours=remaining)
    assert validity.until == boundary.timestamp()
    if remaining:
        assert candidates.sibling_price_text(sibling, boundary - timedelta(seconds=1)) == original
    assert candidates.sibling_price_text(sibling, boundary + timedelta(seconds=1)) != original


def test_sale_demand_starts_and_expires_at_its_own_dates():
    sale = NOW + timedelta(minutes=5)
    for now, tons, boundary in (
        (NOW, 0, sale),
        (sale, 12, sale + timedelta(hours=candidates.OWN_SALES_HOURS)),
    ):
        validity = ranking_refresh.Validity(now, ())
        mark = ranking_refresh.observing.set(validity)
        try:
            assert candidates._consumed_demand(None, [(iso_utc(sale), 12)], now, refill_minutes=0) == tons
        finally:
            ranking_refresh.observing.reset(mark)
        assert validity.until == boundary.timestamp()


@pytest.mark.parametrize("event", ["transfer", "roster", "owner", "unrelated"])
def test_recorded_bgs_witness_expires_only_at_a_disqualifying_observation(conn, event):
    observed = iso_utc(NOW - timedelta(days=4))
    expiry = NOW + timedelta(hours=5)
    owner = "Synthetic owner"
    market, address = 310, 410
    member = {"name": owner, "state": "Boom", "active": ["Boom"], "active_observed": True}
    for hours in (100, 92):
        repo.record_faction_history(
            conn, address, [member], None, [], iso_utc(NOW - timedelta(hours=hours)), "archive", True
        )
    if event == "transfer":
        conn.execute("INSERT INTO station_owner_changes VALUES (?,?)", (market, iso_utc(expiry)))
    else:
        if event == "owner":
            kind, payload = "Docked", {"MarketID": market, "StationFaction": {"Name": "Another owner"}}
        else:
            kind, payload = "FSDJump", {"Factions": [{"Name": owner if event == "unrelated" else "Another faction"}]}
        file_id = repo.ensure_journal_file(conn, "Synthetic witness")
        conn.execute(
            "INSERT INTO journal_events(file_id,line_no,byte_offset,timestamp,event,system_address,market_id,payload,"
            " ingested_at) VALUES (?,1,0,?,?,?,?,?,?)",
            (file_id, iso_utc(expiry), kind, address, market, json.dumps(payload), iso_utc(expiry)),
        )
    readings = faction_states.SystemReadings(conn, address, repo.local_faction_state_witness(conn, address), {})
    witness = (market, owner, frozenset({"Boom"}), observed, iso_utc(NOW - timedelta(days=1)))
    for moment in (NOW, expiry - timedelta(seconds=1), expiry, expiry + timedelta(seconds=1)):
        deadlines = []
        present = event == "unrelated" or moment < expiry
        assert readings.quoted_under(*witness, iso_utc(moment)) is present
        assert readings.quoted_under(*witness, iso_utc(moment), on_expiry=deadlines.append) is present
        assert deadlines == ([iso_utc(expiry)] if present and event != "unrelated" else [])


def test_price_estimate_changes_at_a_future_handover_and_matches_full_projection(conn, settings):
    from tests.test_state_prices import MEAN, RULES, _ago, _antlia, _owned_station
    from tests.test_state_prices import NOW as start

    _antlia(conn)
    market, address = 48002, 4800
    _owned_station(conn, market, address, "Synthetic port", "Owner")
    ratios = RULES.state_prices.ratios["platinum"]
    direct = round(MEAN * ratios["Boom"])
    repo.record_market_observations(
        conn, market, _ago(14), None, "eddn", [MarketItem("platinum", direct, 0, 300, 0, demand_bracket=3)], None
    )
    for hours, states in ((21, ["Boom"]), (11, ["Boom"]), (4, [])):
        member = {"name": "Owner", "state": states[0] if states else "None", "active": states, "active_observed": True}
        repo.record_faction_history(conn, address, [member], "Owner", [], _ago(hours), "eddn", True)
    repo.set_system_factions(conn, address, [member], _ago(4), "eddn")
    expiry = start + timedelta(minutes=5)
    projection = rank_prose.RankProseContext(i18n.lang("fr"), "fr")

    def evaluate(moment):
        candidate = candidates.evaluate_one(
            conn, address, "Antlia", settings, RULES, now=moment, methods=frozenset({"laser"})
        )
        return candidates.ranking_candidate_row(candidate, projection)

    for has_transfer in (False, True):
        if has_transfer:
            conn.execute("INSERT INTO station_owner_changes VALUES (?,?)", (market, iso_utc(expiry)))
        validity = ranking_refresh.Validity(start, ())
        mark = ranking_refresh.observing.set(validity)
        try:
            retained = evaluate(start)
        finally:
            ranking_refresh.observing.reset(mark)
        if has_transfer:
            assert validity.until == expiry.timestamp()
        else:
            assert validity.until > expiry.timestamp()
        assert retained["best_sell_price"] == round(MEAN * ratios["None"])
        later = expiry - timedelta(seconds=1)
        ranking_refresh._redate(retained["evidence"], later)
        assert repo.encode_candidate_frame(1, retained) == repo.encode_candidate_frame(1, evaluate(later))
        assert evaluate(expiry)["best_sell_price"] == (direct if has_transfer else retained["best_sell_price"])


def test_only_systems_changing_daily_focus_recalculate_at_the_game_day_boundary(owner, monkeypatch):
    from tests.test_ranking_refresh import _count, _rows, _seed

    engine, _, _ = owner
    change = engine.rules.focus.day_start("2026-09-15")
    moment = change - timedelta(seconds=1)
    monkeypatch.setattr(engine, "clock", lambda: moment)
    conn = _seed(engine)
    with db.write_transaction(conn):
        for addr, day in ((901, "2026-09-14"), (902, "2026-09-15"), (903, "2026-09-14"), (903, "2026-09-15")):
            repo.set_system_focus(conn, addr, f"Test {addr}", day, True, iso_utc(moment), power=engine.power)
    engine._job_candidates()
    before = _rows(conn)
    seen = _count(monkeypatch)
    moment = change
    engine._job_candidates()
    assert set(seen) == {901, 902}
    incremental = _rows(conn)
    assert incremental != before
    seen.clear()
    engine._ranking_baseline = None
    engine._job_candidates()
    assert set(seen) == {901, 902, 903}
    assert _rows(conn) == incremental


def test_carrier_absence_expires_at_its_own_cycle_not_the_next_day(settings):
    from tests.test_candidates import _system
    from tests.test_trials import NOW as journey_end
    from tests.test_trials import _prepare

    rules = load_rules()
    expiry = cycle_start(cycle_id(journey_end) + rules.verification.carrier_absence_valid_cycles)
    with closing(_prepare(settings)) as conn:
        _system(conn, 1002, "Target", "Li Yong-Rui", "Stronghold")

        def proof(moment):
            candidate = candidates.evaluate_system(conn, 1002, "Target", settings, rules, moment, None)
            return candidate.verification["carrier"]

        validity = ranking_refresh.Validity(journey_end, ())
        mark = ranking_refresh.observing.set(validity)
        try:
            acquired = proof(journey_end)
        finally:
            ranking_refresh.observing.reset(mark)
        assert acquired["valid"] and validity.until == expiry.timestamp()
        assert proof(expiry - timedelta(seconds=1)) == acquired
        assert proof(expiry) == {**acquired, "valid": False}
