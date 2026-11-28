"""Method-specific core guards reach support selection and alternative scores."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

from emerit import candidates, i18n, loops, score, sheet, ship_roles, trials
from emerit.app import present, views
from emerit.rules import load_rules
from emerit.storage import repo
from tests.test_candidates import NOW, _ago, _market, _ring, _station, _system
from tests.test_ship_role_candidates import custom, stored

RULES = load_rules()


def misleading_local_summary():
    return trials.TrialSummary(
        sessions=2,
        tons=800,
        mining_seconds=3600,
        refined={"painite": 800},
        recent_refined={"painite": 800},
        recent_sessions=2,
    )


def core_calibration():
    return score.Calibration(
        tons_per_hour={"asteroid": 500, "core": 42},
        session_samples={"asteroid": RULES.score.min_samples, "core": RULES.score.min_samples},
        loop_share=0.2,
        loop_samples=2,
        basket_ratio=0.1,
        basket_samples=RULES.score.min_samples,
    )


def spy_scores(monkeypatch):
    calls = []
    original = score.score_candidate

    def observe(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append((args[1], args[2], kwargs.copy(), result))
        return result

    monkeypatch.setattr(score, "score_candidate", observe)
    return calls


def assert_core_guarded(calls, local):
    core = [(summary, kw, result) for method, summary, kw, result in calls if method == "core"]
    assert core
    assert any(summary is local for summary, _, _ in core)
    for _summary, kw, result in core:
        assert kw.get("method_established", True) is True
        assert kw["local_rate_established"] is False
        assert kw["loop_established"] is False
        assert kw["basket_established"] is False
        assert kw.get("basket") is None
        assert result.tons_per_hour.value == 42
        assert result.tons_per_hour.source != "site"
        assert result.merits_per_hour is None
        assert result.loop_share is None


def test_support_core_does_not_borrow_surface_summary_or_rearm_plan(conn, monkeypatch):
    source_place = loops.Place(71001, "Synthetic support", (0, 0, 0), "Fortified")
    target = loops.Place(71002, "Synthetic target", (10, 0, 0), "Unoccupied")
    local = misleading_local_summary()
    source = candidates.AcquisitionSource(
        source_place, 10.0, None, [], ["metal_rich"], [], {}, {}, {}, [], local, frozenset(), 0.0
    )
    selected = {
        "commodity": "painite",
        "method": "core",
        "site": "Synthetic A Ring",
        "site_class": "metal_rich",
        "station": "Best price",
        "sell_price": 200000,
        "merits_per_ton": 50,
        "rearm": False,
        "usable": True,
    }
    rearm = {**selected, "station": "Rearm", "sell_price": 190000, "merits_per_ton": 48, "rearm": True}
    role = ship_roles.resolve_role(
        custom("laser_mining", 128, "M", methods=("core",), loaded=20, empty=30, reference=128)
    )
    role_context = ship_roles.RoleEvaluationContext(role, "ring_mining", "synthetic")
    assert not role_context.role.legacy
    context = loops.LoopContext(
        conn,
        power="Arissa Lavigny-Duval",
        own=[source_place],
        capacity=128,
        required_pad="M",
        max_age_hours=720,
        now=NOW,
    )
    monkeypatch.setattr(candidates, "_focused_summary", lambda *args, **kwargs: local)
    calls = spy_scores(monkeypatch)
    found, entry, rank = candidates._score_support(
        conn,
        candidates.Candidate(target.address, target.name),
        source,
        selected,
        [selected, rearm],
        [selected, rearm],
        target,
        128,
        core_calibration(),
        RULES,
        None,
        context,
        None,
        SimpleNamespace(merits=0, merit_label="", fragments=0, label=""),
        10.0,
        0.25,
        role_context=role_context,
    )
    assert_core_guarded(calls, local)
    assert found.summary is local
    assert found.sale is None and found.restock is None
    assert found.describe()["restock_station"] is None
    assert entry["station"] == "Best price" and entry["rate_source"] != "site"
    assert entry["merits_per_hour"] is None and entry["confidence"] is None
    assert rank[0] is False
    serialized = json.loads(json.dumps(entry))
    assert serialized["merits_per_hour"] is None and serialized["station"] == "Best price"


def test_core_alternative_does_not_inherit_selected_laser_loop_or_basket(conn, settings, monkeypatch):
    address = 71003
    _system(conn, address, "Synthetic mixed", "Li Yong-Rui", "Fortified")
    _ring(
        conn, address, "Synthetic mixed", 1, "Synthetic mixed 1", [("Synthetic mixed 1 A Ring", "eRingClass_MetalRich")]
    )
    _ring(conn, address, "Synthetic mixed", 2, "Synthetic mixed 2", [("Synthetic mixed 2 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(
        conn, address, "Synthetic mixed", 1, "Synthetic mixed 1 A Ring", {"painite": 1}, _ago(1), "synthetic"
    )
    _station(conn, 710031, address, "Synthetic port", "M")
    _market(conn, 710031, "painite", 100000, 3000, 1)
    _market(conn, 710031, "bromellite", 1000000, 3000, 1)
    local = misleading_local_summary()
    monkeypatch.setattr(candidates.scoring, "calibrate", lambda *args, **kwargs: core_calibration())
    monkeypatch.setattr(candidates, "_focused_summary", lambda *args, **kwargs: local)
    monkeypatch.setattr(candidates.trials, "summarize", lambda *args, **kwargs: local)
    calls = spy_scores(monkeypatch)
    result = candidates.evaluate_one(
        conn, address, "Synthetic mixed", settings, RULES, now=NOW, methods=frozenset({"laser", "core"})
    )
    assert result.best_method == "laser"
    assert result.merit_score["loop_share"] == 0.2
    alternative = next(item for item in result.alternatives if item["commodity"] == "painite")
    assert alternative["method"] == "core" and alternative["merits_per_hour"] is None
    assert_core_guarded(calls, local)
    serialized = result.as_row()
    evidence = serialized["evidence"]
    if isinstance(evidence, str):
        evidence = json.loads(evidence)
    assert next(item for item in evidence["alternatives"] if item["commodity"] == "painite")["merits_per_hour"] is None
    run = repo.insert_candidate_run(
        conn,
        generated_at=NOW.isoformat(),
        power=settings.power,
        mode="acquisition",
        reference_system="Synthetic mixed",
        parameters={},
        candidate_count=1,
    )
    repo.insert_candidate(conn, run, 1, serialized)
    stored_row = conn.execute("SELECT * FROM candidates WHERE run_id = ?", (run,)).fetchone()
    candidate = views._decode_candidate(stored_row)
    for language in ("fr", "en"):
        targets = present._synthesis_targets_section(
            candidate, candidate["evidence"], RULES, None, None, lang=i18n.lang(language), terms_code=language
        )
        table_index = next(index for index, (kind, _) in enumerate(targets.blocks) if kind == "table")
        notes = " ".join(str(value) for kind, value in targets.blocks[:table_index] if kind == "note")
        assert ("évaluées séparément" if language == "fr" else "evaluated separately") in notes
        table = targets.blocks[table_index][1]
        painite = [row for row in table.rows if sheet.plain(row[0]) == "Painite"]
        assert painite and all(row[4] == "-" for row in painite)


def test_core_alternative_in_acquisition_keeps_nonlegacy_role_loop_unknown(settings, monkeypatch):
    from tests.test_acquisition_mining_source import NOW as LOOP_NOW
    from tests.test_acquisition_mining_source import setup_world
    from tests.test_mining_loops import LINDEN, SUPPORT, TARGET

    conn = setup_world(settings)
    try:
        _ring(conn, SUPPORT, "Appui", 4, "Appui 4", [("Appui 4 A Ring", "eRingClass_MetalRich")])
        repo.upsert_ring_signals(conn, SUPPORT, "Appui", 4, "Appui 4 A Ring", {"painite": 1}, _ago(1), "synthetic")
        _market(conn, LINDEN, "painite", 60000, 3000, 1)
        stored(
            conn,
            laser_mining=custom(
                "laser_mining", 128, "M", methods=("laser", "core"), loaded=20, empty=30, reference=128
            ),
        )
        local = misleading_local_summary()
        monkeypatch.setattr(candidates.scoring, "calibrate", lambda *args, **kwargs: core_calibration())
        monkeypatch.setattr(candidates, "_focused_summary", lambda *args, **kwargs: local)
        calls = spy_scores(monkeypatch)
        actual_loop = candidates.acquisition_loop
        loop_calls = []

        def observe_loop(*args, **kwargs):
            result = actual_loop(*args, **kwargs)
            loop_calls.append(
                (sys._getframe(1).f_code.co_name, kwargs.get("method"), kwargs.get("role_context"), result)
            )
            return result

        monkeypatch.setattr(candidates, "acquisition_loop", observe_loop)
        result = candidates.evaluate_one(
            conn, TARGET, "Cible", settings, RULES, now=LOOP_NOW, methods=frozenset({"laser", "core"})
        )
        assert result.pp_activity == "acquisition"
        assert result.evidence["acquisition_source"]["address"] == SUPPORT
        assert result.best_method == "laser"
        alternative = next(item for item in result.alternatives if item["commodity"] == "painite")
        assert alternative["method"] == "core" and alternative["merits_per_hour"] is None
        assert alternative["role_context"]["legacy"] is False
        assert result.evidence["mining_basket_receipt"]["state"] == "complete"
        assert result.merits_per_hour_est is None  # The selected nonlegacy role has no established round trip.
        assert all(scored.merits_per_hour is None for method, _summary, _kwargs, scored in calls if method == "core")
        evidence = result.as_row()["evidence"]
        if isinstance(evidence, str):
            evidence = json.loads(evidence)
        assert (
            next(item for item in evidence["alternatives"] if item["commodity"] == "painite")["merits_per_hour"] is None
        )
    finally:
        conn.close()
