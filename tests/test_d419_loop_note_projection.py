"""Owner-indexed loop notes are qualified without reading their prose."""

import copy
import json

import pytest

from emerit import candidates, cli, i18n, score, sheet, trials
from emerit.app import present
from emerit.rules import load_rules
from emerit.trials import TrialSummary
from tests.test_d419_cli_ranking import _populate_owned, command  # noqa: F401


def _candidate(notes, marker):
    evidence = {
        "mining_basket_receipt": {
            "version": 1,
            "loop_note": marker,
            "notes_guard": {"sale_claim_absent": True, "count": len(notes)},
        }
    }
    merit = {"merits_per_hour": 10.0, "merits_per_ton": {"value": 2.0, "detail": "synthetic"}, "notes": notes}
    evidence["merit_score"] = copy.deepcopy(merit)
    return {"merit_score": merit, "evidence": evidence}


@pytest.mark.parametrize("index", [0, 1, 2])
def test_owner_index_hides_only_the_corresponding_note_without_changing_input(index):
    notes = ["Synthetic note A", "Synthetic note B", "Synthetic note C"]
    candidate = _candidate(notes, {"index": index, "count": 3})
    before = copy.deepcopy(candidate)
    selected, hidden = score.project_mining_notes(candidate["merit_score"], candidate["evidence"])
    assert selected == notes[:index] + notes[index + 1 :] and hidden
    assert candidate == before


@pytest.mark.parametrize(
    "marker",
    [
        None,
        {},
        {"index": True, "count": 3},
        {"index": False, "count": 3},
        {"index": -1, "count": 3},
        {"index": 3, "count": 3},
        {"index": 0, "count": True},
        {"index": 0, "count": 2},
    ],
)
def test_missing_or_incoherent_index_never_guesses_which_note_to_show(marker):
    candidate = _candidate(["One", "Two", "Three"], marker)
    assert score.project_mining_notes(candidate["merit_score"], candidate["evidence"]) == ([], True)


def test_explicit_absence_of_a_loop_note_keeps_the_other_owner_notes():
    candidate = _candidate(["One", "Two"], {"index": None, "count": 2})
    assert score.project_mining_notes(candidate["merit_score"], candidate["evidence"]) == (["One", "Two"], False)


@pytest.mark.parametrize(
    "guard",
    [
        None,
        {},
        {"sale_claim_absent": 1, "count": 2},
        {"sale_claim_absent": True, "count": True},
        {"sale_claim_absent": True, "count": 1},
    ],
)
@pytest.mark.parametrize("stored_share", [None, 0.4, 1.0])
def test_old_or_unbound_notes_are_hidden_even_if_stored_share_rounds_to_one(guard, stored_share):
    candidate = _candidate(["Independent note", "Synthetic historical sale claim"], {"index": None, "count": 2})
    candidate["merit_score"]["demand_share"] = stored_share
    candidate["evidence"]["mining_basket_receipt"]["notes_guard"] = guard
    assert score.project_mining_notes(candidate["merit_score"], candidate["evidence"]) == ([], True)


@pytest.mark.parametrize("language", [None, "fr", "en"])
@pytest.mark.parametrize("notes", [[], ["Unproven synthetic note"]])
def test_public_direct_description_never_treats_unbound_notes_as_admitted(language, notes):
    data = {"merits_per_hour": 10.0, "notes": notes}
    before = copy.deepcopy(data)
    result = score.describe(data, lang=i18n.lang(language) if language else None)
    assert "Unproven synthetic note" not in result
    marker = (
        "Some calculation details are unavailable."
        if language == "en"
        else ("Certains détails du calcul sont indisponibles.")
    )
    assert (marker in result) is bool(notes)
    assert data == before


