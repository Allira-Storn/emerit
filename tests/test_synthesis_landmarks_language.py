# SPDX-License-Identifier: GPL-3.0-or-later
"""Complete received-language oracles for potential, landmarks and cycle facts."""

from __future__ import annotations

import html
import inspect
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import i18n, rank_prose, sheet, terms
from emerit.app import present
from tests.test_candidates import RULES
from tests.test_here_screen import _candidate


@pytest.fixture(autouse=True)
def isolated_context():
    assert Path(present.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
    previous = i18n.current(), terms.current()
    yield
    i18n.install(previous[0])
    terms.install(previous[1])


def expected_missing_potential(ui="en", reason=None):
    value = (
        "no score: " + (reason or "retained price or mining rate missing")
        if ui == "en"
        else "pas de score : " + (reason or "prix retenu ou débit manquant")
    )
    return sheet.Fact(
        "potential",
        "Potential here" if ui == "en" else "Potentiel ici",
        sheet.Gap(value, "score"),
        strong=True,
        gap_key="score",
    )


def received():
    best = {
        "session_id": 10,
        "star_system": "Opaque & <System>",
        "body_name": "Opaque & <System> 2 A Ring",
        "measured_per_hour": 24680,
        "mining_per_hour": 40000,
        "mined_share": 0.617,
        "started_at": "2026-10-16T10:11:12+02:00",
    }
    here = {**best, "session_id": 20, "measured_per_hour": 12340, "mining_per_hour": 20000}
    cycle = {
        "cycle": 101,
        "merits": 12345,
        "mined_merits": 1234,
        "sold_tons": 12,
        "rank": 0,
        "total_merits": 54321,
        "control_points": 250,
        "undermining_merits": 1150,
        "mining_seconds": 3660,
        "mining_sessions": 2,
        "loop_seconds": 7320,
        "loop_merits_per_hour": 4321,
        "play_seconds": 10800,
    }
    candidate = _candidate(merits_per_hour_est=12345, score_confidence="B", system_factor=1.5)
    top = {
        "system_address": 70,
        "system_name": "Other & <Origin>",
        "status": "recommandable",
        "merits_per_hour_est": 60000,
        "score_confidence": "A",
        "distance_ly": 0,
        "table": {
            "merits_per_hour_est": 50000,
            "score_confidence": "B",
            "status": "recommandable",
            "generated_at": "invalid",
        },
    }
    return {"candidate": candidate, "best_loops": [best], "best_loops_here": [here], "cycle": cycle}, top


def expected_potential(ui):
    return sheet.Fact(
        "potential",
        "Potential here" if ui == "en" else "Potentiel ici",
        "≈ 12,345 estimated merits/h, confidence B, multiplier ×1.50"
        if ui == "en"
        else "≈ 12\u202f345 mérites/h estimés, confiance B, multiplicateur ×1,50",
        strong=True,
    )


def expected_cycle_facts(ui, client):
    effect = sheet.marked_term("effect", "undermining", client, inline=True)
    if ui == "en":
        cycle = (
            "cycle 101: +12,345 merits since Thursday 07:00 UTC, including 1,234 from ore (12 t sold)"
            "; rank 0, ≈ 54,321 merits; 250 control points contributed through "
            + effect
            + " from 1,150 merits earned through "
            + effect
        )
        duration = (
            "mining 1 h 01 across 2 sessions, from session to sale 2 h 02 (4,321 merits/h)"
            "; game open for 3 h 00 since the start of the cycle, including breaks"
        )
    else:
        cycle = (
            "cycle 101 : +12\u202f345 mérites depuis le jeudi 07:00 UTC, dont 1\u202f234 par le minerai (12 t vendues)"
            " ; rang 0, ≈ 54\u202f321 mérites ; 250 points de contrôle apportés en "
            + effect
            + " par 1\u202f150 mérites de "
            + effect
        )
        duration = (
            "minage 1 h 01 sur 2 sessions, de la session à la vente 2 h 02 (4\u202f321 mérites/h)"
            " ; jeu ouvert 3 h 00 depuis le début du cycle, pauses comprises"
        )
    return [sheet.Fact("cycle", "Cycle", cycle), sheet.Fact("time", "Time" if ui == "en" else "Temps", duration)]


def expected_record(ui):
    return (
        "24,680 merits/h over the full loop at 2 A Ring (Opaque & <System>), 40,000 while mining alone"
        " (62% of the time), on 16 Oct 08:11; your best loop here: 12,340 over the full loop (50% of your record)"
        if ui == "en"
        else "24\u202f680 mérites/h en boucle sur 2 A Ring (Opaque & <System>), 40\u202f000 pendant le minage seul"
        " (62 % du temps), le 16/10 08:11 ; ta meilleure boucle ici : 12\u202f340 en boucle (50 % du record)"
    )


def expected_top(ui):
    return (
        "Top of your destinations: Other & <Origin> (verified), ≈ 60,000 estimated merits/h (confidence A),"
        " 0 ly from origin. The Destinations table of ? said: ≈ 50,000 merits/h, confidence B, verified;"
        " it is recomputed at its own pace."
        if ui == "en"
        else "En tête de tes destinations : Other & <Origin> (vérifié), ≈ 60\u202f000 mérites/h estimés (confiance A),"
        " 0 AL du départ. La table des Destinations du ? disait : ≈ 50\u202f000 mérites/h, confiance B, vérifié ;"
        " elle se recalcule à son rythme."
    )


def expected_landmarks(ui):
    return sheet.Section(
        "Landmarks" if ui == "en" else "Repères",
        [
            ("p", ("Your record: " if ui == "en" else "Ton record : ") + expected_record(ui)),
            ("strong", expected_top(ui)),
        ],
        key="landmarks",
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_complete_received_facts_and_landmarks_are_independent_of_opposite_globals(ui, client):
    guide, top = received()
    live = {"hold": {}, "hold_known": True, "cargo_count": 0}
    before = deepcopy((guide, top, live))
    i18n.install("fr" if ui == "en" else "en")
    terms.install("fr" if client == "en" else "en")
    globals_before = i18n.current(), terms.current()
    shown = present.synthesis(guide, live, RULES, top, lang=i18n.lang(ui, strict=True), terms_code=client)
    assert [f for f in shown.facts if f.key in {"potential", "cycle", "time"}] == [
        expected_potential(ui),
        *expected_cycle_facts(ui, client),
    ]
    assert sheet.section_by_key(shown, "landmarks") == expected_landmarks(ui)
    assert (guide, top, live) == before and (i18n.current(), terms.current()) == globals_before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_cycle_term_survives_real_fact_projection_and_plain_html_renderers(ui, client):
    language = i18n.lang(ui, strict=True)
    facts = present.cycle_facts(received()[0]["cycle"], RULES, lang=language, terms_code=client)
    assert facts == expected_cycle_facts(ui, client)
    document = sheet.Document("", "", facts, [], kind="synthesis")
    before = deepcopy(document)
    projected = present.here_facets({"synthesis": document}, lang=language)["todo"]
    marks = sheet.Section(
        "Landmarks" if ui == "en" else "Repères",
        [("p", f"{f.label}{': ' if ui == 'en' else ' : '}{f.value}") for f in expected_cycle_facts(ui, client)],
        key="landmarks",
    )
    assert projected == sheet.Document("todo", "", [], [marks], kind="facet") and document == before
    plain = sheet.render_text(projected)
    rendered = sheet.render_html_doc(projected, lang=language)
    word = terms.inline("effect", "undermining", client)
    tip = terms.tip("effect", "undermining", client, translate=language.tr)
    encoded = html.escape(tip, quote=True).replace("\n", "&#10;")
    assert plain.count(word) == 2 and sheet.TERM_OPEN not in plain and sheet.TERM_CLOSE not in plain
    assert rendered.count(f'<span title="{encoded}">{html.escape(word)}</span>') == 2


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("value,factor,estimated", [(0, None, False), (0, 0, True), (12345, 1.5, False)])
def test_zero_unknown_and_estimated_factor_have_complete_literal_outputs(ui, value, factor, estimated):
    candidate = {"merits_per_hour_est": value, "system_factor": factor, "system_factor_estimated": estimated}
    before = deepcopy(candidate)
    expected = (
        ("≈ 0 estimated merits/h, confidence ?" if value == 0 else "≈ 12,345 estimated merits/h, confidence ?")
        if ui == "en"
        else ("≈ 0 mérites/h estimés, confiance ?" if value == 0 else "≈ 12\u202f345 mérites/h estimés, confiance ?")
    )
    if factor is not None:
        expected += (", multiplier " if ui == "en" else ", multiplicateur ") + (
            "~×0.00" if ui == "en" and estimated else "~×0,00" if estimated else "×1.50" if ui == "en" else "×1,50"
        )
    assert present.potential_text(candidate, lang=i18n.lang(ui)) == expected and candidate == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("kind", ["absent", "opaque", "owned", "known-rate"])
def test_missing_potential_preserves_complete_gap_and_only_renders_owned_detail(ui, kind):
    with rank_prose.structured():
        owned = rank_prose.text("pas de score")
    detail = owned if kind == "owned" else "pas de score <opaque>"
    candidate = (
        {}
        if kind == "absent"
        else {"merit_score": {"tons_per_hour": {"value": 0 if kind == "known-rate" else None, "detail": detail}}}
    )
    before = deepcopy(candidate)
    reason = ("no score" if ui == "en" else "pas de score") if kind == "owned" else detail if kind == "opaque" else None
    shown = present.potential_text(candidate, lang=i18n.lang(ui), terms_code="fr")
    expected = expected_missing_potential(ui, reason).value
    assert shown == expected and type(shown) is sheet.Gap and shown.key == "score" and shown.annotations == ()
    assert candidate == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize(
    "cycle", [None, {}, {"merits": 0, "mining_seconds": 0, "play_seconds": 0, "rank": 5, "control_points": 99}]
)
def test_empty_cycle_keeps_the_original_outer_guard(ui, cycle):
    before = deepcopy(cycle)
    assert present.cycle_facts(cycle, RULES, lang=i18n.lang(ui), terms_code="en") == [] and cycle == before


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("count", [0, 1, 2])
def test_complete_cycle_time_keeps_zero_rank_total_and_real_session_plural(ui, count):
    cycle = {
        "cycle": 101,
        "merits": 1,
        "rank": 0,
        "total_merits": 0,
        "control_points": 0,
        "mined_merits": 0,
        "mining_seconds": 60,
        "mining_sessions": count,
        "loop_seconds": 0,
    }
    before = deepcopy(cycle)
    text = (
        "cycle 101: +1 merits since Thursday 07:00 UTC; rank 0, ≈ 0 merits"
        if ui == "en"
        else "cycle 101 : +1 mérites depuis le jeudi 07:00 UTC ; rang 0, ≈ 0 mérites"
    )
    duration = (f"mining 1 min across {count} " if ui == "en" else f"minage 1 min sur {count} ") + (
        "session" if count == 1 or (ui == "fr" and count == 0) else "sessions"
    )
    expected = [sheet.Fact("cycle", "Cycle", text), sheet.Fact("time", "Time" if ui == "en" else "Temps", duration)]
    assert present.cycle_facts(cycle, RULES, lang=i18n.lang(ui), terms_code="en") == expected and cycle == before


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_game_open_only_is_never_a_measured_activity_or_an_invented_gain(ui):
    cycle = {"cycle": None, "merits": None, "play_seconds": 600, "control_points": None}
    assert present.cycle_facts(cycle, lang=i18n.lang(ui)) == [
        sheet.Fact(
            "cycle",
            "Cycle",
            "cycle None: +- merits since Thursday 07:00 UTC"
            if ui == "en"
            else "cycle None : +- mérites depuis le jeudi 07:00 UTC",
        ),
        sheet.Fact(
            "time",
            "Time" if ui == "en" else "Temps",
            "game open for 10 min since the start of the cycle, including breaks"
            if ui == "en"
            else "jeu ouvert 10 min depuis le début du cycle, pauses comprises",
        ),
    ]


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("client", ["en", "fr"])
def test_control_points_without_known_source_merits_do_not_invent_a_source(ui, client):
    effect = sheet.marked_term("effect", "undermining", client, inline=True)
    cycle = {"cycle": 101, "merits": 1, "control_points": 2, "undermining_merits": 0}
    text = (
        "cycle 101: +1 merits since Thursday 07:00 UTC; 2 control points contributed through " + effect
        if ui == "en"
        else "cycle 101 : +1 mérites depuis le jeudi 07:00 UTC ; 2 points de contrôle apportés en " + effect
    )
    assert present.cycle_facts(cycle, lang=i18n.lang(ui), terms_code=client) == [sheet.Fact("cycle", "Cycle", text)]


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_best_loop_uses_the_received_order_and_session_identity_without_resorting(ui):
    guide, _ = received()
    guide["best_loops"].append({**guide["best_loops"][0], "session_id": 999, "measured_per_hour": 999999})
    before = deepcopy(guide)
    assert present.best_loop_text(guide, lang=i18n.lang(ui)) == expected_record(ui) and guide == before
    guide["best_loops_here"][0]["session_id"] = 10
    expected = (
        "24,680 merits/h over the full loop at 2 A Ring (Opaque & <System>), 40,000 while mining alone"
        " (62% of the time), on 16 Oct 08:11"
        if ui == "en"
        else "24\u202f680 mérites/h en boucle sur 2 A Ring (Opaque & <System>), 40\u202f000 pendant le minage seul"
        " (62 % du temps), le 16/10 08:11"
    )
    assert present.best_loop_text(guide, lang=i18n.lang(ui)) == expected
    assert present.best_loop_text({}, lang=i18n.lang(ui)) is None


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("measured", [None, 0])
def test_complete_loop_unknown_zero_share_and_invalid_date_remain_distinct(ui, measured):
    loop = {"measured_per_hour": measured, "mining_per_hour": None, "mined_share": 0, "started_at": "invalid"}
    if measured is None:
        expected = "- merits/h while mining at ? (?), on ?" if ui == "en" else "- mérites/h au minage sur ? (?), le ?"
    else:
        expected = (
            "0 merits/h over the full loop at ? (?), - while mining alone (0% of the time), on ?"
            if ui == "en"
            else "0 mérites/h en boucle sur ? (?), - pendant le minage seul (0 % du temps), le ?"
        )
    assert present._loop_text(loop, lang=i18n.lang(ui)) == expected


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_record_ratio_retains_or_fallback_and_reference_zero_guard(ui):
    guide = {
        "best_loops": [{"session_id": 1, "measured_per_hour": 0, "mining_per_hour": 100}],
        "best_loops_here": [{"session_id": 2, "measured_per_hour": 0, "mining_per_hour": 50}],
    }
    expected = (
        "0 merits/h over the full loop at ? (?), 100 while mining alone; your best loop here: 50 over the full loop (50% of your record)"
        if ui == "en"
        else "0 mérites/h en boucle sur ? (?), 100 pendant le minage seul ; ta meilleure boucle ici : 50 en boucle (50 % du record)"
    )
    assert present.best_loop_text(guide, lang=i18n.lang(ui)) == expected
    guide["best_loops"][0]["mining_per_hour"] = 0
    expected = (
        "0 merits/h over the full loop at ? (?), 0 while mining alone; your best loop here: 50 over the full loop"
        if ui == "en"
        else "0 mérites/h en boucle sur ? (?), 0 pendant le minage seul ; ta meilleure boucle ici : 50 en boucle"
    )
    assert present.best_loop_text(guide, lang=i18n.lang(ui)) == expected


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("kind", ["absent", "same", "unknown"])
def test_landmark_empty_branch_keeps_the_existing_system_and_score_guards(ui, kind):
    guide, top = received()
    if kind == "same":
        top["system_address"] = guide["candidate"]["system_address"]
    elif kind == "unknown":
        top["merits_per_hour_est"] = None
    assert (
        present.landmarks({}, guide["candidate"], None if kind == "absent" else top, RULES, lang=i18n.lang(ui)) is None
    )


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("kind", ["below", "excluded", "equal"])
def test_landmark_strong_uses_only_the_existing_threshold_and_exclusion_owner(ui, kind):
    guide, top = received()
    top.pop("table")
    top["merits_per_hour_est"] = 0
    top["distance_ly"] = None
    if kind == "excluded":
        top["status"] = "exclu"
        top["evidence"] = {"exclusion": "Opaque <reason>"}
    elif kind == "equal":
        guide["candidate"]["merits_per_hour_est"] = 0
    status = ("excluded" if ui == "en" else "écarté") if kind == "excluded" else "verified" if ui == "en" else "vérifié"
    text = (
        f"Top of your destinations: Other & <Origin> ({status}), ≈ 0 estimated merits/h (confidence A)"
        if ui == "en"
        else f"En tête de tes destinations : Other & <Origin> ({status}), ≈ 0 mérites/h estimés (confiance A)"
    )
    expected = sheet.Section(
        "Landmarks" if ui == "en" else "Repères", [("strong" if kind == "equal" else "p", text)], key="landmarks"
    )
    assert present.landmarks({}, guide["candidate"], top, RULES, lang=i18n.lang(ui)) == expected


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_table_note_pending_precedes_agreement_and_unknown_price_stays_unknown(ui):
    language = i18n.lang(ui)
    row = {"merits_per_hour_est": None, "score_confidence": None, "status": "recommandable"}
    assert present.table_note(row, row, lang=language) == ""
    pending = {**row, "market_selection_pending": True}
    expected = (
        "The displayed ranking predates the saved market selection; a local recalculation has been requested."
        if ui == "en"
        else "Le classement affiché précède le choix de marché enregistré ; son recalcul local est demandé."
    )
    assert present.table_note(row, pending, lang=language) == expected
    table = {**row, "status": "exclu", "generated_at": "invalid"}
    expected = (
        "The Destinations table of ? said: no score, excluded; it is recomputed at its own pace."
        if ui == "en"
        else "La table des Destinations du ? disait : pas de score, écarté ; elle se recalcule à son rythme."
    )
    assert present.table_note(row, table, lang=language) == expected
    assert present.table_note(row, None, lang=language) == ""


@pytest.mark.parametrize("ui", ["en", "fr"])
@pytest.mark.parametrize("offset", [120, -300])
def test_table_date_keeps_the_parsed_local_instant_under_explicit_language(ui, offset, monkeypatch):
    moment = datetime(2026, 12, 31, 23, 45, tzinfo=UTC).astimezone(timezone(timedelta(minutes=offset)))
    calls = []

    def parsed(value):
        calls.append(value)
        return SimpleNamespace(astimezone=lambda: moment)

    monkeypatch.setattr(present, "parse_timestamp", parsed)
    i18n.install("fr" if ui == "en" else "en")
    expected = (
        ("1 Jan at 01:45" if offset > 0 else "31 Dec at 18:45")
        if ui == "en"
        else ("01/01 à 01:45" if offset > 0 else "31/12 à 18:45")
    )
    assert present._fmt_moment("received stamp", lang=i18n.lang(ui)) == expected and calls == ["received stamp"]


def test_new_language_inputs_are_optional_keyword_only_and_default_calls_stay_legacy(monkeypatch):
    names = (
        "potential_text",
        "landmarks",
        "best_loop_text",
        "_loop_text",
        "estimate_text",
        "cycle_facts",
        "table_note",
        "_fmt_moment",
    )
    for name in names:
        parameter = inspect.signature(getattr(present, name)).parameters["lang"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.default is None
    calls = []
    for name in ("potential_text", "landmarks", "cycle_facts"):
        original = getattr(present, name)

        def receive(*args, _name=name, _original=original, **kwargs):
            calls.append((_name, len(args), kwargs))
            return _original(*args, **kwargs)

        monkeypatch.setattr(present, name, receive)
    guide, top = received()
    i18n.install("fr")
    canonical = present.synthesis(guide, {}, RULES, top)
    assert calls == [("potential_text", 1, {}), ("cycle_facts", 2, {}), ("landmarks", 4, {})]
    calls.clear()
    assert present.synthesis(guide, {}, RULES, top, terms_code="not-a-client") == canonical
    assert calls == [("potential_text", 1, {}), ("cycle_facts", 2, {}), ("landmarks", 4, {})]
    assert next(f for f in canonical.facts if f.key == "potential") == sheet.Fact(
        "potential",
        "Potentiel ici",
        "≈ 12\u202f345 mérites/h estimés, confiance B, taux ×1,50",
        strong=True,
    )
    assert next(f for f in canonical.facts if f.key == "time") == sheet.Fact(
        "time",
        "Temps",
        "minage 1 h 01 sur 2 session(s), de la session à la vente 2 h 02 (4\u202f321 mérites/h) ; jeu ouvert 3 h 00 depuis le début du cycle, pauses comprises",
    )


def test_default_landmark_child_calls_keep_their_existing_positional_shapes(monkeypatch):
    calls = []
    for name in ("best_loop_text", "_loop_text", "estimate_text", "table_note", "_fmt_moment"):
        original = getattr(present, name)

        def receive(*args, _name=name, _original=original, **kwargs):
            calls.append((_name, len(args), kwargs))
            return _original(*args, **kwargs)

        monkeypatch.setattr(present, name, receive)
    guide, top = received()
    i18n.install("fr")
    canonical = present.landmarks(guide, guide["candidate"], top, RULES)
    expected = [
        ("best_loop_text", 1, {}),
        ("_loop_text", 1, {}),
        ("estimate_text", 1, {}),
        ("table_note", 2, {}),
        ("_fmt_moment", 1, {}),
    ]
    assert calls == expected
    calls.clear()
    assert present.landmarks(guide, guide["candidate"], top, RULES, terms_code="not-a-client") == canonical
    assert calls == expected


@pytest.mark.parametrize("ui", ["en", "fr"])
def test_exclusion_keeps_potential_absent_and_implicit_terms_follow_the_received_ui(ui):
    guide, top = received()
    language = i18n.lang(ui)
    terms.install("fr" if ui == "en" else "en")
    explicit = present.synthesis(guide, {}, RULES, top, lang=language, terms_code=ui)
    assert present.synthesis(guide, {}, RULES, top, lang=language) == explicit
    guide["candidate"].update(status="exclu", evidence={"exclusion": "Opaque <reason>"})
    shown = present.synthesis(guide, {}, RULES, top, lang=language)
    assert all(f.key != "potential" for f in shown.facts)
