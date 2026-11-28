# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Window formats preserve historical casts, typed facts and public formatting defaults."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import candidates, i18n, score, trials
from emerit.app import destinations_qt, destinations_view, present
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.rules import load_rules

NOW = datetime(2026, 10, 8, 14, 5, tzinfo=UTC)
STAMP = "2026-10-08T14:05:00Z"
BIG = 2**53 + 1
ADDRESS = 2**63 - 1
RULES = load_rules()


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    before = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(before)


def _pick(language: str, french: str, english: str) -> str:
    return french if language == "fr" else english


def _candidate(**changes: Any) -> dict[str, Any]:
    row = {
        "rank": 1000,
        "system_address": ADDRESS,
        "system_name": "<A & B>",
        "status": "recommandable",
        "controlling_power": "Zemina Torval",
        "powerplay_state": "Exploited",
        "pp_activity": "undermining",
        "merits_per_hour_est": 1234.5,
        "score_confidence": "B",
        "best_merits_per_ton": 1234.5,
        "best_commodity": "platinum",
        "best_station": "<Full station & name>",
        "best_station_pad": "L",
        "best_sell_price": BIG,
        "best_demand": BIG,
        "best_price_observed_at": iso_utc(NOW - timedelta(days=3)),
        "distance_ly": 1234.5,
        "frontline_distance_ly": "1234.5",
        "system_factor": "1.50",
        "system_factor_detail": "Fixed source detail",
        "system_factor_estimated": True,
        "population": 5_400_000,
        "bonus": -0.0001,
        "chosen_activities": ["bounty_hunting"],
        "activity_scores": [
            {
                "key": "bounty_hunting",
                "merits_per_hour": 1234.5,
                "confidence": "B",
                "detail": "Fixed measurement",
            }
        ],
        "best_activity": "bounty_hunting",
        "evidence": {},
        "checklist": [],
        "reasons": [],
    }
    row.update(changes)
    return row


