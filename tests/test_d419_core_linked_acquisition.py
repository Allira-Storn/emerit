"""A synthetic nonlegacy laser journey cannot supply a core alternative's rate."""

import dataclasses

from emerit import candidates, score
from emerit.powerplay import parse_timestamp
from emerit.records import MarketItem, StationSighting
from emerit.storage import repo
from tests.test_candidates import _ring
from tests.test_d416_core_support_and_alternatives import (
    RULES,
    assert_core_guarded,
    misleading_local_summary,
    spy_scores,
)
from tests.test_mining_loops import AMBER, LINDEN, SUPPORT, TARGET, _afternoon
from tests.test_ship_role_candidates import custom, stored


def test_admitted_nonlegacy_laser_loop_does_not_supply_core_alternative(settings, monkeypatch):
    monkeypatch.setattr(candidates, "_basket", lambda *_args, **_kwargs: None)
    conn = _afternoon(settings)
    try:
        seen = "2026-10-03T12:38:00Z"
        _ring(conn, SUPPORT, "Appui", 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
        repo.upsert_ring_signals(
            conn, SUPPORT, "Appui", 3, "Appui 3 A Ring", {"bromellite": 2, "tritium": 1}, seen, "synthetic"
        )
        _ring(conn, SUPPORT, "Appui", 4, "Appui 4", [("Appui 4 A Ring", "eRingClass_MetalRich")])
        repo.upsert_ring_signals(conn, SUPPORT, "Appui", 4, "Appui 4 A Ring", {"painite": 1}, seen, "synthetic")
        for market, name, services in ((AMBER, "Amber", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
            repo.upsert_station(
                conn,
                StationSighting(
                    market,
                    TARGET,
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
                    "synthetic",
                    max_pad="L",
                ),
            )
        repo.record_market_observations(
            conn, LINDEN, seen, None, "synthetic", [MarketItem("painite", 60000, 0, 3000, 0)], None
        )
        stored(
            conn,
            laser_mining=custom(
                "laser_mining", 214, "M", methods=("laser", "core"), loaded=20, empty=30, reference=214
            ),
        )
        measured = score.calibrate(conn, RULES)
        # Explicit synthetic timings permit the real route producer to evaluate a declared configuration.
        timed = dataclasses.replace(measured.loops, jump_seconds=(45.0, 1), stop_seconds=(120.0, 1))
        calibration = dataclasses.replace(
            measured,
            tons_per_hour={"asteroid": 500, "core": 42},
            session_samples={"asteroid": RULES.score.min_samples, "core": RULES.score.min_samples},
            loops=timed,
        )
        local = misleading_local_summary()
        original_summary = candidates._focused_summary
        monkeypatch.setattr(candidates.scoring, "calibrate", lambda *args, **kwargs: calibration)
        monkeypatch.setattr(
            candidates,
            "_focused_summary",
            lambda *args, **kwargs: local if args[2] == "painite" else original_summary(*args, **kwargs),
        )
        calls = spy_scores(monkeypatch)
        actual_loop = candidates.acquisition_loop
        loop_calls = []

        def observe_loop(*args, **kwargs):
            result = actual_loop(*args, **kwargs)
            loop_calls.append((kwargs.get("method"), kwargs.get("commodity"), kwargs.get("role_context"), result))
            return result

        monkeypatch.setattr(candidates, "acquisition_loop", observe_loop)
        result = candidates.evaluate_one(
            conn,
            TARGET,
            "Cible",
            settings,
            RULES,
            now=parse_timestamp("2026-10-03T12:42:00Z"),
            methods=frozenset({"laser", "core"}),
        )
        assert result.pp_activity == "acquisition" and result.evidence["acquisition_source"]["address"] == SUPPORT
        assert result.best_method == "laser" and result.best_activity == "sell_mined_resources"
        assert result.evidence["mining_basket_receipt"]["state"] == "not_historical"
        alternative = next(item for item in result.alternatives if item["commodity"] == "painite")
        assert alternative["method"] == "core" and alternative["merits_per_hour"] is None
        assert_core_guarded(calls, local)
        core_calls = [(kw, outcome) for method, _summary, kw, outcome in calls if method == "core"]
        assert core_calls and all(not kw["role_context"].role.legacy for kw, _outcome in core_calls)
        assert any(outcome.merits_per_hour_mining is not None for _kw, outcome in core_calls)
        assert all(outcome.merits_per_hour is None and outcome.loop_share is None for _kw, outcome in core_calls)
        core_loops = [(commodity, role, factor) for method, commodity, role, factor in loop_calls if method == "core"]
        assert "painite" in {commodity for commodity, _role, _factor in core_loops}
        assert all(
            role is not None and not role.role.legacy and factor is None for _commodity, role, factor in core_loops
        )
    finally:
        conn.close()