@pytest.mark.parametrize("language", ["fr", "en"])
def test_actual_activity_ranking_extends_proof_after_its_blocking_note(language):
    merit = score.MeritScore(
        merits_per_hour=2000.0,
        merits_per_hour_mining=3000.0,
        confidence="B",
        tons_per_hour=score.Factor(100.0, "toi", "Observed synthetic rate"),
        merits_per_ton=score.Factor(45.5, "toi", "Synthetic value"),
        notes=("Before owner loop", "Owner loop detail", "After owner loop"),
    )
    option = {"market_id": 1, "commodity": "platinum", "station": "Synthetic", "usable": True, "merits_per_ton": 45.5}
    receipt = {
        "version": 1,
        "branch": "single_price",
        "state": "not_historical",
        "source_address": 1,
        "summary_scope": "commodity",
        "selected": option,
        "score_merits_per_ton": 45.5,
        "score_merits_per_hour": 2000.0,
        "loop_note": {"index": 1, "count": 3},
        "notes_guard": {"sale_claim_absent": True, "count": 3},
    }
    candidate = candidates.Candidate(
        991001,
        "Synthetic",
        status="recommandable",
        pp_activity="acquisition",
        powerplay_state="Unoccupied",
        population=10000,
        merit_score=merit.as_dict(),
        merits_per_hour_est=2000.0,
        evidence={"acquisition_block": "Synthetic block", "mining_basket_receipt": receipt},
    )
    candidates._rank_activities(
        candidate,
        load_rules(),
        score.Calibration(),
        address=candidate.system_address,
        activities=frozenset({"sell_mined_resources", "power_kills"}),
        mining=merit,
    )
    proof = candidate.evidence["mining_basket_receipt"]["loop_note"]
    assert proof == {"index": 1, "count": 4}
    assert candidate.evidence["mining_basket_receipt"]["notes_guard"] == {
        "sale_claim_absent": True,
        "count": 4,
    }
    row = candidate.as_row()
    lang = i18n.lang(language, strict=True)
    section = sheet._score_section(
        row["merit_score"], activities=row["activity_scores"], candidate=row, lang=lang, terms_code=language
    )
    text = sheet.plain(sheet.render_text(sheet.Document("Synthetic", "", [], [section])))
    tooltip = present.destination_score_help(row, lang=lang, terms_code=language)
    for rendered in (text, tooltip):
        assert "Before owner loop" in rendered and "After owner loop" in rendered
        assert "Owner loop detail" not in rendered and "Synthetic block" in rendered
        marker = (
            "Some calculation details are unavailable."
            if language == "en"
            else "Certains détails du calcul sont indisponibles."
        )
        assert rendered.count(marker) == 1


