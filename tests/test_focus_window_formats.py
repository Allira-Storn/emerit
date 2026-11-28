# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Focus UI formats preserve scalar protocols, decisions and canonical evidence."""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QStatusBar

from emerit import focus, i18n
from emerit.app import engine, focus_qt, ground_qt, markets_qt, present, qt, system_sheet
from emerit.storage import repo

BIG = 2**53 + 1
NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


@pytest.mark.parametrize("material", ["", "platinum"])
def test_res_confirmation_reports_the_recorded_overlap(language, material):
    bar = QStatusBar()
    ring, level, minerals = QComboBox(), QComboBox(), QComboBox()
    ring.addItem("Test Ring", "Test Ring")
    level.addItem("High", "high")
    minerals.addItem(material, material)
    saved, refreshes = [], []
    panel = SimpleNamespace(
        res_ring_box=ring,
        res_level_box=level,
        res_material_box=minerals,
        guide_address=14,
        guide_system_name="Test",
        _physical_guide_failed=False,
        main=SimpleNamespace(statusBar=lambda: bar),
        engine=SimpleNamespace(set_res_note=lambda *args: saved.append(args)),
        refresh_guide=lambda: refreshes.append(True),
    )
    system_sheet.SystemSheet.save_res_note(panel)
    expected = {
        ("fr", False): "RES enregistré. Recalcul demandé.",
        ("fr", True): "RES et hotspot enregistrés. Recoupement confirmé. Recalcul demandé.",
        ("en", False): "RES recorded. Recalculation requested.",
        ("en", True): "RES and hotspot recorded. The overlap is confirmed. Recalculation requested.",
    }
    assert bar.currentMessage() == expected[language, bool(material)]
    assert saved == [(14, "Test", "Test Ring", "high", material)]
    assert refreshes == [True]


@pytest.fixture(autouse=True)
def fixed_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    for module in (engine, qt, markets_qt, ground_qt):
        monkeypatch.setattr(module, "datetime", FixedDatetime)
    monkeypatch.setattr(markets_qt.MarketsPanel, "_now", lambda self: NOW)
    monkeypatch.setattr(system_sheet, "time", SimpleNamespace(monotonic=lambda: 1000.0))


def test_focus_proof_uses_the_display_language_across_midnight(language: str) -> None:
    window = {
        "start": "2026-09-23T23:58:00Z",
        "end": "2026-09-24T00:02:00Z",
        "gains": 1,
        "counter": 4762,
        "focused": 4762,
        "normal": 5797,
        "focused_rates": [6.16],
        "normal_rates": [5.06],
        "verdict": "exact_focused",
    }
    text = focus.window_text(window, i18n.interface())
    for expected in (
        ("23/09 23:58 → 24/09 00:02", "+4 762", "÷ 6,16", "÷ 5,06")
        if language == "fr"
        else ("23 Sep 23:58 → 24 Sep 00:02", "+4,762", "÷ 6.16", "÷ 5.06")
    ):
        assert expected in text


def _pick(language: str, french: str, english: str) -> str:
    return french if language == "fr" else english


@pytest.mark.parametrize(
    ("value", "french", "english"),
    (
        (0, "0", "0"),
        (-0.0, "0", "0"),
        (1.5, "2", "2"),
        (2.5, "2", "2"),
        (999.5, "1\u202f000", "1,000"),
        (1000.5, "1\u202f000", "1,000"),
        (-999.5, "-1\u202f000", "-1,000"),
        (BIG, "9\u202f007\u202f199\u202f254\u202f740\u202f992", "9,007,199,254,740,992"),
        (-BIG, "-9\u202f007\u202f199\u202f254\u202f740\u202f992", "-9,007,199,254,740,992"),
        (True, "1", "1"),
        ("1234.5", "1\u202f234", "1,234"),
    ),
)
def test_merits_keep_the_historical_float_round_int_boundary(
    language: str, value: Any, french: str, english: str
) -> None:
    # The archived post-H helper used this pipeline before its French grouping.
    old_integer = int(round(float(value)))
    assert focus_qt._num(value) == _pick(language, french, english)
    assert focus._num(value) == f"{old_integer:,}".replace(",", "\u202f")


