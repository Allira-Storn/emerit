"""Compare unknown-transport and real recorded synthetic acquisition loops."""

from dataclasses import replace

import pytest

from emerit import candidates, mining_loops, score, sheet
from emerit.app import views
from emerit.powerplay import parse_timestamp
from emerit.records import StationSighting
from emerit.storage import repo
from tests.test_acquisition_mining import NOW, RULES, TARGET, _acquisition_world
from tests.test_candidates import _market, _ring, _station
from tests.test_mining_loop_prose_context import loop as measured_loop
from tests.test_mining_loops import AMBER, LINDEN, SUPPORT, _afternoon
from tests.test_mining_loops import TARGET as REAL_TARGET
from tests.test_rhino import _ground_world


@pytest.mark.parametrize("capacity", [160, 1])
def test_station_selection_uses_the_whole_measured_trip_even_for_a_small_hold(conn, settings, capacity):
    _ground_world(conn)
    commodity = "lowtemperaturediamond"
    second_port = REAL_TARGET * 10 + 7
    _station(conn, second_port, REAL_TARGET, "Measured Port", "L")
    _market(conn, second_port, commodity, 150_000, 5000, 1)
    conn.execute("UPDATE stations SET services = ? WHERE market_id = ?", ('["Dock"]', REAL_TARGET * 10 + 1))
    conn.execute("UPDATE stations SET services = ? WHERE market_id = ?", ('["Restock"]', second_port))
    repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, str(capacity))
    trip = measured_loop(
        source=SUPPORT, target=REAL_TARGET, origin=REAL_TARGET, refined={commodity: 20}, stops=(), sale_stop=None
    )
    if capacity == 1:
        trip = replace(trip, phases={**trip.phases, "return": 25000, "transit": 25000})
    cal = score.calibrate(conn, RULES, power=settings.power)
    measures = replace(cal.loops, stop_seconds=(45.0, 3), mining=mining_loops.MiningLoopMeasures(loops=(trip,)))
    result = candidates.evaluate_system(
        conn,
        REAL_TARGET,
        "Cible",
        settings,
        RULES,
        NOW,
        None,
        frozenset({commodity}),
        methods=frozenset({"laser"}),
        calibration=replace(cal, loops=measures),
    )
    assert result.best_station == "Measured Port" and result.score_confidence == "B"
    quotes = {o["station"]: o["merits_per_hour"] for o in result.alternatives}
    assert quotes["Amber Quay"] > quotes["Measured Port"] == result.merit_score["merits_per_hour"]
    receipt = result.evidence["mining_basket_receipt"]
    assert receipt["state"] == "complete" and receipt["score_merits_per_hour"] == quotes["Measured Port"]
    if capacity == 1:
        assert 0 < result.merit_score["loop_share"] < 0.0005
        assert 0 < quotes["Measured Port"] < 10


def test_unknown_hold_keeps_an_estimate_without_inventing_a_round_trip(conn, settings):
    _acquisition_world(conn)
    candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    receipt = candidate.evidence["mining_basket_receipt"]
    assert candidate.pp_activity == "acquisition"
    assert candidate.evidence["acquisition_source"]["name"] == "Appui"
    assert candidate.merit_score["capacity"] is None
    assert receipt["state"] == "complete" and receipt["rearm"]["final_loop_share"] is None
    assert receipt["rearm"]["rebuy"] is None
    assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est is not None
    assert any("trajet de cet appui" in str(note) for note in candidate.merit_score["notes"])
    assert candidate.alternatives and all(option["site"].startswith("Appui") for option in candidate.alternatives)
    low_temperature = next(o for o in candidate.alternatives if o["commodity"] == "lowtemperaturediamond")
    assert low_temperature["merits_per_ton"] == 131.5
    assert candidate.merit_score["tons_per_hour"]["source"] == "appui"
    assert candidate.merit_score["tons_per_hour"]["value"] == 200.0
    plan = candidates.sale_plan(
        conn,
        TARGET,
        {"lowtemperaturediamond": 54},
        settings,
        RULES,
        candidate,
        NOW,
        mined_here={"lowtemperaturediamond": 0},
    )
    assert plan["items"][0]["best"]["merits"] == 7106
    local = candidates.sale_plan(
        conn, TARGET, {"tritium": 10}, settings, RULES, candidate, NOW, mined_here={"tritium": 10}
    )
    assert local["items"][0]["best"]["merits"] == 0