def test_blocking_note_at_receipt_size_limit_drops_only_note_proof():
    merit = score.MeritScore(
        merits_per_hour=2000.0,
        merits_per_hour_mining=3000.0,
        confidence="B",
        tons_per_hour=score.Factor(100.0),
        merits_per_ton=score.Factor(45.5),
        notes=tuple(f"Synthetic {index}" for index in range(9)),
    )
    option = {"market_id": 1, "commodity": "platinum", "station": "Synthetic", "usable": True, "merits_per_ton": 45.5}
    receipt = {
        "version": 1,
        "branch": "single_price",
        "state": "not_historical",
        "source_address": 1,
        "summary_scope": "commodity",
        "selected": option,
        "score_merits_per_ton": 45.5,
        "score_merits_per_hour": 2000.0,
        "loop_note": {"index": 1, "count": 9},
        "notes_guard": {"sale_claim_absent": True, "count": 9},
        "padding": "",
    }
    original_size = len(json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    receipt["padding"] = "x" * (candidates._BASKET_RECEIPT_MAX_BYTES - original_size)
    assert candidates._bounded_basket_receipt(receipt) == receipt
    candidate = candidates.Candidate(
        991001,
        "Synthetic",
        status="recommandable",
        pp_activity="acquisition",
        powerplay_state="Unoccupied",
        population=10000,
        merit_score=merit.as_dict(),
        merits_per_hour_est=2000.0,
        evidence={"acquisition_block": "Synthetic block", "mining_basket_receipt": receipt},
    )
    candidates._rank_activities(
        candidate,
        load_rules(),
        score.Calibration(),
        address=candidate.system_address,
        activities=frozenset({"sell_mined_resources", "power_kills"}),
        mining=merit,
    )
    updated = candidate.evidence["mining_basket_receipt"]
    assert "loop_note" not in updated and updated["state"] == "not_historical" and updated["selected"] == option
    assert candidates._bounded_basket_receipt(updated) == updated
    assert score.project_mining_notes(candidate.merit_score, candidate.evidence) == ([], True)


@pytest.mark.parametrize("loop_value", [None, 0.0, 0.5])
def test_score_owner_captures_the_real_loop_note_only_when_it_was_appended(loop_value):
    summary = TrialSummary(sessions=2, tons=100, mining_seconds=3600, paired_sales=3, merits=600, merits_tons=100)
    calibration = score.Calibration(merits_coefficient=0.375219, merits_samples=5, lot_tons=1.0, lot_samples=5)
    context = score.Context(activity="undermining", system_ratio=1.0, system_samples=3)
    index = []
    result = score.score_candidate(
        250_000,
        "laser",
        summary,
        calibration,
        load_rules(),
        context,
        loop=score.Factor(loop_value, "synthetic", "Unique synthetic loop note"),
        loop_note_receipt=index,
    )
    assert len(index) == 1
    if loop_value is not None:
        assert type(index[0]) is int and result.notes[index[0]] == "Unique synthetic loop note"
        assert result.loop_share == loop_value
        if loop_value == 0:
            assert result.merits_per_hour == 0
    else:
        assert index == [None]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("rate", [None, 0.0])
def test_sheet_and_tooltip_preserve_other_notes_and_qualify_the_hidden_loop(language, rate):
    candidate = _candidate(["Before marker", "Loop private synthetic", "After marker"], {"index": 1, "count": 3})
    candidate["merit_score"]["merits_per_hour"] = rate
    lang = i18n.lang(language, strict=True)
    section = sheet._score_section(candidate["merit_score"], candidate=candidate, lang=lang, terms_code=language)
    text = sheet.plain(sheet.render_text(sheet.Document("Synthetic", "", [], [section])))
    tooltip = present.destination_score_help(candidate, lang=lang, terms_code=language)
    for rendered in (text, tooltip):
        assert "Before marker" in rendered and "After marker" in rendered
        assert "Loop private synthetic" not in rendered
        marker = (
            "Some calculation details are unavailable."
            if language == "en"
            else "Certains détails du calcul sont indisponibles."
        )
        assert rendered.count(marker) == 1
        assert "⟦" not in rendered


def test_json_projection_qualifies_both_score_locations_and_preserves_source():
    candidate = _candidate(["Before", "Loop private synthetic", "After"], {"index": 1, "count": 3})
    before = copy.deepcopy(candidate)
    projected = score.project_candidate_mining_details(candidate)
    for value in (projected["merit_score"], projected["evidence"]["merit_score"]):
        assert value["notes"] == ["Before", "After"] and value["loop_note_unavailable"] is True
    assert candidate == before


def test_legacy_json_hides_unidentified_notes_and_marks_the_old_factor_detail():
    candidate = {
        "evidence": {},
        "merit_score": {
            "notes": ["Unknown synthetic provenance"],
            "merits_per_ton": {"value": 1, "detail": "Unproven synthetic"},
        },
    }
    before = copy.deepcopy(candidate)
    projected = score.project_candidate_mining_details(candidate)
    assert projected["merit_score"]["notes"] == [] and projected["merit_score"]["loop_note_unavailable"] is True
    assert projected["merit_score"]["merits_per_ton"]["detail_unavailable"] is True
    assert projected["merit_score"]["merits_per_ton"]["value"] == 1 and candidate == before


def test_cli_sheet_json_returns_the_qualified_projection_without_mutating_its_model(settings, monkeypatch, capsys):
    candidate = _candidate(["Before", "Loop private synthetic", "After"], {"index": 1, "count": 3})
    before = copy.deepcopy(candidate)
    connection = type("SyntheticConnection", (), {"close": lambda self: None})()
    monkeypatch.setattr(cli, "_open_database", lambda _settings: connection)
    monkeypatch.setattr(cli, "_rules", lambda _settings: None)
    monkeypatch.setattr(cli, "_resolve_address", lambda *_args: 1)
    monkeypatch.setattr(cli, "_methods", lambda *_args: frozenset())
    monkeypatch.setattr(trials, "ensure_derived", lambda *_args: None)
    monkeypatch.setattr(candidates, "evaluate_one", lambda *_args, **_kwargs: object())
    monkeypatch.setattr("emerit.market_selection.load", lambda _conn: object())
    monkeypatch.setattr(sheet, "build", lambda *_args, **_kwargs: {"candidate": candidate, "other": "preserved"})
    assert cli.cmd_sheet(settings, "Synthetic", True) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["other"] == "preserved"
    assert document["candidate"]["merit_score"]["notes"] == ["Before", "After"]
    assert document["candidate"]["merit_score"]["loop_note_unavailable"] is True
    assert candidate == before


def test_cli_candidates_json_applies_the_same_projection_to_each_native_result(command, conn, monkeypatch, capsys):  # noqa: F811
    _populate_owned(conn)
    original = score.project_candidate_mining_details
    received = []

    def observe(value):
        result = original(value)
        received.append(result)
        return result

    monkeypatch.setattr(score, "project_candidate_mining_details", observe)
    assert command() == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows and len(rows) == len(received)
    assert rows == json.loads(json.dumps(received, ensure_ascii=False, allow_nan=False))