@pytest.mark.parametrize(
    ("value", "error"),
    (
        (None, TypeError),
        ("not a number", ValueError),
        (float("nan"), ValueError),
        (float("inf"), OverflowError),
        (-float("inf"), OverflowError),
        (10**400, OverflowError),
    ),
)
def test_merits_refuse_before_reading_the_interface(
    language: str, value: Any, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> Any:
        pytest.fail("The interface must not be read after a refused integer conversion.")

    monkeypatch.setattr(i18n, "interface", forbidden)
    with pytest.raises(error):
        focus_qt._num(value)


@pytest.mark.parametrize("refuses", (False, True))
def test_merits_convert_a_foreign_scalar_once_and_never_format_it(
    language: str, refuses: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_interface = i18n.interface

    class Value:
        def __float__(self) -> float:
            calls.append("float")
            if refuses:
                raise LookupError("synthetic scalar refusal")
            return 1234.5

        def __format__(self, spec: str) -> str:
            pytest.fail("The original scalar must not enter a formatting slot.")

    def interface() -> Any:
        calls.append("UI")
        return real_interface()

    monkeypatch.setattr(i18n, "interface", interface)
    if refuses:
        with pytest.raises(LookupError, match="synthetic scalar refusal"):
            focus_qt._num(Value())
        assert calls == ["float"]
    else:
        assert focus_qt._num(Value()) == _pick(language, "1\u202f234", "1,234")
        assert calls == ["float", "UI"]


@pytest.mark.parametrize(
    ("value", "native"),
    (
        (0, "0%"),
        (-0.0, "-0%"),
        (0.245, "24%"),
        (0.255, "26%"),
        (True, "100%"),
        (Decimal("0.255"), "26%"),
        (float("nan"), "nan%"),
        (float("inf"), "inf%"),
        (-float("inf"), "-inf%"),
        (BIG, f"{BIG:.0%}"),
    ),
)
def test_bonus_uses_native_precision_and_signs(language: str, value: Any, native: str) -> None:
    assert focus_qt._percent(value) == (native.replace("%", " %") if language == "fr" else native)


def test_bonus_resolves_replace_before_ui_and_transmits_its_result(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    returned = object()

    class Text(str):
        def __getattribute__(self, name: str) -> Any:
            if name == "replace":
                calls.append("get:replace")
            return super().__getattribute__(name)

        def replace(self, old: str, new: str) -> Any:
            calls.append(("bound", old, new))
            return returned

    text = Text("foreign % and %")

    class Value:
        def __format__(self, spec: str) -> str:
            calls.append(("format", spec))
            return text

    class Display:
        @property
        def source(self) -> bool:
            calls.append("source")
            text.replace = lambda *args: pytest.fail("A later method must not replace the already bound method.")
            return language == "fr"

    def interface() -> Display:
        calls.append("UI")
        return Display()

    monkeypatch.setattr(i18n, "interface", interface)
    assert focus_qt._percent(Value()) is returned
    assert calls == [("format", ".0%"), "get:replace", "UI", "source", ("bound", "%", _pick(language, " %", "%"))]


@pytest.mark.parametrize("stage", ("format", "getter", "call", "noncallable"))
def test_bonus_refusals_keep_their_order_and_are_not_caught(
    language: str, stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Text(str):
        @property
        def replace(self) -> Any:
            calls.append("get:replace")
            if stage == "getter":
                raise LookupError("getter refused")
            if stage == "noncallable":
                return 7

            def bound(*args: Any) -> str:
                calls.append("call")
                raise LookupError("call refused")

            return bound

    class Value:
        def __format__(self, spec: str) -> str:
            calls.append("format")
            assert spec == ".0%"
            if stage == "format":
                raise LookupError("format refused")
            return Text("foreign %")

    def interface() -> Any:
        calls.append("UI")
        return SimpleNamespace(source=language == "fr")

    monkeypatch.setattr(i18n, "interface", interface)
    error = TypeError if stage == "noncallable" else LookupError
    with pytest.raises(error):
        focus_qt._percent(Value())
    assert (
        calls
        == {
            "format": ["format"],
            "getter": ["format", "get:replace"],
            "call": ["format", "get:replace", "UI", "call"],
            "noncallable": ["format", "get:replace", "UI"],
        }[stage]
    )


@pytest.mark.parametrize("value", (None, "0.25", object()))
def test_bonus_does_not_add_a_numeric_cast_or_a_none_sentinel(language: str, value: Any) -> None:
    with pytest.raises((TypeError, ValueError)):
        focus_qt._percent(value)


class Output:
    """Record a widget's public output methods without constructing a Qt surface."""

    def __init__(self) -> None:
        self.text = ""
        self.tip = ""
        self.visible = False
        self.checked = False

    def setText(self, value: str) -> None:  # noqa: N802 - Qt recorder API
        self.text = value

    def setToolTip(self, value: str) -> None:  # noqa: N802 - Qt recorder API
        self.tip = value

    def setVisible(self, value: bool) -> None:  # noqa: N802 - Qt recorder API
        self.visible = value

    def blockSignals(self, value: bool) -> None:  # noqa: N802 - Qt recorder API
        pass

    def setChecked(self, value: bool) -> None:  # noqa: N802 - Qt recorder API
        self.checked = value


def _recording_box(*, limit: int | None = 3) -> Any:
    return SimpleNamespace(
        limit=limit,
        today_tip="",
        _address=None,
        _expanded=False,
        _key=None,
        _decision_epoch=0,
        _decisions_suspended=False,
        rows=[],
        rows_box=SimpleNamespace(addWidget=lambda row: None, removeWidget=lambda row: None),
        fold=Output(),
        summary=Output(),
        rule=Output(),
        title=Output(),
        mark=Output(),
        intro=Output(),
        _restyle=lambda: None,
        _decide=lambda *args: None,
        setVisible=lambda value: None,
    )


def test_three_bonus_callers_retain_their_original_casts_and_templates(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    percent = _pick(language, "26 %", "26%")
    settings = SimpleNamespace(change_hour_confirmed=True, change_clock="07:00", day=lambda now: "2026-09-29")
    rules = SimpleNamespace(focus=settings, focus_bonus=lambda power, focused: Decimal("0.255"))
    expected_today = (
        i18n.interface().tr(focus_qt.TODAY_TIP).format(_pick(language, "29/09", "29 Sep"), "07:00", "", percent, "?")
    )
    monkeypatch.setattr(focus_qt, "focus_name", lambda power, translate: "?")
    assert focus_qt.today_tip(rules, NOW, None) == expected_today
    legend = SimpleNamespace(focus=Output(), holder=Output())
    focus_qt.SignLegend.set_power(legend, None, Decimal("0.255"))
    assert legend.holder.tip == i18n.interface().tr(focus_qt.LEGEND_FOCUS_TIP).format("?", percent)
    box = _recording_box(limit=0)
    data = {"address": BIG, "days": [], "bonus": "0.255"}
    before = copy.deepcopy(data)
    focus_qt.FocusDaysBox.show_days(box, data)
    help_text = i18n.interface().tr(focus.HELP_WORDS).format(percent, "?")
    assert [box.title.tip, box.mark.tip, box.intro.tip, box.rule.tip] == [help_text] * 4
    assert box.intro.text == i18n.interface().tr(focus.INTRO_WORDS).format(_pick(language, "26 %", "26%"))
    assert data == before and box.data is data


def test_foreign_bonus_result_reaches_the_original_outer_template_slot(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Returned:
        def __format__(self, spec: str) -> str:
            calls.append("outer:" + spec)
            return "outer literal"

    class Text(str):
        def replace(self, old: str, new: str) -> Any:
            calls.append("replace:" + new)
            return Returned()

    class Value:
        def __format__(self, spec: str) -> str:
            calls.append("inner:" + spec)
            return Text("inner literal")

    legend = SimpleNamespace(focus=Output(), holder=Output())
    focus_qt.SignLegend.set_power(legend, None, Value())
    assert "outer literal" in legend.holder.tip
    assert calls == ["inner:.0%", "replace:" + _pick(language, " %", "%"), "outer:"]


@pytest.mark.parametrize(("count", "limit"), ((0, 0), (1, 0), (1234, 0), (4, None)))
def test_fold_counter_preserves_both_len_calls_and_the_hidden_zero_text(
    language: str, count: int, limit: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []
    raw_len = len
    raw_tr = focus_qt.tr
    raw_integer = present.integer_text

    def length(value: Any) -> int:
        found = raw_len(value)
        calls.append(("len", found))
        return found

    def translate(words: str) -> str:
        if words in (focus_qt.FOLD_WORDS, focus_qt.FOLD_ONE_WORDS):
            calls.append(("tr", words))
        return raw_tr(words)

    def integer(value: int) -> str:
        calls.append(("integer", value))
        return raw_integer(value)

    monkeypatch.setattr(focus_qt, "len", length, raising=False)
    monkeypatch.setattr(focus_qt, "tr", translate)
    monkeypatch.setattr(present, "integer_text", integer)
    monkeypatch.setattr(focus_qt, "DayRow", lambda *args: SimpleNamespace())
    days = [{"day": (NOW - timedelta(days=index)).date().isoformat()} for index in range(count)]
    data = {"address": BIG, "days": days, "bonus": 0.25}
    before = copy.deepcopy(data)
    box = _recording_box(limit=limit)
    focus_qt.FocusDaysBox.show_days(box, data)
    hidden = count if limit == 0 else 0
    assert box.hidden_days == hidden and box.fold.visible is (hidden > 0)
    if hidden == 1:
        expected = raw_tr(focus_qt.FOLD_ONE_WORDS)
        assert calls == [("len", count), ("len", 0), ("tr", focus_qt.FOLD_ONE_WORDS)]
    else:
        expected = raw_tr(focus_qt.FOLD_WORDS).format(raw_integer(hidden))
        assert calls == [("len", count), ("len", count - hidden), ("tr", focus_qt.FOLD_WORDS), ("integer", hidden)]
    assert box.fold.text == focus_qt.FOLD_CLOSED.format(expected)
    assert box.fold.checked is False and data == before


def test_native_components_keep_gain_protocols_folds_decisions_and_evidence(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two languages each create only one FocusDaysBox and one SignLegend surface."""
    app = QApplication.instance()
    assert app is not None and app.font().family() == "Segoe UI"
    decisions: list[focus_qt.Decision] = []
    box = focus_qt.FocusDaysBox(lambda made: decisions.append(made) or False, limit=1)
    legend = focus_qt.SignLegend(None, 0.25)
    calls: list[Any] = []
    original_tr = focus_qt.tr
    original_integer = present.integer_text

    class Entry(dict[str, Any]):
        forbid_merits = False

        def get(self, key: str, default: Any = None) -> Any:
            if key in ("gains", "merits"):
                calls.append(("get", key))
                if key == "merits" and self.forbid_merits:
                    pytest.fail("No-gain rows must not read merits.")
            return super().get(key, default)

    def translate(words: str) -> str:
        if words in (focus_qt.GAINS_WORDS, focus_qt.MERITS_WORDS, focus_qt.GAIN_WORDS, focus_qt.NO_GAIN_WORDS):
            calls.append(("tr", words))
        return original_tr(words)

    def integer(value: int) -> str:
        calls.append(("integer", value))
        return original_integer(value)

    monkeypatch.setattr(focus_qt, "tr", translate)
    monkeypatch.setattr(present, "integer_text", integer)
    try:
        box.resize(700, 400)
        box.show()
        legend.show()
        for gains in (0, None, True, "1", 1.5, 2, -1, 1234, BIG):
            calls.clear()
            entry = Entry(day="2026-09-29", gains=gains, merits=1234.5)
            entry.forbid_merits = not int(gains or 0)
            data = {"address": BIG, "days": [entry], "bonus": 0.25, "change": "07:00"}
            before = copy.deepcopy(data)
            box.show_days(data)
            row = box.rows[0]
            count = int(gains or 0)
            assert calls[0] == ("get", "gains") and calls.count(("get", "gains")) == 1
            if count:
                words = (
                    original_tr(focus_qt.GAIN_WORDS)
                    if count == 1
                    else original_tr(focus_qt.GAINS_WORDS).format(original_integer(count))
                )
                expected = original_tr(focus_qt.MERITS_WORDS).format(original_integer(1234), words)
                assert row.done.text() == expected
                prefix = (
                    [("get", "gains"), ("tr", focus_qt.GAIN_WORDS)]
                    if count == 1
                    else [("get", "gains"), ("tr", focus_qt.GAINS_WORDS), ("integer", count)]
                )
                assert calls[: len(prefix) + 3] == prefix + [
                    ("tr", focus_qt.MERITS_WORDS),
                    ("get", "merits"),
                    ("integer", 1234),
                ]
            else:
                assert row.done.text() == original_tr(focus_qt.NO_GAIN_WORDS)
                assert calls[:2] == [("get", "gains"), ("tr", focus_qt.NO_GAIN_WORDS)]
                assert ("get", "merits") not in calls
            assert data == before and not decisions

        class Gains:
            def __bool__(self) -> bool:
                calls.append("gains:bool")
                return True

            def __int__(self) -> int:
                calls.append("gains:int")
                return BIG

        entry = Entry(day="2026-09-29", gains=Gains(), merits=0)
        calls.clear()
        box.show_days({"address": BIG, "days": [entry], "bonus": 0.25})
        assert calls[:6] == [
            ("get", "gains"),
            "gains:bool",
            "gains:int",
            ("tr", focus_qt.GAINS_WORDS),
            ("integer", BIG),
            ("tr", focus_qt.MERITS_WORDS),
        ]
        assert calls.count("gains:bool") == calls.count("gains:int") == 1
        assert original_integer(BIG) + " gains" in box.rows[0].done.text()

        class RefusedGains:
            def __bool__(self) -> bool:
                calls.append("refused:bool")
                return True

            def __int__(self) -> int:
                calls.append("refused:int")
                raise LookupError("synthetic gain refusal")

        data = {"address": BIG, "days": [Entry(day="2026-09-29", gains=RefusedGains())]}
        calls.clear()
        partial_before = set(app.topLevelWidgets())
        try:
            with pytest.raises(LookupError, match="synthetic gain refusal"):
                box.show_days(data)
            assert calls == [("get", "gains"), "refused:bool", "refused:int"]
            assert box.data is data and not box.rows and box._key is not None
        finally:
            for unfinished in set(app.topLevelWidgets()) - partial_before:
                unfinished.deleteLater()

        days = [{"day": (NOW - timedelta(days=i)).date().isoformat(), "gains": 0} for i in range(3)]
        data = {"address": BIG, "days": days, "bonus": 0.25}
        box.show_days(data)
        first = box.rows[0]
        box.show_days(copy.deepcopy(data))
        assert box.rows[0] is first and box.hidden_days == 2
        box.fold.setFocus()
        QTest.keyClick(box.fold, Qt.Key.Key_Space)
        assert box._expanded and len(box.rows) == 3
        QTest.keyClick(box.fold, Qt.Key.Key_Space)
        assert not box._expanded and len(box.rows) == 1
        box.show_days({**data, "address": BIG - 1})
        assert not box._expanded and box._address == BIG - 1

        proof = {"count": 1, "useful": 1, "exact_focused": 1, "verdict": focus.FOCUSED, "strength": focus.STRONG}
        entry = {
            "day": "2026-09-29",
            "gains": 2,
            "merits": 1234,
            "focused": False,
            "proposal": focus.FOCUSED,
            "verdict": focus.FOCUSED,
            "proof": proof,
        }
        data = {"address": BIG, "days": [entry], "bonus": 0.25}
        before = copy.deepcopy(data)
        box.show_days(data)
        box.rows[0].buttons[0].setFocus()
        QTest.keyClick(box.rows[0].buttons[0], Qt.Key.Key_Space)
        assert len(decisions) == 1 and decisions[0].origin == repo.FOCUS_CONFIRMED
        assert decisions[0].focused is True and decisions[0].evidence == focus.evidence(entry)
        assert not box.rows[0].check.isChecked() and all(button.isEnabled() for button in box.rows[0].buttons)
        QTest.mouseClick(box.rows[0].buttons[1], Qt.MouseButton.LeftButton)
        assert len(decisions) == 2 and decisions[-1].origin == repo.FOCUS_REFUSED
        assert decisions[-1].focused is False and decisions[-1].evidence == focus.evidence(entry)
        assert data == before and box.data is data
        assert legend.holder.toolTip() == original_tr(focus_qt.LEGEND_FOCUS_TIP).format(
            focus_qt.focus_name(None, original_tr), _pick(language, "25 %", "25%")
        )
        assert focus._num(BIG) == "9\u202f007\u202f199\u202f254\u202f740\u202f992"
    finally:
        for widget in (legend, box):
            widget.close()
            widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