@pytest.mark.parametrize("share", [None, 0.5])
def test_unmeasured_support_uses_same_fallback_for_selection_and_score(conn, settings, monkeypatch, share):
    _acquisition_world(conn)
    calibrate = candidates.scoring.calibrate
    support = candidates._score_support
    evaluated = []

    def with_fallback(*args, **kwargs):
        return replace(calibrate(*args, **kwargs), laser_loop=(share, 3 if share else 0))

    def record_support(*args, **kwargs):
        result = support(*args, **kwargs)
        evaluated.append(result[1])
        return result

    monkeypatch.setattr(candidates.scoring, "calibrate", with_fallback)
    monkeypatch.setattr(candidates, "_score_support", record_support)
    candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    assert candidate.best_activity == "sell_mined_resources"
    assert candidate.score_confidence == "C"
    assert candidate.merits_per_hour_est == pytest.approx(
        candidate.merit_score["merits_per_hour_mining"] * (share or 1.0), abs=0.2
    )
    assert evaluated and evaluated[0]["merits_per_hour"] == pytest.approx(candidate.merits_per_hour_est, abs=0.2)
    notes = " ".join(map(str, candidate.merit_score["notes"]))
    assert "trajet de cet appui" in notes
    assert ("médiane" if share else "temps de boucle non compté") in notes


def test_support_selection_accounts_for_sale_demand(conn, settings, monkeypatch):
    _acquisition_world(conn)
    original_support = candidates._score_support
    original_rearm = candidates._rearm_sale
    calls = []

    def capture_support(*args, **kwargs):
        calls.append((args, kwargs))
        return original_support(*args, **kwargs)

    monkeypatch.setattr(candidates, "_score_support", capture_support)
    candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    args, kwargs = calls[0]

    def with_sale(demand_share, price_ratio):
        def rearm(*args, **kwargs):
            chosen, loop, _ratio, rebuy = original_rearm(*args, **kwargs)
            return {**chosen, "demand_share": demand_share}, loop, price_ratio, rebuy

        monkeypatch.setattr(candidates, "_rearm_sale", rearm)
        return original_support(*args, **kwargs)

    limited = with_sale(0.5, 1.0)
    full = with_sale(1.0, 0.8)
    assert limited[1]["merits_per_hour"] < full[1]["merits_per_hour"]
    assert limited[2] < full[2]


def test_estimated_route_lowers_support_and_final_confidence(conn, settings, monkeypatch):
    _acquisition_world(conn)
    monkeypatch.setattr(
        candidates, "acquisition_loop", lambda *args, **kwargs: candidates.scoring.Factor(0.5, "règles")
    )
    original_support = candidates._score_support
    evaluated = []

    def record_support(*args, **kwargs):
        result = original_support(*args, **kwargs)
        evaluated.append(result[1])
        return result

    monkeypatch.setattr(candidates, "_score_support", record_support)
    candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    assert candidate.best_activity == "sell_mined_resources" and candidate.score_confidence == "C"
    assert evaluated and evaluated[0]["confidence"] == "C"


