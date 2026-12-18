# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Recap UI formats preserve raw facts, historical coercions and public messages."""

from __future__ import annotations

import copy
import html
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from types import MethodType, SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTableWidget

from emerit import bgs_factions, bgs_missions, i18n, share, tracking
from emerit.app import present, squad_qt, track_view
from emerit.powerplay import parse_timestamp

NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)
BIG = 2**53 + 1
ADDRESS = 2**63 - 1


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


def _pick(language: str, french: str, english: str) -> str:
    return french if language == "fr" else english


def _system(**changes: Any) -> dict[str, Any]:
    value = {
        "address": ADDRESS,
        "name": "<A & B>",
        "target": False,
        "total_merits": 1234,
        "merits": {"reinforcement": 1234},
        "cp": {"reinforcement": 1234.5},
        "faction": {},
        "faction_present": False,
        "share": {},
        "last_at": "",
    }
    value.update(changes)
    return value


def _recap(count: Any = 1234, up: Any = 2) -> dict[str, Any]:
    system = _system()
    return {
        "period": "tick",
        "start": "2026-09-24T07:00:00Z",
        "end": "2026-09-29T12:00:00Z",
        "period_label": "depuis le tick",
        "signature": "CMDR Test",
        "faction": "<Faction & name>",
        "totals": {
            "total_merits": count,
            "merits": {"reinforcement": 1234},
            "cp": {"reinforcement": 1234.5},
            "faction": {"influence_up": up, "bounties": 1_234_500},
            "share": {},
        },
        "targets": {"merits": {}, "cp": {}, "faction": {}},
        "groups": [{"key": "faction", "systems": [system]}],
        "idle_targets": [],
    }


def _here(system: dict[str, Any] | None, *, address: int | None = ADDRESS) -> dict[str, Any]:
    return {"address": address, "system": system, "faction": "<Faction & name>", "period": "tick"}


def _entry(**changes: Any) -> dict[str, Any]:
    value = {
        "kind": "reinforcement",
        "merits": 1234,
        "cp": 1234.5,
        "system_cp": 12_345,
        "share": 0.042,
        "status": tracking.STATUS_OK,
        "rate": 2.6,
        "emergency_rate": 4.0,
        "power": "Arissa Lavigny-Duval",
        "lag_minutes": 60,
    }
    value.update(changes)
    value["counted_cp"] = value["share"] * value["system_cp"] if value["share"] is not None else None
    return value


