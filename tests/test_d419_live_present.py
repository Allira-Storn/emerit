# SPDX-License-Identifier: GPL-3.0-or-later
"""Live prospect presentation counts events, not repeated material mentions."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import i18n
from emerit.app import present
from emerit.app.live import LiveTracker
from emerit.rules import load_rules
from tests.test_d419_live_prospect import _p, _session

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
RING = "Synthetic 2 A Ring"


def _candidate(*, site=RING, commodity="platinum"):
    return {
        "system_name": "Synthetic",
        "system_address": 101,
        "best_commodity": commodity,
        "best_station": "Synthetic Station",
        "alternatives": [
            {"commodity": commodity, "site": site, "station": "Synthetic Station", "method": "laser", "usable": True}
        ],
    }


def _detail(session, candidate=None, minimum=2):
    state = LiveTracker._session_state(session, NOW)
    return present._live_prospect_detail(
        state, candidate or _candidate(), minimum, live_address=101, lang=i18n.lang("fr"), terms_code="fr"
    )


def test_equal_mentions_are_one_event_each_and_zero_is_not_positive():
    session = _session([_p(25), _p(25)], [_p(0)])
    session.prospect_summary = {"platinum": {"count": 3, "sum": 50.0, "max": 25.0, "motherlode": 0}}
    detail, verified = _detail(session)
    assert verified is False
    assert "nombre d'astéroïdes distincts non confirmé" in detail
    assert "2 prospections reçues" in detail
    assert "2 proportions exploitables, moyenne 12,5 %" in detail
    assert "3/2" not in detail and "astéroïdes prospectés" not in detail


def test_complete_event_coverage_does_not_mark_the_live_threshold_done():
    state = LiveTracker._session_state(_session([_p(25), _p(25)], [_p(0)]), NOW)
    rules = load_rules()
    rules = replace(rules, verification=replace(rules.verification, prospect_min_asteroids=2))
    tasks = present._live_tasks(
        {"system_address": 101, "session": state}, rules, _candidate(), frozenset(), 101, lang=i18n.lang("fr")
    )
    task = next(item for item in tasks if item.kind == "prospect")
    assert task.state == present.WAIT and "nombre d'astéroïdes distincts non confirmé" in task.detail


def test_conflict_retains_real_zero_but_does_not_confirm_presence():
    detail, verified = _detail(_session([_p(25), _p(70)], [_p(0)]))
    assert verified is False
    assert "1 proportion exploitable, moyenne 0,0 %" in detail
    assert "relevés partiels" in detail


def test_complete_zero_and_underflow_do_not_turn_into_positive_detection():
    detail, verified = _detail(_session([_p(0)]), minimum=1)
    assert verified is False
    assert "moyenne 0,0 %" in detail and "présence du minerai retenu non confirmée" in detail
    detail, verified = _detail(_session([_p(5e-324)]), minimum=1)
    assert verified is False
    assert "< 0,1 %" in detail and "estimation indisponible" in detail


def test_core_only_and_misaligned_counts_never_fabricate_a_zero():
    session = _session([_p(25)])
    session.prospect_summary = {"painite": {"motherlode": 1}}
    detail, _ = _detail(session, minimum=1)
    assert "Painite : proportion inconnue · 1 signalement de cœur à confirmer" in detail
    session.prospected = 2
    detail, verified = _detail(session)
    assert verified is False and "détails de prospection indisponibles" in detail
    assert "moyenne" not in detail


def test_legacy_packet_and_unknown_count_do_not_become_measurement_or_zero():
    old = {"prospected": 2, "materials": {"platinum": {"hits": 3, "mean": 25}}}
    detail, verified = present._live_prospect_detail(old, _candidate(), 2, lang=i18n.lang("fr"), terms_code="fr")
    assert verified is False and "2 prospections reçues" in detail
    assert "détails de prospection indisponibles" in detail and "3/2" not in detail
    detail, verified = present._live_prospect_detail({}, _candidate(), 2, lang=i18n.lang("fr"), terms_code="fr")
    assert not verified and detail == "nombre de prospections inconnu"


def test_other_site_or_mineral_cannot_confirm_target_and_waiting_does_not_hide_check():
    session = _session([_p(25)])
    state = LiveTracker._session_state(session, NOW)
    rules = load_rules()
    rules = replace(rules, verification=replace(rules.verification, prospect_min_asteroids=1))
    candidate = _candidate(site="Synthetic 2 B Ring")
    tasks = present._live_tasks(
        {"system_address": 101, "session": state}, rules, candidate, frozenset(), lang=i18n.lang("fr")
    )
    prospect = next(item for item in tasks if item.kind == "prospect")
    assert prospect.state == present.WAIT and prospect.rank == present.LIVE_TODO_RANK
    check = present.HereTask("Vérification cible", present.TODO, "à vérifier", "todo", "prospect", present.CHECK_RANK)
    folded = present._fold([prospect, check])
    assert folded[0].label == "Vérification cible"


def test_missing_other_system_and_acquisition_support_never_confirm_target():
    state = LiveTracker._session_state(_session([_p(25)]), NOW)
    candidate = _candidate()
    for address, current in ((None, candidate), (102, candidate), (101, {**candidate, "pp_activity": "acquisition"})):
        detail, verified = present._live_prospect_detail(
            state, current, 1, live_address=address, lang=i18n.lang("fr"), terms_code="fr"
        )
        assert not verified and "moyenne 25,0 %" in detail


def test_unusable_different_station_or_core_option_cannot_confirm_surface_presence():
    state = LiveTracker._session_state(_session([_p(25)]), NOW)
    candidate = _candidate()
    baseline = candidate["alternatives"][0]
    for change in ({"usable": False}, {"station": "Other"}, {"method": "core"}):
        current = {**candidate, "alternatives": [{**baseline, **change}]}
        detail, verified = present._live_prospect_detail(
            state, current, 1, live_address=101, lang=i18n.lang("fr"), terms_code="fr"
        )
        assert not verified and "moyenne 25,0 %" in detail


def test_too_many_distinct_commodities_report_the_hidden_count():
    session = _session(
        [{"Name": name, "Proportion": 10} for name in ("platinum", "gold", "silver", "osmium", "painite", "palladium")]
    )
    detail, _ = _detail(session, minimum=1)
    assert "1 autre minerai" in detail


def test_inconsistent_coverage_is_not_shown_as_a_measurement():
    state = LiveTracker._session_state(_session([_p(25)], [_p(0)]), NOW)
    row = state["prospect_events"]["materials"]["platinum"]
    row["known_events"] = 1  # The supplied full-sample fraction no longer has complete coverage.
    detail, verified = present._live_prospect_detail(state, _candidate(), 2, lang=i18n.lang("fr"), terms_code="fr")
    assert not verified and "détails de prospection indisponibles" in detail
    assert "moyenne" not in detail


@pytest.mark.parametrize(
    ("ui", "terms_code", "mineral", "expected"),
    [
        ("fr", "en", "Platinum", "2 proportions exploitables, moyenne 12,5 %"),
        ("en", "fr", "Platine", "usable proportion in 2 events; mean 12.5%"),
    ],
)
def test_captured_ui_and_game_languages_remain_independent(ui, terms_code, mineral, expected):
    session = _session([_p(25), _p(25)], [_p(0)])
    state = LiveTracker._session_state(session, NOW)
    detail, verified = present._live_prospect_detail(
        state, _candidate(), 2, live_address=101, lang=i18n.lang(ui), terms_code=terms_code
    )
    assert not verified and mineral in detail and expected in detail


def test_english_small_positive_does_not_round_to_zero():
    state = LiveTracker._session_state(_session([_p(5e-324)]), NOW)
    detail, verified = present._live_prospect_detail(state, _candidate(), 1, lang=i18n.lang("en"), terms_code="en")
    assert not verified and "< 0.1%" in detail
    assert "estimate unavailable" in detail