@pytest.mark.parametrize(
    ("value", "french", "english"),
    [
        (None, "-", "-"),
        (0, "0", "0"),
        (-0.0, "-0", "-0"),
        (1234.5, "1\u202f234", "1,234"),
        (999.5, "1\u202f000", "1,000"),
        (-999.5, "-1\u202f000", "-1,000"),
        (BIG, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992"),
        (float("nan"), "nan", "nan"),
        (float("inf"), "inf", "inf"),
        (-float("inf"), "-inf", "-inf"),
    ],
)
def test_amount_keeps_the_f_format_boundary(language: str, value: Any, french: str, english: str) -> None:
    assert present.amount_text(value) == _pick(language, french, english)


@pytest.mark.parametrize("value", ("1234", object(), []))
def test_amount_does_not_add_numeric_coercion_or_a_fallback(language: str, value: Any) -> None:
    with pytest.raises((TypeError, ValueError)):
        present.amount_text(value)


@pytest.mark.parametrize("value", (BIG, -BIG))
def test_direct_integer_quantities_keep_every_unit(language: str, value: int) -> None:
    expected = _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993")
    assert present.integer_text(value) == ("-" if value < 0 else "") + expected


@pytest.mark.parametrize(
    ("value", "french", "english"),
    [
        (None, "?", "?"),
        (0, "0", "0"),
        (999, "999", "999"),
        (1000, "1 k", "1 k"),
        (999_999, "1000 k", "1000 k"),
        (1_000_000, "1,0 M", "1.0 M"),
        (999_999_999, "1000,0 M", "1000.0 M"),
        (1_000_000_000, "1,0 G", "1.0 G"),
    ],
)
def test_population_uses_raw_thresholds_without_promoting_rounded_values(
    language: str, value: int | None, french: str, english: str
) -> None:
    assert present.population_text(value) == _pick(language, french, english)


@pytest.mark.parametrize(
    ("minutes", "french", "english"),
    [
        (59.99, "60 min", "60 min"),
        (60, "1 h", "1 h"),
        (47.99 * 60, "48 h", "48 h"),
        (48 * 60, "2 j", "2 d"),
        (-2, "-2 min", "-2 min"),
    ],
)
def test_cell_age_keeps_its_pre_rounding_branches(language: str, minutes: float, french: str, english: str) -> None:
    stamp = (NOW - timedelta(minutes=minutes)).isoformat()
    assert present.fmt_age(NOW, stamp) == _pick(language, french, english)
    assert present.fmt_age(NOW, None) == present.fmt_age(NOW, "invalid") == "?"


@pytest.mark.parametrize(
    ("value", "french", "english"),
    [
        (-0.0001, "−0\u00a0%", "−0%"),
        (-0.0, "0\u00a0%", "0%"),
        (0.25, "+25\u00a0%", "+25%"),
        (-0.35, "−35\u00a0%", "−35%"),
    ],
)
def test_bonus_sign_is_chosen_before_rounding(language: str, value: float, french: str, english: str) -> None:
    assert present._signed_percent(value) == _pick(language, french, english)


def test_metric_casts_factor_precision_and_missing_values_stay_local(language: str) -> None:
    assert present.fmt_score({"merits_per_hour_est": "1234.5", "score_confidence": "B"}) == _pick(
        language, "1\u202f234 B", "1,234 B"
    )
    assert present.per_ton_text({"best_merits_per_ton": "1234.5"}) == _pick(language, "1\u202f234", "1,234")
    assert present.rate_text({"system_factor": "1.50", "system_factor_estimated": True}) == _pick(
        language, "~×1,50", "~×1.50"
    )
    assert present.rate_text({"system_factor": -0.0}) == _pick(language, "×-0,00", "×-0.00")
    assert present.rate_text({}) == present.per_ton_text({}) == present.fmt_score({}) == "-"
    with pytest.raises(ValueError):
        present.rate_text({"system_factor": "invalid"})
    with pytest.raises(TypeError):
        present._signed_percent(None)  # type: ignore[arg-type]


def test_ranking_timestamp_stays_utc_across_a_year_boundary(language: str) -> None:
    assert present.utc_stamp_text("2026-12-31T23:45:00-02:00") == _pick(language, "01/01 01:45", "1 Jan 01:45")
    assert present.utc_stamp_text(None) == present.utc_stamp_text("") == present.utc_stamp_text("invalid") == "?"
    with pytest.raises(AttributeError):
        present.utc_stamp_text(7)  # type: ignore[arg-type]


@pytest.mark.parametrize("listed", (False, True))
@pytest.mark.parametrize("count", (None, 0, 1, 2, 1234))
def test_both_ranking_heads_select_grammar_from_the_raw_count(
    language: str, listed: bool, count: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = {
        "generated_at": STAMP,
        "candidate_count": count,
        "parameters": {"activities": ["bounty_hunting"]} if listed else {},
    }
    before = copy.deepcopy(run)
    seen: list[int] = []
    real_ntr = i18n.Lang.ntr

    def selected(ui: i18n.Lang, singular: str, plural: str, cardinal: int) -> str:
        seen.append(cardinal)
        return real_ntr(ui, singular, plural, cardinal)

    monkeypatch.setattr(i18n.Lang, "ntr", selected)
    result = present.ranking_freshness(
        run, NOW, power=None, activities=frozenset({"bounty_hunting"}), methods=frozenset(), pad=None
    )
    number = "?" if count is None else _pick(language, "1\u202f234", "1,234") if count == 1234 else str(count)
    noun = "système" if count in (0, 1) else "systèmes"
    if language == "en":
        noun = "system" if count == 1 else "systems"
    stamp = _pick(language, "08/10 14:05", "8 Oct 14:05")
    head = _pick(
        language,
        f"Classement calculé le {stamp} UTC, {number} {noun}",
        f"Ranking computed on {stamp} UTC, {number} {noun}",
    )
    assert (
        result["tip"]
        .splitlines()[0]
        .startswith(head + (" : " if language == "fr" and listed else ": " if listed else "."))
    )
    assert seen == [count if count is not None else 2]
    assert result["tone"] == "muted" and run == before
    assert "⟦" not in result["tip"]


def test_candidate_values_keep_identity_raw_facts_and_exact_direct_integers(language: str) -> None:
    candidate = _candidate()
    before = copy.deepcopy(candidate)
    values = present.candidate_row(candidate, NOW)
    cell = dict(zip(present.COLUMN_KEYS, values, strict=True))
    assert cell["rank"] == "1000" and cell["system"] == "<A & B>"
    assert cell["ship"] == "—"
    exact = _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993")
    assert cell["price"] == cell["demand"] == exact
    assert cell["score"] == _pick(language, "1\u202f234 B", "1,234 B")
    assert cell["distance"] == cell["front"] == _pick(language, "1\u202f234", "1,234")
    assert cell["rate"] == _pick(language, "~×1,50", "~×1.50")
    assert cell["population"] == _pick(language, "5,4 M", "5.4 M")
    assert candidate == before and candidate["system_address"] == ADDRESS
    detail = destinations_view.candidate_detail(candidate, RULES, NOW)
    assert detail.address == ADDRESS and detail.name == "<A & B>"
    detail_values = [line.value for group in detail.groups for line in group.lines]
    assert exact in detail_values and _pick(language, "~×1,50", "~×1.50") in detail_values
    assert candidate == before


def test_expected_price_marks_and_unknown_zero_cells_do_not_change_the_facts(language: str) -> None:
    candidate = _candidate(
        best_sell_price=0, best_demand=0, distance_ly=0, frontline_distance_ly=None, population=0, community_goal=True
    )
    candidate["alternatives"] = [
        {
            "station": candidate["best_station"],
            "commodity": "platinum",
            "state_price": {"raw_price": 12, "expected_price": 0},
        }
    ]
    before = copy.deepcopy(candidate)
    cells = dict(zip(present.COLUMN_KEYS, present.candidate_row(candidate, NOW), strict=True))
    assert cells["price"] == "~0*" and cells["demand"] == cells["distance"] == cells["population"] == "0"
    assert cells["front"] == "?" and candidate == before
    missing = _candidate(best_sell_price=None, best_demand=None, distance_ly=None)
    cells = dict(zip(present.COLUMN_KEYS, present.candidate_row(missing, NOW), strict=True))
    assert cells["price"] == cells["demand"] == cells["observed"] == "-" and cells["distance"] == "?"


def test_choice_annotation_keeps_one_visible_owner_and_never_changes_the_price(language: str) -> None:
    facts = {"ids": [901, 902], "names": ["<Ignored & market>"], "unknown_count": 1}
    candidate = _candidate(evidence={"market_selection": facts})
    before = copy.deepcopy(candidate)
    annotation = present.candidate_market_selection(candidate, include_origins=False)["text"]
    visible = frozenset({"score", "station"})
    cells = dict(zip(present.COLUMN_KEYS, present.candidate_row(candidate, NOW, visible_columns=visible), strict=True))
    assert cells["score"].startswith(annotation + " · ")
    assert not cells["price"].startswith(annotation) and not cells["station"].startswith(annotation)
    assert sum(text.startswith(annotation + " · ") for text in cells.values()) == 1
    pending = {**candidate, "market_selection_pending": True}
    assert present.candidate_row(pending, NOW, visible_columns=visible)[present.COLUMN_INDEX["score"]].startswith(
        i18n.tr("avant choix") + " · "
    )
    assert candidate == before and candidate["best_sell_price"] == BIG


def test_filter_chips_view_distance_and_footer_keep_raw_filter_values(language: str) -> None:
    spec = present.CandidateFilter(max_distance=1234.5, price_min=1234.5, demand_min=1234.5, max_front=1234.5)
    before = spec.as_dict()
    grouped = _pick(language, "1\u202f234", "1,234")
    assert grouped in destinations_view.filter_words(spec)[0]
    for key in ("price_min", "demand_min", "max_front"):
        assert grouped in present._filter_value(key, 1234.5)
    footer = present.rows_footer(1000, 2000, 3000)
    assert all(
        _pick(language, french, english) in footer
        for french, english in (("1\u202f000", "1,000"), ("2\u202f000", "2,000"), ("3\u202f000", "3,000"))
    )
    assert spec.as_dict() == before


def test_lead_activity_and_empty_states_keep_their_counts_medians_and_actions(language: str) -> None:
    stats = {
        "bounty_hunting": {"median": 1234.5, "count": 1234, "lead": 1234},
        "power_kills": {"median": 0.0, "count": 1, "lead": 0, "rows": 1},
    }
    before = copy.deepcopy(stats)
    items = present.lead_activity_items(stats)
    assert [item["key"] for item in items] == ["bounty_hunting", "power_kills"]
    assert _pick(language, "1\u202f234", "1,234") in items[0]["text"]
    assert items[1]["median"] == 0 and items[1]["enabled"] and stats == before
    state = present.destinations_empty(run={}, filtered=0, total=1234, known_systems=3000, running=False, jobs=True)
    assert state["kind"] == "no_result" and state["action"] == "clear"
    assert _pick(language, "1\u202f234", "1,234") in state["lines"][0]
    assert (
        present.destinations_empty(run={}, filtered=1, total=1234, known_systems=3000, running=False, jobs=True) is None
    )


@pytest.mark.parametrize("offset", (120, -300))
def test_local_table_date_and_note_keep_the_same_parsed_instant(
    language: str, offset: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    stamp = "2026-12-31T23:45:00Z"
    moment = parse_timestamp(stamp).astimezone(timezone(timedelta(minutes=offset)))
    seen: list[str] = []

    def parsed(value: str) -> Any:
        seen.append(value)
        return SimpleNamespace(astimezone=lambda: moment)

    monkeypatch.setattr(present, "parse_timestamp", parsed)
    rendered = present._fmt_moment(stamp)
    assert seen == [stamp]
    expected = (
        _pick(language, "01/01 à 01:45", "1 Jan at 01:45")
        if offset > 0
        else _pick(language, "31/12 à 18:45", "31 Dec at 18:45")
    )
    assert rendered == expected
    row = {"generated_at": stamp, "merits_per_hour_est": 1234.5, "score_confidence": "B", "status": "recommandable"}
    before = copy.deepcopy(row)
    note = present.table_note({"merits_per_hour_est": 2000, "score_confidence": "B", "status": "recommandable"}, row)
    assert expected in note and _pick(language, "1\u202f234", "1,234") in note and row == before
    assert present.table_note(row, row) == ""


def test_sale_and_here_values_preserve_complete_source_details_and_guards(language: str) -> None:
    plan = {"items": [{"commodity": "platinum", "tons": BIG}], "stations": []}
    before = copy.deepcopy(plan)
    sale = present.sale_summary(plan)
    assert _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993") in sale["text"]
    assert plan == before and present.sale_summary(None) is None
    candidate = _candidate()
    retained = present.retained_sale(candidate)
    assert (
        _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992") in retained["text"]
    )
    line = present.here_line(candidate, "Arissa Lavigny-Duval")
    assert _pick(language, "5,4 M", "5.4 M") in line and _pick(language, "−0\u00a0%", "−0%") in line
    assert "hab." not in present.here_line(_candidate(population=0), "Arissa Lavigny-Duval")
    banner = present.here_banner({"candidate": candidate}, None, RULES, now=NOW)
    assert _pick(language, "1\u202f234", "1,234") in banner["yield_text"]
    assert banner["merits_per_hour"] == 1234.5 and banner["confidence"] == "B"


def test_real_number_fields_display_parse_and_validate_without_changing_precision(language: str) -> None:
    app = QApplication.instance()
    assert app is not None and app.font().family() == "Segoe UI" and app.font().pointSize() == 9
    amount, decimal = destinations_qt.AmountBox(), destinations_qt.DecimalBox()
    try:
        amount.setRange(0, 2_000_000)
        amount.setSuffix(" cr")
        amount.setValue(123456)
        expected = _pick(language, "123\u202f456", "123,456")
        assert amount.text() == expected + " cr"
        entered = _pick(language, "654\u202f321", "654,321")
        amount.lineEdit().setText(entered + " cr")
        QTest.keyClick(amount, Qt.Key.Key_Return)
        assert amount.value() == amount.valueFromText(entered + " cr") == 654321
        assert amount.validate(expected + " cr", 0)[0] == destinations_qt.QValidator.State.Acceptable
        decimal.setRange(0, 2_000_000)
        decimal.setDecimals(0)
        assert decimal.textFromValue(1234.5) == _pick(language, "1\u202f234", "1,234")
        assert decimal.valueFromText("1,234") == decimal.valueFromText("1\u202f234") == 1234
        decimal.setDecimals(2)
        assert decimal.textFromValue(1234.5) == _pick(language, "1234,5", "1234.5")
        assert decimal.valueFromText(_pick(language, "1234,5", "1234.5")) == 1234.5
        assert decimal.valueFromText(_pick(language, "1234.5", "1234,5")) == 12345
    finally:
        amount.close()
        decimal.close()


def test_core_and_other_ui_owners_keep_their_public_defaults(language: str) -> None:
    assert score.fmt_merits(1234.5) == "1\u202f234"
    assert candidates.fmt_population(5_400_000) == "5,4 M"
    assert trials.fmt_stamp(STAMP) == "08/10 14:05"
    assert present._thousands(1234.5) == _pick(language, "1\u202f234", "1,234")
    assert _pick(language, "1\u202f234", "1,234") in present.merits_text({"undermining": 1234}, {})