@pytest.mark.parametrize(
    ("value", "french", "english"),
    [
        (None, "0", "0"),
        (False, "0", "0"),
        ("", "0", "0"),
        (-0.0, "0", "0"),
        (1234.5, "1\u202f234", "1,234"),
        (1235.5, "1\u202f236", "1,236"),
        (-1234.5, "-1\u202f234", "-1,234"),
        ("1234.5", "1\u202f234", "1,234"),
        (BIG, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992"),
    ],
)
def test_metric_formats_keep_the_float_round_int_boundary(language: str, value: Any, french: str, english: str) -> None:
    expected = _pick(language, french, english)
    assert present._thousands(value) == expected
    assert squad_qt._num(value) == expected


@pytest.mark.parametrize(
    ("value", "error"),
    [("invalid", ValueError), (object(), TypeError), (float("nan"), ValueError), (float("inf"), OverflowError)],
)
def test_metric_formats_do_not_add_a_catch_or_change_refusals(
    language: str, value: Any, error: type[Exception]
) -> None:
    for formatter in (present._thousands, squad_qt._num):
        with pytest.raises(error):
            formatter(value)


@pytest.mark.parametrize("count", (0, 1, 2, 1234, BIG, None))
def test_the_three_merit_totals_use_raw_plural_counts_after_their_own_normalization(
    language: str, count: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = i18n.Lang.ntr
    seen: list[int] = []

    def record(self: i18n.Lang, singular: str, plural: str, cardinal: int) -> str:
        if singular == "{0} mérite":
            seen.append(cardinal)
        return original(self, singular, plural, cardinal)

    monkeypatch.setattr(i18n.Lang, "ntr", record)
    raw = count or 0
    displayed = _pick(language, f"{int(round(float(raw))):,}".replace(",", "\u202f"), f"{int(round(float(raw))):,}")
    word = _pick(language, "mérite" if raw == 1 else "mérites", "merit" if raw == 1 else "merits")
    expected = displayed + " " + word
    data = _recap(count)
    before = copy.deepcopy(data)
    assert present.activity_card(data)[1] == expected
    here = _here(_system(total_merits=count))
    assert present.here_summary(here)["total"] == expected
    assert f"<b>{expected}</b>" in present.here_activity_html(here)
    assert seen == [2 if raw == 0 else raw] * 4  # summary also composes its full tooltip
    assert data == before


def test_absent_here_merits_do_not_create_a_zero_line_and_a_missing_card_key_still_refuses(language: str) -> None:
    here = _here(_system(total_merits=None, merits={}, cp={}))
    assert "<b>0 " not in present.here_activity_html(here)
    assert present.here_summary(_here(None))["total"] == ""
    assert present.here_summary(_here(None, address=None))["total"] == ""
    data = _recap()
    del data["totals"]["total_merits"]
    with pytest.raises(KeyError):
        present.activity_card(data)


@pytest.mark.parametrize("raw", ("1234.5", True, False, 1.0, "", None))
def test_non_integer_card_totals_keep_their_accepted_cast_and_historical_plural(language: str, raw: Any) -> None:
    data = _recap(raw)
    displayed = f"{int(round(float(raw or 0))):,}"
    if language == "fr":
        displayed = displayed.replace(",", "\u202f")
    assert present.activity_card(data)[1] == displayed + _pick(language, " mérites", " merits")


@pytest.mark.parametrize("refuses", (False, True))
def test_card_reads_the_raw_total_once_and_formats_before_plural_selection_without_new_protocols(
    language: str, refuses: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    log: list[str] = []

    class Value:
        def __bool__(self) -> bool:
            log.append("bool")
            return True

        def __float__(self) -> float:
            log.append("float")
            if refuses:
                raise ValueError("Historical conversion refusal")
            return 1234.5

        def __eq__(self, _other: Any) -> bool:
            raise AssertionError("The raw non-integer total was not compared")

        def __abs__(self) -> Any:
            raise AssertionError("The raw non-integer total was not a plural count")

    class Totals(dict[str, Any]):
        def __getitem__(self, key: str) -> Any:
            if key == "total_merits":
                log.append("getitem")
            return super().__getitem__(key)

    original = i18n.Lang.ntr

    def record(self: i18n.Lang, singular: str, plural: str, count: int) -> str:
        if singular == "{0} mérite":
            log.append("ntr:" + str(count))
        return original(self, singular, plural, count)

    monkeypatch.setattr(i18n.Lang, "ntr", record)
    data = _recap()
    data["faction"] = None
    data["totals"] = Totals(data["totals"], total_merits=Value())
    if refuses:
        with pytest.raises(ValueError, match="Historical conversion refusal"):
            present.activity_card(data)
        assert log == ["getitem", "bool", "float"]
    else:
        assert present.activity_card(data)[1] == _pick(language, "1\u202f234 mérites", "1,234 merits")
        assert log == ["getitem", "bool", "float", "ntr:2"]


def test_card_does_not_treat_an_integer_subclass_as_a_native_plural_count(language: str) -> None:
    log: list[str] = []

    class Count(int):
        def __bool__(self) -> bool:
            log.append("bool")
            return True

        def __float__(self) -> float:
            log.append("float")
            return 1.0

        def __eq__(self, _other: Any) -> bool:
            raise AssertionError("The subclass was not historically a grammatical count")

        def __abs__(self) -> Any:
            raise AssertionError("The subclass was not historically a grammatical count")

    assert present.activity_card(_recap(Count(1)))[1] == _pick(language, "1 mérites", "1 merits")
    assert log == ["bool", "float"]


@pytest.mark.parametrize("up", (None, "0012", True, 1.5, BIG, -BIG))
def test_mission_cells_keep_non_integer_empty_formats_and_an_exact_integer_placeholder(language: str, up: Any) -> None:
    work = {"missions": BIG, "influence_up": up}
    system = _system(faction=work)
    data = {"groups": [{"key": "faction", "systems": [system]}]}
    before = copy.deepcopy(data)
    (row,) = present.activity_rows(data)
    mission = _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993")
    if type(up) is int:
        upper = mission if up > 0 else "-" + mission
    else:
        upper = f"{up}"
    assert row["cells"][8] == [f"{mission} (+{upper})", int(up or 0)]
    assert row["address"] == ADDRESS and row["name"] == "<A & B>" and row["faction_work"]
    assert data == before


def test_missions_preserve_format_before_key_conversion_including_custom_integer_subclasses(language: str) -> None:
    log: list[str] = []

    class Value(int):
        def __format__(self, spec: str) -> str:
            log.append("format:" + spec)
            return "EMPTY" if not spec else "WRONG"

        def __str__(self) -> str:
            raise AssertionError("The historical placeholder did not use str")

        def __int__(self) -> int:
            log.append("int")
            return 7

    data = {"groups": [{"key": "faction", "systems": [_system(faction={"missions": 1, "influence_up": Value(7)})]}]}
    assert present.activity_rows(data)[0]["cells"][8] == ["1 (+EMPTY)", 7]
    assert log == ["format:", "int"]
    data["groups"][0]["systems"][0]["faction"] = {"missions": 1}
    assert present.activity_rows(data)[0]["cells"][8] == ["1 (+None)", 0]
    data["groups"][0]["systems"][0]["faction"] = {"missions": 1, "influence_up": "bad"}
    with pytest.raises(ValueError):
        present.activity_rows(data)


@pytest.mark.parametrize(
    ("value", "french", "english"),
    [
        (9999, "9\u202f999 cr", "9,999 cr"),
        (10_000, "10 k cr", "10 k cr"),
        (999_999, "1000 k cr", "1000 k cr"),
        (1_000_000, "1,0 M cr", "1.0 M cr"),
        (1_234_500, "1,2 M cr", "1.2 M cr"),
    ],
)
def test_all_three_credit_cells_use_ui_numbers_at_the_same_raw_thresholds(
    language: str, value: int, french: str, english: str
) -> None:
    system = _system(faction={"bounties": value, "trade": value, "exploration": value, "organic": 0})
    data = {"groups": [{"key": "faction", "systems": [system]}]}
    cells = present.activity_rows(data)[0]["cells"]
    assert cells[9:12] == [[_pick(language, french, english), value]] * 3
    assert share.credits_text(value) == french  # the public default stays French under UI English


@pytest.mark.parametrize(
    ("influence", "delta", "french", "english"),
    [
        (0, None, "0,0 %", "0.0%"),
        (0.45, 0.05, "45,0 % (+5,0 pt infl.)", "45.0% (+5.0 inf. pts)"),
        (0.45, -0.004, "45,0 % (-0,4 pt infl.)", "45.0% (-0.4 inf. pts)"),
        (0.45, -0.0005, "45,0 % (-0,1 pt infl.)", "45.0% (-0.1 inf. pts)"),
        (0.45, 0.0005, "45,0 % (+0,1 pt infl.)", "45.0% (+0.1 inf. pts)"),
        (-0.0, 0.00049, "-0,0 %", "-0.0%"),
    ],
)
def test_influence_cells_and_here_phrases_keep_their_different_signs_and_thresholds(
    language: str, influence: float, delta: float | None, french: str, english: str
) -> None:
    system = _system(faction_present=True, influence=influence, influence_delta=delta)
    data = {"groups": [{"key": "faction", "systems": [system]}]}
    cell = present.activity_rows(data)[0]["cells"][12]
    assert cell == [_pick(language, french, english), influence]
    here = _here(system)
    joined = "\n".join(present.here_summary(here)["lines"])
    detail = present.here_activity_html(here)
    if delta is not None and abs(delta) >= 0.0005:
        sign = "+" if delta > 0 else "−"
        number = f"{abs(float(delta)) * 100:.1f}"
        if language == "fr":
            number = number.replace(".", ",")
        unit = "pt infl." if language == "fr" else "inf. pts"
        assert f"{sign}{number} {unit}" in joined and f"{sign}{number} {unit}" in detail
    else:
        assert "pt infl." not in joined and "inf. pts" not in joined
    assert present.activity_rows({"groups": [{"key": "faction", "systems": [_system()]}]})[0]["cells"][12] == [
        "",
        -1.0,
    ]


@pytest.mark.parametrize(
    ("ratio", "status", "french", "english"),
    [
        (0.0009, "ok", "< 0,1 %", "< 0.1%"),
        (-0.0001, "ok", "-0,0 %", "-0.0%"),
        (0.042, "ok", "4,2 %", "4.2%"),
        (0.0995, "ok", "10,0 %", "10.0%"),
        (0.1, "ok", "10 %", "10%"),
        (1.0049, "over", "> 100 %", "> 100%"),
        (1.005, "over", "> 100 %", "> 100%"),
        (1.0051, "over", "101 %", "101%"),
        (1.2, "ok", "100 %", "100%"),
        (1.2, "over", "120 %", "120%"),
        (None, "over", "> 100 %", "> 100%"),
    ],
)
def test_share_cells_keep_variable_precision_clamp_status_and_raw_sort_keys(
    language: str, ratio: float | None, status: str, french: str, english: str
) -> None:
    system = {"share": {"reinforcement": _entry(share=ratio, status=status)}}
    before = copy.deepcopy(system)
    text, key, tip = track_view.share_cell(system)
    assert text.startswith(_pick(language, french, english))
    assert key == (10.0 if ratio is None else ratio)
    assert _pick(language, "estimation", "estimate") in tip
    assert system == before
    if ratio == 1.2 and status == "ok":
        assert "120" in track_view.share_totals({"share": system["share"]})[0]  # totals do not use the individual clamp


@pytest.mark.parametrize(
    ("status", "closed", "late", "french", "english"),
    [
        ("unmeasured", False, 0.0, "renforcement non relevé", "reinforcement not read"),
        ("pending", False, 0.49, "renforcement : après le dernier relevé", "reinforcement: after the last reading"),
        ("pending", False, 0.5, "renforcement : pas encore inscrit au relevé", "reinforcement: not in the reading yet"),
        ("pending", True, 5.0, "renforcement : aucun relevé après toi", "reinforcement: no reading after you"),
    ],
)
def test_pending_and_unknown_shares_keep_presence_and_closed_period_guards(
    language: str, status: str, closed: bool, late: float, french: str, english: str
) -> None:
    system = {"share": {"reinforcement": _entry(share=None, status=status, closed=closed, late_cp=late)}}
    assert track_view.share_cell(system)[:2] == [_pick(language, french, english), -1.0]
    assert track_view.share_cell({"share": {"reinforcement": _entry(merits=0)}}) == ["", -1.0, ""]
    assert track_view._you_line({"shares": None}, {}) == ""
    assert track_view._faction_line({"track": {"faction": "A"}}, {}) == ""


def test_share_details_here_and_the_gauge_receive_the_same_lang_without_changing_public_defaults(language: str) -> None:
    entry = _entry(cp=12_345, system_cp=100_000, share=0.12345)
    system = {"share": {"reinforcement": entry}}
    public = tracking.share_text(entry)
    before = copy.deepcopy(system)
    expected_number = _pick(language, "12\u202f345", "12,345")
    assert expected_number in track_view.share_cell(system)[2]
    assert expected_number in track_view.here_share_lines(system, "tick")[0]
    assert expected_number in track_view._you_line({"shares": system["share"]}, {"followed": "#123456"})
    assert expected_number in squad_qt.track_view_total(system["share"], "reinforcement")
    assert _pick(language, "2,6", "2.6") in track_view.share_estimates(system["share"])[0]
    work = {"bounties": 1_234_500}
    text = track_view._faction_line({"track": {"faction": "<A & B>", "faction_work": work}, "factions": []}, {})
    assert _pick(language, "1,2 M cr", "1.2 M cr") in text and "&lt;A &amp; B&gt;" in text
    assert tracking.share_text(entry) == public and "12\u202f345" in public
    assert system == before


@pytest.mark.parametrize("kind", ("reinforcement", "undermining", "acquisition"))
@pytest.mark.parametrize(
    "ratio,system_cp,closed,unmeasured",
    ((0.2, 1000, False, 5), (None, None, False, 0), (None, 1000, False, 0), (None, 1000, True, 0)),
)
def test_recap_totals_name_control_points_but_public_report_keeps_its_wording(
    language: str, kind: str, ratio: float | None, system_cp: int | None, closed: bool, unmeasured: int
) -> None:
    total = {
        "kind": kind,
        "merits": 200,
        "cp": 100,
        "share": ratio,
        "system_cp": system_cp,
        "closed": closed,
        "unmeasured_cp": unmeasured,
    }
    lang = i18n.lang(language)
    public = tracking.total_text(total, lang)
    displayed = track_view.share_totals({"share": {kind: total}})[0]
    assert displayed == public.replace(" pts", _pick(language, " PC", " CP"))
    assert html.unescape(squad_qt.track_view_total({kind: total}, kind)) == displayed
    assert " pts" in public and tracking.total_text(total, lang) == public


@pytest.mark.parametrize("status", ("ok", "over"))
@pytest.mark.parametrize("closed,pending,shown", ((False, 0.49, False), (False, 0.5, True), (True, 12, False)))
def test_recap_share_names_control_points_without_changing_public_wording(
    language: str, status: str, closed: bool, pending: float, shown: bool
) -> None:
    entry = _entry(status=status, closed=closed, pending_cp=pending)
    previous = tracking.part_text(entry)
    text, key, tip = track_view.share_cell({"share": {"reinforcement": entry}})
    unit = _pick(language, "PC", "CP")
    assert (f" {unit} " in text) is shown
    assert f" {unit})" in tip and _pick(language, "points de contrôle (PC)", "control points (CP)") in tip
    assert key == entry["share"]
    assert tracking.part_text(entry) == previous and " pts)" in previous


@pytest.mark.parametrize(
    ("rate", "decimal"),
    [(4.0, "4.0"), (2.6, "2.6"), (5.06, "5.06"), (-0.0, "-0.0"), (float("nan"), "nan"), (float("inf"), "inf")],
)
def test_the_note_and_estimates_preserve_one_or_two_decimals(language: str, rate: float, decimal: str) -> None:
    class Rules:
        squadron: dict[str, Any] = {}
        control = SimpleNamespace(counter_lag_minutes=60)
        verification = SimpleNamespace(assignment_min=10_000, assignment_max=50_000)

        def merits_per_cp(self, *_args: Any, **_kwargs: Any) -> float:
            return rate

    expected = decimal.replace(".", ",") if language == "fr" else decimal
    note = present.activity_note(Rules())  # type: ignore[arg-type]
    assert expected in note and "Emergency Defence" in note
    if rate:
        assert expected in track_view.share_estimates({"reinforcement": _entry(rate=rate, emergency_rate=None)})[0]
    else:
        assert track_view.share_estimates({"reinforcement": _entry(rate=rate, emergency_rate=None)}) == []
    assert _pick(language, "10\u202f000", "10,000") in note


@pytest.mark.parametrize(
    ("stamp", "offset", "french", "english"),
    [
        ("2026-12-31T23:47:00Z", 2, "01/01 01:47", "1 Jan 01:47"),
        ("2026-03-29T01:17:00Z", 2, "29/03 03:17", "29 Mar 03:17"),
        ("2026-10-25T01:37:00Z", 1, "25/10 02:37", "25 Oct 02:37"),
    ],
)
def test_local_dates_keep_the_instant_real_minutes_and_iso_key_without_global_timezone_changes(
    language: str, stamp: str, offset: int, french: str, english: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    zone = timezone(timedelta(hours=offset))

    def parse(value: str) -> SimpleNamespace:
        local = parse_timestamp(value).astimezone(zone)
        return SimpleNamespace(astimezone=lambda: local)

    monkeypatch.setattr(present, "parse_timestamp", parse)
    system = _system(last_at=stamp)
    data = {"groups": [{"key": "faction", "systems": [system]}]}
    assert present.activity_rows(data)[0]["cells"][13] == [_pick(language, french, english), stamp]
    assert _pick(language, french, english) in present.here_summary(_here(system))["last"]
    for absent in (None, "", 0, []):
        assert present._local_moment(absent) == ""
    assert present._local_moment("not a date") == ""


class Label:
    def __init__(self) -> None:
        self.value = ""

    def setText(self, text: str) -> None:
        self.value = text

    def text(self) -> str:
        return self.value


class Card:
    hint = "Fixed hint"

    def __init__(self) -> None:
        self.values: tuple[str, str, list[str]] | None = None
        self.tip = ""
        self.enabled = False

    def setEnabled(self, value: bool) -> None:
        self.enabled = value

    def show_values(self, title: str, value: str, lines: list[str]) -> None:
        self.values = title, value, lines

    def setToolTip(self, value: str) -> None:
        self.tip = value


def _page() -> SimpleNamespace:
    page = SimpleNamespace(
        period=lambda: "tick",
        info=Label(),
        card_merits=Card(),
        card_faction=Card(),
        card_targets=Card(),
        engine=SimpleNamespace(power="Arissa Lavigny-Duval", recap_generation=lambda: 0),
        data=None,
        report_data=None,
        filled=[],
        reports=[],
        invitations=[],
        origins=[],
        bgs_received=[],
        bgs_errors=[],
        invalidations=[],
        mission_discovery=SimpleNamespace(clear=lambda: None),
        justice_button=SimpleNamespace(setVisible=lambda value: None, setChecked=lambda value: None),
        justice_detail=SimpleNamespace(setPlainText=lambda value: None),
    )
    page.bgs = SimpleNamespace(
        receive=lambda *args, **kwargs: page.bgs_received.append((args, kwargs)),
        show_error=lambda error: page.bgs_errors.append(error),
    )
    page.invalidate_missions = lambda: page.invalidations.append(True)
    page._fill = lambda data: page.filled.append(data)
    page._show_report = lambda: page.reports.append(page.report_data)
    page._show_invitations = lambda *args: page.invitations.append(args)
    page._show_origins = lambda choices, generation: page.origins.append((choices, generation))
    return page


def _received(data: dict[str, Any]) -> dict[str, Any]:
    """A complete received empty BGS context, separate from the historical raw summary."""
    report_lang = i18n.lang("en")
    identity = {"generation": 0, "snapshot_id": 1}
    computed_at = "2026-09-29T12:07:00Z"
    bounds = {"schema_version": 1, "period": "tick", "start": data["start"], "end": data["end"]}
    context = {
        "schema_version": 1,
        "identity": identity,
        "computed_at": computed_at,
        "report_lang": report_lang,
        "signature": data["signature"],
    }
    bgs_snapshot = {
        **context,
        "facts": {
            **bounds,
            "events": [],
            "factions": [],
            "coverage": {
                "event_count": 0,
                "attributed_event_count": 0,
                "events_without_named_faction": 0,
                "unattributed_event_count": 0,
                "unlocated_event_count": 0,
                "unknown_amount_event_count": 0,
                "unknown_date_event_count": 0,
                "incomplete_event_count": 0,
                "unresolved_name_event_count": 0,
            },
        },
    }
    mission_snapshot = {
        **context,
        "facts": {
            **bounds,
            "missions": [],
            "factions": [],
            "coverage": {
                "completed_events": 0,
                "named_effect_events": 0,
                "events_without_named_effect": 0,
                "absent_effect_lists": 0,
                "invalid_effect_lists": 0,
                "invalid_effect_items": 0,
                "unnamed_effect_items": 0,
                "absent_influence_lists": 0,
                "invalid_influence_lists": 0,
                "invalid_influence_items": 0,
                "unknown_direction_entries": 0,
                "unknown_amount_entries": 0,
                "unlocated_entries": 0,
                "unresolved_system_names": 0,
                "unknown_date_events": 0,
            },
        },
    }
    bgs_factions.validate(bgs_snapshot)
    bgs_missions.overview(mission_snapshot, lang=report_lang)
    documents = {}
    for part, revision in (("powerplay", "a"), ("bgs", "b")):
        documents[part] = {
            "kind": "activity_" + part,
            "part": part,
            "configured": False,
            "report_lang": report_lang,
            "payload": {"embeds": [{"title": "Separate " + part + " channel report"}]},
            "computed_at": computed_at,
            "identity": identity,
            "route_revision": revision * 64,
        }
    return {
        "period": "tick",
        "activity": data,
        "computed_at": computed_at,
        "identity": identity,
        "bgs_factions": bgs_snapshot,
        "mission_factions": mission_snapshot,
        "personal_reports": documents,
    }


@pytest.mark.parametrize("up", (None, 0, 1, 2, 1234, BIG))
def test_real_recap_apply_uses_the_raw_faction_count_and_keeps_period_admission(
    language: str, up: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = i18n.Lang.ntr
    counts: list[int] = []

    def record(self: i18n.Lang, singular: str, plural: str, count: int) -> str:
        if singular == "+{0} cran d'influence":
            counts.append(count)
        return original(self, singular, plural, count)

    monkeypatch.setattr(i18n.Lang, "ntr", record)
    monkeypatch.setattr(
        squad_qt, "parse_timestamp", lambda value: SimpleNamespace(astimezone=lambda: parse_timestamp(value))
    )
    page = _page()
    data = _recap(up=up)
    before = copy.deepcopy(data)
    result = _received(data)
    report = result["personal_reports"]["bgs"]["payload"]
    # A partial legacy receipt is refused, never a route to the historical card branch.
    squad_qt.SquadPage.apply(page, {"period": "tick", "activity": data})
    assert page.invalidations == [True]
    assert page.data is None and page.report_data is None and page.filled == []
    squad_qt.SquadPage.apply(page, {**result, "period": "7d"})
    assert page.data is None and page.report_data is None and page.filled == [] and page.card_merits.values is None
    assert page.bgs_received == [] and page.invalidations == [True]
    assert page.origins == []
    squad_qt.SquadPage.apply(page, result)
    assert page.origins == [((), result["identity"]["generation"])]
    assert page.data is data and page.report_data is report and page.filled == [data] and page.reports == [report]
    context = result["personal_reports"]["bgs"]
    assert page.bgs_received == [
        (
            (
                data,
                result["computed_at"],
                context["report_lang"],
                result["mission_factions"],
                result["bgs_factions"],
                False,
            ),
            {"personal_context": context},
        )
    ]
    assert page.report_lang is context["report_lang"] and page.report_at == result["computed_at"]
    assert page.personal_reports is result["personal_reports"] and page.report_configured is False
    assert page.info.text().startswith(
        _pick(language, "du 24/09 07:00 au 29/09 12:00", "from 24 Sep 07:00 to 29 Sep 12:00")
    )
    assert page.info.text().endswith(_pick(language, "calculé à 12:07", "computed at 12:07"))
    assert page.card_faction.values == (
        "BGS",
        _pick(language, "0 faction", "0 factions"),
        [
            _pick(
                language,
                "Aucune action BGS relevée dans les journaux disponibles sur la période.",
                "No BGS actions recorded in the available journals for this period.",
            )
        ],
    )
    assert page.card_faction.enabled and counts == []
    assert page.data["totals"]["faction"]["influence_up"] is up
    expected = "None" if up is None else f"{up:,}"
    if language == "fr":
        expected = expected.replace(",", "\u202f")
    # This formatter still renders the real mission cells; the current BGS card ignores the old total.
    assert present._direct_count_text(up) == expected
    assert data == before
    admitted = page.data, page.report_data, page.card_faction.values
    error = RuntimeError("Synthetic failure")
    squad_qt.SquadPage.apply(page, error)
    assert page.bgs_errors == [error]
    assert (page.data, page.report_data, page.card_faction.values) == admitted
    assert page.filled == [data]


@pytest.mark.parametrize("up", ("1234.5", True, 1.5))
def test_faction_card_keeps_non_integer_empty_formats_and_plural_words(language: str, up: Any) -> None:
    page = _page()
    data = _recap(up=up)
    before = copy.deepcopy(data)
    squad_qt.SquadPage.apply(page, _received(data))
    assert page.card_faction.values is not None
    assert page.card_faction.values[1] == _pick(language, "0 faction", "0 factions")
    assert page.data["totals"]["faction"]["influence_up"] is up and data == before
    assert present._direct_count_text(up) == f"{up}"


def test_faction_card_formats_a_subclass_after_plural_selection_without_casting_it(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    log: list[str] = []

    class Step(int):
        def __bool__(self) -> bool:
            log.append("bool")
            return True

        def __format__(self, spec: str) -> str:
            log.append("format:" + spec)
            return "STEP"

        def __str__(self) -> str:
            raise AssertionError("The original placeholder used an empty format")

        def __int__(self) -> int:
            raise AssertionError("The raw count was not cast to int")

        def __float__(self) -> float:
            raise AssertionError("The raw count was not cast to float")

    original = i18n.Lang.ntr

    def record(self: i18n.Lang, singular: str, plural: str, count: int) -> str:
        if singular == "{0} faction":
            log.append("ntr:" + str(count))
        return original(self, singular, plural, count)

    monkeypatch.setattr(i18n.Lang, "ntr", record)
    page = _page()
    step = Step(1)
    data = _recap(up=step)
    squad_qt.SquadPage.apply(page, _received(data))
    assert page.card_faction.values[1] == _pick(language, "0 faction", "0 factions")
    assert page.data["totals"]["faction"]["influence_up"] is step and log == ["ntr:0"]
    assert present._direct_count_text(step) == "STEP"
    assert log == ["ntr:0", "format:"]


def test_the_real_table_fill_keeps_raw_keys_and_faction_filter_without_a_main_window(language: str) -> None:
    table = QTableWidget(0, len(present.activity_columns()))
    table.setHorizontalHeaderLabels(present.activity_columns())
    assert table.horizontalHeaderItem(6).text() == _pick(language, "≈ PC", "≈ CP")
    assert _pick(language, "points de contrôle", "control points") in present.activity_column_help(6)
    chip = QLabel()
    page = SimpleNamespace(
        table=table,
        data={"faction": "Faction"},
        faction_filter=True,
        filter_chip=chip,
        _pending_select=None,
        _apply_pending_select=lambda: None,
        _fit_columns=lambda: None,
    )
    page._apply_filter = MethodType(squad_qt.SquadPage._apply_filter, page)
    systems = [
        _system(name="Worked", faction={"missions": 1, "influence_up": 2}),
        _system(name="Idle", address=ADDRESS - 1),
    ]
    data = {"groups": [{"key": "faction", "systems": systems}]}
    before = json.dumps(data, sort_keys=True)
    try:
        squad_qt.SquadPage._fill(page, data)
        assert table.rowCount() == 2 and table.columnCount() == 14
        found = {table.item(row, 0).text(): row for row in range(2)}
        assert table.isRowHidden(found["Idle"]) and not table.isRowHidden(found["Worked"])
        item = table.item(found["Worked"], 0)
        assert item.data(Qt.ItemDataRole.UserRole) == str(ADDRESS)
        assert table.item(found["Worked"], 8).key == 2
        assert json.dumps(data, sort_keys=True) == before
        page.faction_filter = False
        page._apply_filter()
        assert all(not table.isRowHidden(row) for row in range(2))
    finally:
        table.close()
        chip.close()
        table.deleteLater()
        chip.deleteLater()


def test_recap_share_keeps_pending_points_readable_and_respects_manual_width(language: str) -> None:
    table = QTableWidget(0, len(present.activity_columns()))
    table.setHorizontalHeaderLabels(present.activity_columns())
    table.resize(944, 150)
    page = SimpleNamespace(
        table=table,
        data={},
        faction_filter=False,
        filter_chip=QLabel(),
        _pending_select=None,
        _apply_pending_select=lambda: None,
        _manual={},
        _fitting=False,
    )
    page._apply_filter = MethodType(squad_qt.SquadPage._apply_filter, page)
    page._fit_columns = MethodType(squad_qt.SquadPage._fit_columns, page)
    entry = _entry(share=0.2, pending_cp=500)
    data = {"groups": [{"key": "faction", "systems": [_system(share={"reinforcement": entry})]}]}
    try:
        table.show()
        squad_qt.SquadPage._fill(page, data)
        column = present.SHARE_COLUMN_INDEX
        assert table.columnWidth(column) >= table.sizeHintForColumn(column)
        assert table.horizontalScrollBar().maximum() > 0
        page._manual[column] = 90
        page._fit_columns()
        assert table.columnWidth(column) == 90
    finally:
        table.close()
        page.filter_chip.close()
        table.deleteLater()
        page.filter_chip.deleteLater()


def test_ui_projection_keeps_public_report_payloads_and_defaults_exact(language: str, settings: Any) -> None:
    from tests.test_contribution import _prepare, _summary

    conn = _prepare(settings)
    try:
        data = _summary(conn)
    finally:
        conn.close()
    before = json.dumps(data, ensure_ascii=False, sort_keys=True)
    public = share.activity_report(data, signature="CMDR Test", now=NOW, lang=share.FRENCH)
    present.activity_rows(data)
    assert _pick(language, " PC)", " CP)") in present.activity_card(data)[2][0]
    assert share.activity_report(data, signature="CMDR Test", now=NOW, lang=share.FRENCH) == public
    assert json.dumps(data, ensure_ascii=False, sort_keys=True) == before
    assert "Bilan" in public["embeds"][0]["title"]


@pytest.mark.parametrize("received", [False, True], ids=["open-pane", "receive-report"])
@pytest.mark.parametrize("close", [False, True], ids=["visible", "closed"])
def test_deferred_recap_sizing_belongs_to_its_live_window(monkeypatch, received, close):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QTextBrowser, QWidget
    from shiboken6 import isValid

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    page = squad_qt.SquadPage.__new__(squad_qt.SquadPage)
    QWidget.__init__(page, window)
    page.main = window
    page.report = QTextBrowser(page)
    page._building_report = page._report_chosen = True
    page._split_fitted = False
    page.personal_reports = {
        part: {"kind": kind, "report_lang": i18n.lang("en"), "payload": {}, "computed_at": NOW.isoformat()}
        for part, kind in share.PERSONAL_KINDS.items()
    }
    calls = []
    monkeypatch.setattr(page, "_fit_report_split", lambda: calls.append(isValid(page)))
    window.show()
    app.processEvents()
    try:
        if received:
            page._show_report()
        else:
            page.show_report_pane(True)
        if close:
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert calls == ([] if close else [True])
    finally:
        if isValid(window):
            window.deleteLater()
            QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
