# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local UI quantities preserve raw identities, scalar protocols and callback order."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTabWidget, QToolButton, QVBoxLayout, QWidget

from emerit import i18n, strategy
from emerit.app import card_view, here_qt, nav_qt, present, qt, strategy_board
from emerit.powerplay import cycle_id

BIG = 2**53 + 1
NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)
STAMP = "2026-09-29T12:05:00Z"


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


@pytest.fixture
def widgets() -> Iterator[list[QWidget]]:
    made: list[QWidget] = []
    yield made
    for widget in reversed(made):
        widget.close()
        widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _pick(language: str, french: str, english: str) -> str:
    return french if language == "fr" else english


@pytest.mark.parametrize(
    ("value", "french", "english"),
    [
        (0, "0", "0"),
        (-0.0, "-0", "-0"),
        (-0.25, "-0", "-0"),
        (1.5, "2", "2"),
        (2.5, "2", "2"),
        (999.5, "1\u202f000", "1,000"),
        (-999.5, "-1\u202f000", "-1,000"),
        (1234, "1\u202f234", "1,234"),
        (BIG, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992"),
        (-BIG, "-9\u202f007\u202f199\u202f254\u202f740\u202f992", "-9,007,199,254,740,992"),
        (float("nan"), "nan", "nan"),
        (float("inf"), "inf", "inf"),
        (-float("inf"), "-inf", "-inf"),
        (True, "1", "1"),
    ],
)
def test_card_distance_uses_the_explicit_language_and_retains_native_f0(
    language: str, value: Any, french: str, english: str
) -> None:
    lang = i18n.interface()
    i18n.install("en" if language == "fr" else "fr")
    card = {"name": "<A & B>", "address": 2**63 - 1, "distance_ly": value, "metrics": []}
    lines = card_view.card_lines(card, stale_hours=24, lang=lang, code="fr")
    assert lines.distance == _pick(language, french + " al", english + " ly")
    assert lines.name == "<A & B>" and lines.placed == {}
    assert card["distance_ly"] is value and card["address"] == 2**63 - 1


@pytest.mark.parametrize("value", (None, "1234", Decimal("1234.5"), object()))
def test_card_distance_does_not_expand_its_accepted_types(language: str, value: Any) -> None:
    assert card_view.card_lines({"distance_ly": value}, stale_hours=24).distance == ""


@pytest.mark.parametrize("base", (int, float))
def test_card_subclass_keeps_the_original_format_and_translation_order(
    language: str, base: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Value(base):
        def __format__(self, spec: str) -> str:
            calls.append("format:" + spec)
            assert spec == ".0f"
            return "literal 1234,5"

    class Display:
        source = language == "fr"

        def tr(self, text: str) -> str:
            if text == card_view.DISTANCE_WORDS:
                calls.append("tr:distance")
            return i18n.interface().tr(text)

    assert card_view.card_lines({"distance_ly": Value(1234)}, stale_hours=24, lang=Display()).distance == _pick(
        language, "literal 1234,5 al", "literal 1234,5 ly"
    )
    assert calls == ["tr:distance", "format:.0f"]


def test_distance_subclass_refusal_is_not_caught(language: str) -> None:
    class Value(float):
        def __format__(self, spec: str) -> str:
            assert spec == ".0f"
            raise LookupError("synthetic format refusal")

    with pytest.raises(LookupError, match="synthetic format refusal"):
        card_view.card_lines({"distance_ly": Value(1)}, stale_hours=24)


def test_distance_ink_does_not_change_metrics_or_d269_private_and_public_projections(language: str) -> None:
    card = {
        "key": "power:raw",
        "address": 2**63 - 1,
        "name": "<A & B>",
        "section": "defend_now",
        "severity": "info",
        "distance_ly": 1234.5,
        "age_hours": 2.5,
        "headline": "Raw headline",
        "actions": ["Public instruction"],
        "private_actions": ["Private instruction"],
        "metrics": [
            strategy.Metric("reinforce", "Need", "1234 raw points"),
            strategy.Metric("effort", "Effort", "1.5 raw hours"),
        ],
        "raw": {"reinforce": 1234.5, "effort": 1.5},
        "reasons": [("other", "Raw reason")],
    }
    view = {"sections": [{"key": "defend_now", "cards": [card]}], "targets": [{"card": card["key"]}]}
    before = copy.deepcopy(view)
    public_before = strategy.without_personal_estimates(view, STAMP)
    ink = asdict(card_view.card_lines(card, stale_hours=24))
    without_distance = asdict(card_view.card_lines({**card, "distance_ly": None}, stale_hours=24))
    assert ink.pop("distance") == _pick(language, "1\u202f234 al", "1,234 ly")
    without_distance.pop("distance")
    assert ink == without_distance and ink["placed"] == {0: "effort", 1: "effort"}
    assert ink["action"] == "Private instruction"
    assert strategy.public_actions(card) == ["Public instruction"]
    assert strategy.local_actions(card) == ["Private instruction", "Public instruction"]
    assert strategy.without_personal_estimates(view, STAMP) == public_before
    assert view == before


def _nav(widgets: list[QWidget]) -> nav_qt.NavBar:
    tabs = QTabWidget()
    tabs.addTab(QWidget(), "strategy")
    bar = nav_qt.NavBar(tabs, ["strategy"])
    widgets.extend((tabs, bar))
    return bar


@pytest.mark.parametrize("value", (0, None, True, "0", -1234, BIG))
def test_nav_badge_preserves_truthiness_storage_and_exact_visible_counts(
    language: str, value: Any, widgets: list[QWidget]
) -> None:
    bar = _nav(widgets)
    title = present.screen("strategy")[0]
    bar.set_badge("strategy", value, "captured tip")
    if value:
        assert bar.badge("strategy") == int(value)
        number = {
            True: "1",
            "0": "0",
            -1234: _pick(language, "-1\u202f234", "-1,234"),
            BIG: _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
        }[value]
        assert bar.buttons["strategy"].text() == title + " •" + number
        assert bar.buttons["strategy"].toolTip().endswith("\ncaptured tip")
    else:
        assert bar.badge("strategy") is None and bar.buttons["strategy"].text() == title


@pytest.mark.parametrize("refuse_second", (False, True))
def test_nav_badge_keeps_two_distinct_casts_and_partial_state_after_refusal(
    language: str, refuse_second: bool, widgets: list[QWidget], monkeypatch: pytest.MonkeyPatch
) -> None:
    bar = _nav(widgets)
    calls: list[str] = []
    original_tr = nav_qt.tr

    def translate(text: str) -> str:
        if text == nav_qt.BADGE_WORDS:
            calls.append("tr:badge")
        return original_tr(text)

    class Count:
        index = 0

        def __bool__(self) -> bool:
            calls.append("bool")
            return True

        def __int__(self) -> int:
            self.index += 1
            calls.append(f"int:{self.index}")
            if self.index == 2 and refuse_second:
                raise ValueError("second cast")
            return 1234 if self.index == 1 else 5678

    monkeypatch.setattr(nav_qt, "tr", translate)
    before = bar.buttons["strategy"].text()
    if refuse_second:
        with pytest.raises(ValueError, match="second cast"):
            bar.set_badge("strategy", Count(), "tip")
        assert bar.buttons["strategy"].text() == before
    else:
        bar.set_badge("strategy", Count(), "tip")
        assert bar.buttons["strategy"].text().endswith(_pick(language, "•5\u202f678", "•5,678"))
    assert bar.badge("strategy") == 1234
    assert calls == ["bool", "int:1", "tr:badge", "int:2"]


def test_missing_nav_key_returns_before_any_count_protocol(language: str, widgets: list[QWidget]) -> None:
    class Count:
        def __bool__(self) -> bool:
            raise AssertionError("An unknown key must not inspect the count")

    bar = _nav(widgets)
    bar.set_badge("unknown", Count())
    assert bar.badge("unknown") is None


@pytest.mark.parametrize("first", (0, 1, 2, 1234, BIG))
def test_strategy_badge_uses_raw_first_length_for_plural_and_reads_the_second_after_clock(
    language: str, first: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    actual_lang = i18n.interface()

    class Cards:
        def __bool__(self) -> bool:
            return True

        def __len__(self) -> int:
            calls.append("len")
            return first if calls.count("len") == 1 else 7

    class Display:
        source = actual_lang.source

        def ntr(self, singular: str, plural: str, count: int) -> str:
            calls.append(("ntr", count))
            return actual_lang.ntr(singular, plural, count)

    def clock(stamp: str, *, local: bool = False) -> str:
        calls.append(("clock", stamp, local))
        return "14:05"

    received: list[tuple[Any, ...]] = []
    main = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: NOW),
        nav=SimpleNamespace(set_badge=lambda *args: received.append(args)),
    )
    view = {
        "cycle": {"cycle": cycle_id(NOW)},
        "sections": [{"key": "defend_now", "cards": Cards()}],
        "generated_at": STAMP,
    }
    monkeypatch.setattr(i18n, "interface", lambda: Display())
    monkeypatch.setattr(qt.strategy_qt, "_clock", clock)
    qt.MainWindow.show_strategy_badge(main, view)
    assert calls == ["len", ("ntr", first), ("clock", STAMP, True), "len"]
    number = {
        0: "0",
        1: "1",
        2: "2",
        1234: _pick(language, "1\u202f234", "1,234"),
        BIG: _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
    }[first]
    noun = ("système" if first <= 1 else "systèmes") if language == "fr" else ("system" if first == 1 else "systems")
    expected = _pick(
        language,
        f"{number} {noun} à défendre avant le tick (tableau de bord de 14:05)",
        f"{number} {noun} to defend before the tick (dashboard at 14:05)",
    )
    assert received == [("strategy", 7, expected)]


@pytest.mark.parametrize("view", (None, {}, {"cycle": {"cycle": -1}, "sections": []}))
def test_absent_or_stale_badge_never_formats_or_reads_cards(
    language: str, view: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    received: list[tuple[Any, ...]] = []
    main = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: NOW),
        strategy_page=SimpleNamespace(view=view),
        nav=SimpleNamespace(set_badge=lambda *args: received.append(args)),
    )
    monkeypatch.setattr(qt.strategy_qt, "_clock", lambda *_args, **_kwargs: pytest.fail("stale timestamp formatted"))
    qt.MainWindow.show_strategy_badge(main)
    assert received == [("strategy", None)]