def test_first_selected_sale_is_used_for_the_final_historical_basket(conn, settings, monkeypatch):
    _acquisition_world(conn)
    original_support = candidates._score_support
    original_basket = candidates._basket
    supports, selected = [], []

    def capture_support(*args, **kwargs):
        result = original_support(*args, **kwargs)
        supports.append(result[0])
        return result

    def capture_basket(*args, **kwargs):
        if kwargs.get("selected") is not None and kwargs.get("receipt") is not None:
            selected.append(kwargs["selected"])
        return original_basket(*args, **kwargs)

    monkeypatch.setattr(candidates, "_score_support", capture_support)
    monkeypatch.setattr(candidates, "_basket", capture_basket)
    candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    assert supports and any(source.sale is None for source in supports)
    assert selected and candidate.evidence["mining_basket_receipt"]["state"] == "complete"
    assert candidate.merit_score["merits_per_hour"] is not None


def test_missing_scope_preserves_the_estimate_after_storage_and_reranking(conn, settings, monkeypatch):
    _acquisition_world(conn)
    original = candidates._final_basket_receipt

    def without_scope(*args, **kwargs):
        return original(*args, **{**kwargs, "summary_scope": None})

    monkeypatch.setattr(candidates, "_final_basket_receipt", without_scope)
    candidate = candidates.evaluate_one(conn, TARGET, "Cible", settings, RULES, now=NOW)
    receipt = candidate.evidence["mining_basket_receipt"]
    assert receipt["reason"] == "details_missing" and candidate.score_confidence == "C"
    assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est > 0
    notes, hidden = score.project_mining_notes(candidate.merit_score, candidate.evidence)
    assert not hidden and any("trajet de cet appui" in str(note) for note in notes)
    run = repo.insert_candidate_run(
        conn,
        generated_at=NOW.isoformat(),
        power=settings.power,
        mode="acquisition",
        reference_system="Appui",
        parameters={},
        candidate_count=1,
    )
    repo.insert_candidate(conn, run, 1, candidate.as_row())
    assert candidates.rerank(conn, run, frozenset({"sell_mined_resources"})) == 1
    stored = views._decode_candidate(conn.execute("SELECT * FROM candidates WHERE run_id = ?", (run,)).fetchone())
    assert stored["best_activity"] == "sell_mined_resources" and stored["merits_per_hour_est"] > 0


def test_recorded_round_trip_support_produces_real_positive_score(settings, monkeypatch):
    now = parse_timestamp("2026-10-03T12:42:00Z")
    monkeypatch.setattr(repo, "now_iso", lambda: now.isoformat())
    monkeypatch.setattr(candidates, "now_iso", lambda: now.isoformat())
    monkeypatch.setattr(candidates, "_basket", lambda *_args, **_kwargs: None)
    conn = _afternoon(settings)
    try:
        _ring(conn, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
        seen = "2026-10-03T12:38:00Z"
        repo.upsert_ring_signals(
            conn, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"bromellite": 2, "tritium": 1}, seen, "journal"
        )
        for market, name, services in ((AMBER, "Amber", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
            repo.upsert_station(
                conn,
                StationSighting(
                    market,
                    REAL_TARGET,
                    "Cible",
                    name,
                    "Outpost",
                    None,
                    1600.0,
                    None,
                    services,
                    False,
                    False,
                    seen,
                    "journal",
                    max_pad="L",
                ),
            )
        candidate = candidates.evaluate_one(conn, REAL_TARGET, "Cible", settings, RULES, now=now)
        receipt = candidate.evidence["mining_basket_receipt"]
        assert candidate.pp_activity == "acquisition" and candidate.evidence["acquisition_source"]["name"] == "Appui"
        assert receipt["state"] == "not_historical" and receipt["source_address"] == SUPPORT
        assert candidate.best_activity == "sell_mined_resources" and candidate.merits_per_hour_est > 0
        assert receipt["score_merits_per_hour"] == candidate.merits_per_hour_est
        assert all(option["site"].startswith("Appui") for option in candidate.alternatives)
        data = sheet.build(conn, candidate, now, settings=settings, rules=RULES)
        assert any(
            buyer["commodity"] == candidate.best_commodity and buyer["station"] == candidate.best_station
            for buyer in data["buyers"]
        )
    finally:
        conn.close()