@pytest.mark.parametrize("refuse_clock", (False, True))
def test_badge_clock_precedes_integer_formatting_and_its_refusal_prevents_it(
    language: str, refuse_clock: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    actual_integer = present.integer_text

    def clock(_stamp: str, *, local: bool) -> str:
        assert local
        calls.append("clock")
        if refuse_clock:
            raise ValueError("clock refusal")
        return "14:05"

    def integer(value: int) -> str:
        calls.append("integer")
        return actual_integer(value)

    main = SimpleNamespace(
        engine=SimpleNamespace(clock=lambda: NOW), nav=SimpleNamespace(set_badge=lambda *_args: calls.append("badge"))
    )
    view = {
        "cycle": {"cycle": cycle_id(NOW)},
        "sections": [{"key": "defend_now", "cards": [1, 2]}],
        "generated_at": STAMP,
    }
    monkeypatch.setattr(qt.strategy_qt, "_clock", clock)
    monkeypatch.setattr(present, "integer_text", integer)
    if refuse_clock:
        with pytest.raises(ValueError, match="clock refusal"):
            qt.MainWindow.show_strategy_badge(main, view)
        assert calls == ["clock"]
    else:
        qt.MainWindow.show_strategy_badge(main, view)
        assert calls == ["clock", "integer", "badge"]


@pytest.mark.parametrize(("count", "columns"), ((0, 1), (1, 1), (2, 1), (7, 2), (1234, 3)))
def test_board_formats_three_surfaces_but_keeps_slices_and_destinations(
    language: str, count: int, columns: int, widgets: list[QWidget]
) -> None:
    made: list[int] = []
    opened: list[str] = []

    def card(data: dict[str, Any]) -> QWidget:
        made.append(data["id"])
        return QLabel(str(data["id"]))

    board = strategy_board.Board("now", make_card=card, see_all=opened.append, title=lambda key: "Section " + key)
    widgets.append(board)
    board.resize({1: 600, 2: 1200, 3: 1800}[columns], 500)
    board.show()
    QApplication.processEvents()
    cards = [{"id": index, "severity": "info"} for index in range(count)]
    sections = [{"key": "defend_now", "cards": cards, "horizon": "tick"}]
    before = copy.deepcopy(sections)
    board.sections, board.columns = sections, columns
    board._show_index()
    board._show_boxes()
    board.show()
    QApplication.processEvents()
    number = _pick(language, "1\u202f234", "1,234") if count == 1234 else str(count)
    assert board.chips["defend_now"].text() == "Section defend_now " + number
    labels = [label.text() for label in board.section_boxes["defend_now"].findChildren(QLabel)]
    if count:
        noun = _pick(language, "système" if count == 1 else "systèmes", "system" if count == 1 else "systems")
        assert number + " " + noun in labels
    else:
        assert i18n.interface().tr(strategy_board.NOTHING_WORDS) in labels
    assert made == list(range(min(count, 2 * columns)))
    buttons = board.section_boxes["defend_now"].findChildren(QPushButton)
    assert bool(buttons) is (count > 2 * columns)
    if buttons:
        assert number in buttons[0].text()
        QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
        assert opened == ["defend_now"]
    QTest.keyClick(board.chips["defend_now"], Qt.Key.Key_Space)
    assert board.shown_section == "defend_now"
    assert sections == before


@pytest.mark.parametrize("count", (0, 1, 2, 1234))
def test_here_checklist_preserves_order_identity_and_raw_cardinal(
    language: str, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    points = [SimpleNamespace(display=f"check {index}") for index in range(count)]
    monkeypatch.setattr(present.checks, "points", lambda _candidate: points)
    candidate = {"system_name": "<A & B>", "status": "à vérifier", "system_address": 2**63 - 1}
    guide = {"candidate": candidate}
    before = copy.deepcopy(guide)
    header = present.here_header(guide, None, None)
    assert header["name"] == "<A & B>" and header["status"] == "à vérifier"
    if count:
        number = _pick(language, "1\u202f234", "1,234") if count == 1234 else str(count)
        assert header["chip"].endswith(f" : {number} " + ("point" if count == 1 else "points"))
        assert header["chip_tip"].splitlines()[1:] == [f"☐ check {index}" for index in range(count)]
    else:
        assert " : " not in header["chip"] and header["chip_tip"] == ""
    assert guide == before


@pytest.mark.parametrize("status", ("exclu", "vérifié", "non évalué"))
def test_other_here_statuses_do_not_request_a_checklist(
    language: str, status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(present.checks, "points", lambda _candidate: pytest.fail("checklist outside pending status"))
    header = present.here_header({"candidate": {"status": status, "system_name": "A"}}, None, None)
    assert header["status"] == status and " : " not in header["chip"]


@pytest.mark.parametrize("count", (0, 1, 1234, BIG, -BIG, None, True, "0012", 1.5))
def test_task_count_groups_only_native_ints(language: str, count: Any) -> None:
    if type(count) is int:
        expected = {
            0: "0",
            1: "1",
            1234: _pick(language, "1\u202f234", "1,234"),
            BIG: _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
            -BIG: _pick(language, "-9\u202f007\u202f199\u202f254\u202f740\u202f993", "-9,007,199,254,740,993"),
        }[count]
        assert here_qt._task_count_text(count) == expected
    else:
        assert here_qt._task_count_text(count) is count


def test_task_group_formats_title_before_count_and_keeps_the_empty_format_protocol(
    language: str, widgets: list[QWidget]
) -> None:
    calls: list[str] = []

    class Value(int):
        def __format__(self, spec: str) -> str:
            calls.append("format:count:" + spec)
            assert spec == ""
            return "custom count"

        def __str__(self) -> str:
            raise AssertionError("The group used format, not str")

    class Title:
        def __format__(self, spec: str) -> str:
            calls.append("format:title:" + spec)
            return "<A & B>"

    class Group(dict):
        def __getitem__(self, key: str) -> Any:
            if key in ("title", "count"):
                calls.append("get:" + key)
            return super().__getitem__(key)

    panel = here_qt.TaskList()
    widgets.append(panel)
    view = {"groups": [Group(key="todo", tasks=[], title=Title(), count=Value(1234))], "gaps": [], "empty": ""}
    panel.show_todo(view)
    assert panel.group_titles[0].text() == "<A & B> (custom count)"
    assert calls == ["get:title", "format:title:", "get:count", "format:count:"]
    label = panel.group_titles[0]
    panel.show_todo(view)
    assert panel.group_titles[0] is label and calls == ["get:title", "format:title:", "get:count", "format:count:"]


def test_task_gaps_waiting_and_typed_link_keep_their_context(language: str, widgets: list[QWidget]) -> None:
    received: list[dict[str, Any]] = []
    panel = here_qt.TaskList()
    panel.on_link = received.append
    widgets.append(panel)
    link = {"action": "open_ground", "system_address": 2**63 - 1, "body": "<A & B>", "text": "Open"}
    task = {"glyph": "☐", "label": "Task", "who": "Player", "link": link}
    panel.show_todo({"groups": [{"key": "todo", "title": "Tasks", "count": 1234, "tasks": [task]}], "gaps": []})
    assert panel.group_titles[0].text() == "Tasks (" + _pick(language, "1\u202f234", "1,234") + ")"
    panel.resize(500, 300)
    panel.show()
    panel.activateWindow()
    QApplication.processEvents()
    panel.rows[0]["widget"].setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()
    assert panel.rows[0]["widget"].hasFocus()
    QTest.keyClick(panel.rows[0]["widget"], Qt.Key.Key_Tab)
    QTest.keyClick(panel.rows[0]["widget"], Qt.Key.Key_Return)
    assert received == [link]
    panel._gap_count = 1234
    panel._show_gaps(True)
    assert _pick(language, "1\u202f234", "1,234") in panel.gaps_toggle.text()
    assert panel._gap_count == 1234 and not panel.gaps_body.isHidden()
    panel.show_waiting("Waiting")
    assert panel._gap_count == 0 and panel.gaps_body.isHidden() and panel.rows == []
    assert panel._task_links == {}


@pytest.mark.parametrize("count", (0, 1, 1234, BIG, True, "0012", 1.5))
def test_filter_label_keeps_raw_guard_and_empty_formats(language: str, count: Any, widgets: list[QWidget]) -> None:
    button = QToolButton()
    button.setCheckable(True)
    button.setChecked(True)
    widgets.append(button)
    main = SimpleNamespace(filters_button=button)
    qt.MainWindow._show_filters_count(main, count)
    if type(count) is int:
        number = {
            0: "0",
            1: "1",
            1234: _pick(language, "1\u202f234", "1,234"),
            BIG: _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
        }[count]
    else:
        number = f"{count}"
    assert (
        button.text()
        == (
            (_pick(language, "Filtres", "Filters") + f" ({number})") if count else _pick(language, "Filtres", "Filters")
        )
        + " ▴"
    )


def test_filters_keep_foreign_subclass_protocol_refusal_and_none_recalculation(
    language: str, widgets: list[QWidget], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Value(int):
        def __format__(self, spec: str) -> str:
            calls.append(spec)
            assert spec == ""
            return "literal"

    button = QToolButton()
    widgets.append(button)
    main = SimpleNamespace(filters_button=button, _ui_filter=lambda: "same filter", _mining=lambda: True)
    qt.MainWindow._show_filters_count(main, Value(3))
    assert "(literal)" in button.text() and calls == [""]
    monkeypatch.setattr(present, "filter_chips", lambda value, *, mining: [value, mining])
    qt.MainWindow._show_filters_count(main)
    assert "(2)" in button.text() and button.text().endswith(" ▾")

    class Refusal:
        def __format__(self, spec: str) -> str:
            assert spec == ""
            raise LookupError("empty format")

    before = button.text()
    with pytest.raises(LookupError, match="empty format"):
        qt.MainWindow._show_filters_count(main, Refusal())
    assert button.text() == before


@pytest.mark.parametrize("site", ("title", "gaps", "filters"))
@pytest.mark.parametrize("behavior", ("changed_text", "second_refusal", "first_refusal"))
def test_foreign_count_is_consumed_once_in_its_original_outer_slot(
    language: str, site: str, behavior: str, widgets: list[QWidget], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the pre-U caller protocol when a formatter returns a string subclass."""
    calls: list[str] = []

    class ReturnedText(str):
        def __format__(self, spec: str) -> str:
            calls.append("format:returned:" + spec)
            if behavior == "second_refusal":
                raise LookupError("returned text refusal")
            return "SECOND"

    class Count:
        def __format__(self, spec: str) -> str:
            calls.append("format:count:" + spec)
            assert spec == ""
            if behavior == "first_refusal":
                raise LookupError("original count refusal")
            return ReturnedText("FIRST")

        def __bool__(self) -> bool:
            calls.append("bool:count")
            return True

        def __gt__(self, other: Any) -> bool:
            calls.append("compare:" + str(other))
            assert other == 0
            return True

        def __str__(self) -> str:
            raise AssertionError("The original outer slot used empty format, not str")

    count = Count()
    if site == "title":

        class Title:
            def __format__(self, spec: str) -> str:
                calls.append("format:title:" + spec)
                return "<A & B>"

        class Group(dict):
            def __getitem__(self, key: str) -> Any:
                if key in ("title", "count"):
                    calls.append("get:" + key)
                return super().__getitem__(key)

        panel = here_qt.TaskList()
        widgets.append(panel)
        panel.show_todo({"groups": [{"key": "todo", "title": "INITIAL", "count": 1, "tasks": []}]})
        view = {"groups": [Group(key="todo", title=Title(), count=count, tasks=[])], "gaps": []}

        def action() -> None:
            panel.show_todo(view)

        expected_calls = ["get:title", "format:title:", "get:count", "format:count:"]
    elif site == "gaps":
        panel = here_qt.TaskList()
        widgets.append(panel)
        panel._gap_count = count
        panel.gaps_toggle.setText("INITIAL")
        panel.on_content = lambda: calls.append("content")
        translate, set_text = here_qt.tr, panel.gaps_toggle.setText

        def tr_gaps(text: str) -> str:
            calls.append("tr:gaps")
            return translate(text)

        def show_gaps_text(text: str) -> None:
            calls.append("set:text")
            set_text(text)

        monkeypatch.setattr(here_qt, "tr", tr_gaps)
        monkeypatch.setattr(panel.gaps_toggle, "setText", show_gaps_text)

        def action() -> None:
            panel._show_gaps(True)

        expected_calls = ["tr:gaps", "format:count:"]
    else:
        button = QToolButton()
        button.setCheckable(True)
        button.setChecked(True)
        button.setText("INITIAL")
        widgets.append(button)
        translate, is_checked, set_text = qt.tr, button.isChecked, button.setText

        def checked() -> bool:
            calls.append("checked")
            return is_checked()

        def tr_filters(text: str) -> str:
            calls.append("tr:filters")
            return translate(text)

        def show_filters_text(text: str) -> None:
            calls.append("set:text")
            set_text(text)

        monkeypatch.setattr(button, "isChecked", checked)
        monkeypatch.setattr(qt, "tr", tr_filters)
        monkeypatch.setattr(button, "setText", show_filters_text)
        owner = SimpleNamespace(filters_button=button)

        def action() -> None:
            qt.MainWindow._show_filters_count(owner, count)

        expected_calls = ["checked", "bool:count", "tr:filters", "format:count:"]
    if behavior == "first_refusal":
        with pytest.raises(LookupError, match="original count refusal"):
            action()
        if site == "title":
            assert panel.view is view and panel.group_titles == [] and panel.rows == []
        elif site == "gaps":
            assert panel.gaps_toggle.text() == "INITIAL" and panel.gaps_body.isHidden()
        else:
            assert button.text() == "INITIAL"
    else:
        action()
        if site == "title":
            assert [label.text() for label in panel.group_titles] == ["<A & B> (FIRST)"]
            assert panel.view is view and panel.rows == []
        elif site == "gaps":
            assert panel.gaps_toggle.text() == "▾ " + _pick(
                language,
                "Ce qui manque pour chiffrer ce système (FIRST)",
                "What is missing to price this system (FIRST)",
            )
            assert panel._gap_count is count and not panel.gaps_body.isHidden()
            expected_calls += ["set:text", "compare:0", "content"]
        else:
            assert button.text() == _pick(language, "Filtres (FIRST) ▴", "Filters (FIRST) ▴")
            expected_calls += ["set:text"]
    assert calls == expected_calls


@pytest.mark.parametrize("refuse", (False, True))
def test_distance_keeps_its_original_two_format_dispatches(language: str, refuse: bool) -> None:
    calls: list[str] = []

    class ReturnedText(str):
        def __format__(self, spec: str) -> str:
            calls.append("returned:" + spec)
            if refuse:
                raise LookupError("original distance returned-text refusal")
            return "SECOND"

    class Distance(int):
        def __format__(self, spec: str) -> str:
            calls.append("distance:" + spec)
            return ReturnedText("FIRST")

    if refuse:
        with pytest.raises(LookupError, match="original distance returned-text refusal"):
            card_view.card_lines({"distance_ly": Distance(1234)}, stale_hours=24)
    else:
        lines = card_view.card_lines({"distance_ly": Distance(1234)}, stale_hours=24)
        assert lines.distance == _pick(language, "SECOND al", "SECOND ly")
    assert calls == ["distance:.0f", "returned:"]


def test_page_controls_keep_raw_page_size_and_navigation_callbacks(
    language: str, widgets: list[QWidget], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Footer(QWidget):
        _build_rows_footer = qt.MainWindow._build_rows_footer
        _set_page_size_combo = qt.MainWindow._set_page_size_combo

        def __init__(self) -> None:
            super().__init__()
            self.row_limit = 25
            self.page_index = 1
            self.received: list[int] = []
            self.pages: list[int] = []
            self._build_rows_footer(QVBoxLayout(self))

        def set_row_limit(self, value: int) -> None:
            self.received.append(value)

        def set_candidate_page(self, value: int) -> None:
            self.pages.append(value)

    footer = Footer()
    widgets.append(footer)
    assert [footer.page_size_combo.itemData(i) for i in range(footer.page_size_combo.count())] == [25, 50, 100, 150]
    footer.page_size_combo.setCurrentIndex(footer.page_size_combo.findData(100))
    footer.previous_page_button.setEnabled(True)
    footer.next_page_button.setEnabled(True)
    QTest.mouseClick(footer.previous_page_button, Qt.MouseButton.LeftButton)
    QTest.mouseClick(footer.next_page_button, Qt.MouseButton.LeftButton)
    assert footer.received == [100] and footer.pages == [0, 2]
