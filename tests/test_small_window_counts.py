# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Small UI quantities preserve scalar protocols, raw plural counts and grouped row identities."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QHBoxLayout, QMessageBox, QWidget

from emerit import ground, guide, i18n
from emerit.app import engine, ground_qt, guide_qt, markets_qt, markets_view, qt, system_sheet

BIG = 2**53 + 1
NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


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


def _pick(language: str, french: str, english: str) -> str:
    return french if language == "fr" else english


class WidgetReceipt:
    """Record a small widget's observable state without allocating a window."""

    def __init__(self) -> None:
        self.value = ""
        self.tip = ""
        self.enabled = True
        self.calls: list[tuple[str, Any]] = []

    def setText(self, text: str) -> None:  # noqa: N802
        self.calls.append(("text", text))
        self.value = text

    def text(self) -> str:
        return self.value

    def setToolTip(self, tip: str) -> None:  # noqa: N802
        self.calls.append(("tip", tip))
        self.tip = tip

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        self.calls.append(("enabled", enabled))
        self.enabled = enabled

    def __getattr__(self, name: str) -> Any:
        return lambda *values: self.calls.append((name, values[0] if len(values) == 1 else values))


def _legacy_harvest(harvest: Any, *, drills: bool = True) -> str:
    # Exact scalar/getter pipeline from post-F ground_qt 860BABCC, before G.
    harvest = harvest or {}
    if not harvest.get("harvests"):
        return "-"
    ui = i18n.interface()
    count = int(harvest["harvests"])
    parts = [ui.ntr(*ground_qt.HARVEST_WORDS, count).format(count, harvest.get("tonnes") or 0)]
    working = int(harvest.get("drills") or 0)
    if drills and working:
        parts.append(ground_qt.drills_text(working))
    return " · ".join(parts)


@pytest.mark.parametrize(
    ("value", "french", "english"),
    (
        (0, "0", "0"),
        (-0.0, "-0,0", "-0.0"),
        (1234.5, "1\u202f234,5", "1,234.5"),
        (-1234.125, "-1\u202f234,125", "-1,234.125"),
        (BIG, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
        (-BIG, "-9\u202f007\u202f199\u202f254\u202f740\u202f993", "-9,007,199,254,740,993"),
        (1.25e50, "1,25e+50", "1.25e+50"),
        (float("nan"), "nan", "nan"),
        (float("inf"), "inf", "inf"),
        (-float("inf"), "-inf", "-inf"),
    ),
)
def test_native_tonnes_keep_fraction_precision_sign_and_large_integer(
    language: str, value: Any, french: str, english: str
) -> None:
    assert ground_qt._harvest_tonnes_text(value, i18n.interface()) == _pick(language, french, english)


@pytest.mark.parametrize("value", (None, -0.0, False, 0))
def test_harvest_keeps_its_existing_falsy_tonnes_guard(language: str, value: Any) -> None:
    payload = {"harvests": 1, "tonnes": value, "drills": 0}
    assert ground_qt.harvest_text(payload) == _legacy_harvest(payload)
    assert ground_qt.harvest_text(payload).endswith(" · 0 t")


@pytest.mark.parametrize("count", (0, 1, 2, 1234, BIG))
def test_harvest_uses_raw_cardinality_and_exact_grouping(language: str, count: int) -> None:
    payload = {"harvests": count, "tonnes": 1234.5, "drills": 2}
    result = ground_qt.harvest_text(payload)
    if not count:
        assert result == "-"
    else:
        number = _pick(
            language,
            str(count)
            if count < 1000
            else "1\u202f234"
            if count == 1234
            else "9\u202f007\u202f199\u202f254\u202f740\u202f993",
            str(count) if count < 1000 else "1,234" if count == 1234 else "9,007,199,254,740,993",
        )
        expected = (
            i18n.interface()
            .ntr(*ground_qt.HARVEST_WORDS, count)
            .format(number, _pick(language, "1\u202f234,5", "1,234.5"))
        )
        assert result == expected + " · " + ground_qt.drills_text(2)
    assert payload == {"harvests": count, "tonnes": 1234.5, "drills": 2}


@pytest.mark.parametrize("kind", ("bool", "integer subclass", "float subclass", "decimal", "text"))
def test_foreign_tonnes_are_returned_by_identity_and_keep_original_format(language: str, kind: str) -> None:
    class Integer(int):
        def __format__(self, spec: str) -> str:
            assert spec == ""
            return "integer subclass"

    class Floating(float):
        def __format__(self, spec: str) -> str:
            assert spec == ""
            return "float subclass"

    value = {
        "bool": True,
        "integer subclass": Integer(1234),
        "float subclass": Floating(1234.5),
        "decimal": Decimal("1234.500"),
        "text": "1.234,500",
    }[kind]
    assert ground_qt._harvest_tonnes_text(value, i18n.interface()) is value
    payload = {"harvests": 1, "tonnes": value, "drills": 0}
    assert ground_qt.harvest_text(payload) == _legacy_harvest(payload)


@pytest.mark.parametrize("refuses", (False, True))
def test_foreign_returned_str_never_receives_a_second_empty_format(language: str, refuses: bool) -> None:
    def run(call: Any) -> tuple[list[str], Any]:
        trace: list[str] = []

        class Returned(str):
            def __format__(self, spec: str) -> str:
                trace.append("second format")
                raise AssertionError("The historically returned string must not be formatted again.")

        class Foreign:
            def __bool__(self) -> bool:
                trace.append("bool")
                return True

            def __format__(self, spec: str) -> str:
                trace.append("format:" + spec)
                if refuses:
                    raise LookupError("original format refusal")
                return Returned("foreign <A & B>")

        try:
            result = call({"harvests": 1, "tonnes": Foreign(), "drills": 0})
        except LookupError as error:
            result = (type(error), str(error))
        return trace, result

    assert run(ground_qt.harvest_text) == run(_legacy_harvest)


@pytest.mark.parametrize("refuses_equality", (False, True))
def test_tonnes_type_identity_never_dispatches_a_foreign_metaclass_equality(
    language: str, refuses_equality: bool
) -> None:
    trace: list[str] = []

    class Metaclass(type):
        def __eq__(cls, other: Any) -> bool:
            trace.append("class equality")
            if refuses_equality:
                raise LookupError("class equality refusal")
            return other is int

    class Foreign(metaclass=Metaclass):
        def __bool__(self) -> bool:
            trace.append("bool")
            return True

        def __format__(self, spec: str) -> str:
            trace.append("format:" + spec)
            assert spec == ""
            return "foreign quantity"

    value = Foreign()
    assert ground_qt._harvest_tonnes_text(value, i18n.interface()) is value
    assert trace == []
    result = ground_qt.harvest_text({"harvests": 1, "tonnes": value, "drills": 0}, drills=False)
    assert result == i18n.interface().ntr(*ground_qt.HARVEST_WORDS, 1).format(1, "foreign quantity")
    assert trace == ["bool", "format:"]


@pytest.mark.parametrize("refusal", (None, "tonnes", "drills"))
def test_harvest_getters_and_working_conversion_keep_their_order_when_drills_are_hidden(
    language: str, refusal: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace: list[Any] = []
    real = i18n.interface()

    class UI:
        source = real.source

        def ntr(self, *args: Any) -> str:
            trace.append(("ntr", args[-1]))
            return real.ntr(*args)

    class Harvest(dict):
        def get(self, key: str, default: Any = None) -> Any:
            trace.append(("get", key))
            if key == refusal:
                raise LookupError(key)
            return super().get(key, default)

        def __getitem__(self, key: str) -> Any:
            trace.append(("item", key))
            return super().__getitem__(key)

    monkeypatch.setattr(i18n, "interface", lambda: UI())
    payload = Harvest(harvests=1, tonnes=2, drills="invalid" if refusal is None else 0)
    error = ValueError if refusal is None else LookupError
    with pytest.raises(error):
        ground_qt.harvest_text(payload, drills=False)
    assert trace[:4] == [("get", "harvests"), ("item", "harvests"), ("ntr", 1), ("get", "tonnes")]
    assert trace[-1] == ("get", "tonnes" if refusal == "tonnes" else "drills")


@pytest.mark.parametrize("count", (0, 1234, BIG))
def test_route_count_remains_distinct_from_step_ids_and_fold_state(language: str, count: int) -> None:
    class Steps:
        def __len__(self) -> int:
            return count

    button = WidgetReceipt()
    button.isChecked = lambda: True
    owner = SimpleNamespace(guide=SimpleNamespace(route=SimpleNamespace(steps=Steps())), route_toggle=button)
    ground_qt.GroundPanel._label_route_toggle(owner)
    number = {
        0: "0",
        1234: _pick(language, "1\u202f234", "1,234"),
        BIG: _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993"),
    }[count]
    assert button.value == "▾ " + _pick(language, "Itinéraire", "Route") + f" ({number})"


@pytest.mark.parametrize("dirty", (False, True))
def test_entry_count_preserves_deduplication_dirty_choice_and_feedback_order(language: str, dirty: bool) -> None:
    trace: list[str] = []
    owner = SimpleNamespace(
        _cache_commands_current=True,
        deposits=[ground.Deposit(f"ore{index}") for index in range(1234)],
        form_toggle=WidgetReceipt(),
        message=WidgetReceipt(),
        edit_button=WidgetReceipt(),
        new_deposit_button=WidgetReceipt(),
        new_button=WidgetReceipt(),
        body="Raw body",
        _typed_commodity=lambda: trace.append("typed") or "ore0",
        _form_dirty=lambda: trace.append("dirty") or dirty,
        _feedback=SimpleNamespace(for_context=lambda *_args: trace.append("feedback") or []),
        _form_key=lambda: "raw",
        _show_form_results=lambda: trace.append("results"),
        table=SimpleNamespace(currentRow=lambda: -1),
        _line=lambda _row: None,
        note_here_home=lambda: None,
    )
    ground_qt.GroundPanel._refresh_entry_actions(owner)
    assert trace == ["typed", "dirty", "feedback", "results"]
    assert _pick(language, "1\u202f234", "1,234") in owner.form_toggle.value
    assert (_pick(language, "non enregistrée", "unsaved") in owner.form_toggle.value) is dirty
    assert not owner.edit_button.enabled and not owner.new_deposit_button.enabled


@pytest.mark.parametrize("total", (0, 1234, BIG))
def test_summary_keeps_announced_noted_and_visited_counts_independent(
    language: str, total: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduled: list[Any] = []
    monkeypatch.setattr(ground_qt, "QTimer", SimpleNamespace(singleShot=lambda *args: scheduled.append(args)))
    raw_fragments: list[str] = []
    real_rich = ground_qt.rich

    def render(text: str) -> str:
        raw_fragments.append(text)
        return real_rich(text)

    monkeypatch.setattr(ground_qt, "rich", render)
    owner = SimpleNamespace(
        body="Body 1234",
        address=7,
        data={},
        _expanded_possible=set(),
        summary=WidgetReceipt(),
        rows=[
            {"spot": object(), "number": 17, "harvest": {"harvests": 1}},
            {"spot": object(), "number": 18, "harvest": {}},
        ],
        _body_info=lambda: {"locations": total},
        _show_read_state=lambda: None,
        _fit_summary_space=lambda: None,
    )
    ground_qt.GroundPanel._show_summary(owner)
    assert scheduled == [(0, owner, owner._fit_summary_space)]
    assert "Body 1234" in owner.summary.value
    assert _pick(language, "2 notés", "2 recorded") in owner.summary.value
    assert _pick(language, "1 visité", "1 visited") in owner.summary.value
    if total == 0:
        assert _pick(language, "emplacement", "location") not in owner.summary.value
    elif total == 1234:
        assert _pick(language, "1\u202f234 emplacements", "1,234 locations") in raw_fragments[0]
        assert _pick(language, "1\u00a0234 emplacements", "1,234 locations") in owner.summary.value
    else:
        assert (
            _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993")
            in raw_fragments[0]
        )
        assert (
            _pick(language, "9\u00a0007\u00a0199\u00a0254\u00a0740\u00a0993", "9,007,199,254,740,993")
            in owner.summary.value
        )


class ChangingLength:
    def __init__(self, values: list[Any], trace: list[Any]) -> None:
        self.values, self.trace = iter(values), trace

    def __bool__(self) -> bool:
        self.trace.append("bool")
        return True

    def __len__(self) -> int:
        value = next(self.values)
        self.trace.append(("len", value))
        if isinstance(value, Exception):
            raise value
        return value


@pytest.mark.parametrize("refusal", (0, 1, 2, 3))
def test_add_many_keeps_effective_additions_and_all_three_length_calls(
    language: str, refusal: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace: list[Any] = []
    counts: list[Any] = [1, 1234, 7]
    if refusal:
        counts[refusal - 1] = LookupError("len refusal")
    added = ChangingLength(counts, trace)
    messages: list[str] = []
    real = i18n.interface()

    class UI:
        source = real.source

        def ntr(self, *args: Any) -> str:
            trace.append(("ntr", args[-1]))
            return real.ntr(*args)

    monkeypatch.setattr(i18n, "interface", lambda: UI())
    owner = SimpleNamespace(
        engine=SimpleNamespace(add_steps=lambda targets: trace.append(("add", targets)) or added),
        _say=lambda text: trace.append("say") or messages.append(text),
    )
    if refusal:
        with pytest.raises(LookupError):
            guide_qt.GuideActions.add_many(owner, ["raw target"])
    else:
        assert guide_qt.GuideActions.add_many(owner, ["raw target"]) == 7
    assert trace[:3] == [("add", ["raw target"]), "bool", ("len", counts[0])]
    if refusal != 1:
        assert trace[3:5] == [("ntr", 1), ("len", counts[1])]
    assert len(messages) == (1 if refusal in (0, 3) else 0)
    if messages:
        assert _pick(language, "1\u202f234 emplacement ajouté", "1,234 location added") in messages[0]
        assert trace[-2:] == ["say", ("len", counts[2])]


@pytest.mark.parametrize("empty", ("targets", "added"))
def test_add_many_retains_empty_branches_and_returns_the_actual_added_count(language: str, empty: str) -> None:
    owner = SimpleNamespace(
        engine=SimpleNamespace(add_steps=lambda _targets: []), _say=lambda text: messages.append(text)
    )
    messages: list[str] = []
    assert guide_qt.GuideActions.add_many(owner, [] if empty == "targets" else [object()]) == 0
    assert messages == [guide_qt.tr(guide_qt.NO_SPOT_WORDS if empty == "targets" else guide_qt.NONE_ADDED_WORDS)]


@pytest.mark.parametrize("answer", ("yes", "no", "closed", "zero"))
def test_clear_preserves_raw_question_count_default_no_and_write_boundary(
    language: str, answer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    class Question(QMessageBox):
        @staticmethod
        def question(*args: Any) -> Any:
            calls.append(args)
            return {
                "yes": QMessageBox.StandardButton.Yes,
                "no": QMessageBox.StandardButton.No,
                "closed": QMessageBox.StandardButton.NoButton,
            }[answer]

    monkeypatch.setattr(guide_qt, "QMessageBox", Question)
    count = 0 if answer == "zero" else 1234
    owner = SimpleNamespace(
        route=SimpleNamespace(steps=range(count)),
        main=object(),
        engine=SimpleNamespace(clear_route=lambda: calls.append("clear")),
    )
    assert guide_qt.GuideActions.clear(owner) is (answer == "yes")
    if count:
        question = calls[0]
        assert question[0] is owner.main
        assert _pick(language, "1\u202f234 étapes", "1,234 steps") in question[2]
        assert question[3] == QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        assert question[4] == QMessageBox.StandardButton.No
    assert ("clear" in calls) is (answer == "yes")


def _legacy_carriers(owner: Any, count: Any) -> None:
    # Exact effect/protocol order from post-F markets_qt B5DBB5FA.
    owner.carriers_box.setText(markets_qt.tr(markets_qt.CARRIERS_WORDS).format(count))
    owner.carriers_box.setEnabled(count > 0)
    owner.carriers_box.setToolTip(
        markets_qt.tr(markets_qt.CARRIERS_TIP) if count else markets_qt.tr(markets_qt.CARRIERS_NONE_TIP)
    )


@pytest.mark.parametrize("refusal", ("none", "format", "compare", "bool"))
def test_carrier_foreign_protocol_and_partial_widget_state_match_the_old_caller(language: str, refusal: str) -> None:
    def run(call: Any) -> tuple[Any, Any, Any]:
        trace: list[str] = []

        class Returned(str):
            def __format__(self, spec: str) -> str:
                raise AssertionError("No second format is allowed.")

        class Foreign:
            def __format__(self, spec: str) -> str:
                trace.append("format:" + spec)
                if refusal == "format":
                    raise LookupError("format")
                return Returned("raw 1234.5")

            def __gt__(self, other: Any) -> bool:
                trace.append("compare")
                assert other == 0
                if refusal == "compare":
                    raise LookupError("compare")
                return True

            def __bool__(self) -> bool:
                trace.append("bool")
                if refusal == "bool":
                    raise LookupError("bool")
                return True

        widget = WidgetReceipt()
        try:
            call(SimpleNamespace(carriers_box=widget), Foreign())
            error = None
        except LookupError as exc:
            error = str(exc)
        return trace, widget.calls, error

    assert run(markets_qt.MarketsPanel._sync_carriers) == run(_legacy_carriers)


@pytest.mark.parametrize("count", (0, 1234, BIG, True, 1234.5))
def test_carrier_native_integer_is_grouped_without_changing_enabled_or_truthiness(language: str, count: Any) -> None:
    widget = WidgetReceipt()
    markets_qt.MarketsPanel._sync_carriers(SimpleNamespace(carriers_box=widget), count)
    if type(count) is int and count == 1234:
        assert _pick(language, "1\u202f234", "1,234") in widget.value
    elif type(count) is int and count == BIG:
        assert _pick(language, "740\u202f993", "740,993") in widget.value
    else:
        assert f"({count})" in widget.value
    assert widget.enabled == (count > 0)
    assert [name for name, _value in widget.calls] == ["text", "enabled", "tip"]


def _cell_owner() -> Any:
    owner = SimpleNamespace(
        _radius=None,
        _rigs=None,
        unfolded=set(),
        engine=SimpleNamespace(clock=lambda: NOW),
        line_target=lambda _line: None,
    )
    owner._group_key = lambda shown, column: ground_qt.GroundPanel._group_key(owner, shown, column)
    return owner


def _entry(count: int, key: str = "parent") -> dict[str, Any]:
    return {
        "key": key,
        "number": 17,
        "deposits": [ground.Deposit("iridium")],
        "children": [
            {
                "kind": ground.SCANNER,
                "commodity": "iridium",
                "letter": str(index),
                "note": "Raw note 1234",
                "state": "exhausted" if index == 0 else "seen",
            }
            for index in range(count)
        ],
    }


@pytest.mark.parametrize("count", (0, 1, 2, 110, 1000))
def test_ore_display_groups_the_suffix_but_keeps_the_exact_legacy_sort_key(language: str, count: int) -> None:
    entry = _entry(count)
    result = ground_qt.GroundPanel._cells(_cell_owner(), entry, None, 0, None, False, guide.Route())
    base = ground_qt.deposits_text([ground.Deposit("iridium")])
    old = (
        base if count < 2 else base + " · " + i18n.interface().ntr(*ground_qt.DEPOSITS_COUNT_WORDS, count).format(count)
    )
    assert result["cells"][ground_qt.DEPOSITS_COLUMN][1] == old.casefold()
    assert result["cells"][ground_qt.NUMBER_COLUMN][1] == 17
    assert result["cells"][ground_qt.NOTE_COLUMN] == ("", None)
    if count == 1000:
        assert (
            _pick(language, "1\u202f000 gisements", "1,000 deposits") in result["cells"][ground_qt.DEPOSITS_COLUMN][0]
        )
    else:
        assert result["cells"][ground_qt.DEPOSITS_COLUMN][0] == old


def test_full_parent_child_groups_keep_the_old_110_1000_order_in_both_directions(language: str) -> None:
    owner = _cell_owner()
    groups = []
    for count in (110, 1000):
        entry = _entry(count, str(count))
        parent = ground_qt.GroundPanel._cells(owner, entry, None, 0, None, False, guide.Route())
        children = [
            ground_qt.GroundPanel._cells(owner, entry, child, index, None, False, guide.Route())
            for index, child in enumerate(entry["children"])
        ]
        groups.append([parent, *children])
        assert children[0]["cells"][ground_qt.NOTE_COLUMN] == ("Raw note 1234", None)
    for order, expected in ((Qt.SortOrder.AscendingOrder, [1001, 111]), (Qt.SortOrder.DescendingOrder, [111, 1001])):
        owner._sort = (ground_qt.DEPOSITS_COLUMN, order)
        arranged = ground_qt.GroundPanel._sorted(owner, groups)
        assert [len(group) for group in arranged] == expected
        assert all(group is groups[0] or group is groups[1] for group in arranged)
        expected_groups = (groups[1], groups[0]) if order == Qt.SortOrder.AscendingOrder else groups
        assert [id(child) for group in arranged for child in group[1:]] == [
            id(child) for group in expected_groups for child in group[1:]
        ]


def test_ore_count_captures_and_multiple_minerals_keep_the_original_parent_and_child_composition(language: str) -> None:
    entry = {
        "key": "parent",
        "number": 17,
        "deposits": [ground.Deposit("Custom 1000")],
        "children": [
            {"kind": ground.SCANNER, "commodity": "iridium", "letter": "A", "state": "exhausted"},
            {"kind": ground.HARVEST, "letter": "B", "harvest": {"commodities": [("gold", 1), ("iridium", 2)]}},
            {"kind": ground.CAPTURE},
            {"kind": ground.MATCHED_CAPTURE, "association": {"letter": "A", "commodity": "iridium"}},
        ],
    }
    owner = _cell_owner()
    gathered, count = ground_qt.children_deposits(entry)
    assert count == 2 and [deposit.commodity for deposit in gathered] == ["iridium", "gold"]
    result = ground_qt.GroundPanel._cells(owner, entry, None, 0, None, False, guide.Route())
    expected = ground_qt.deposits_text(ground_qt.merged_deposits(entry["deposits"], gathered))
    expected += " · " + i18n.interface().ntr(*ground_qt.DEPOSITS_COUNT_WORDS, 2).format(2)
    assert result["cells"][ground_qt.DEPOSITS_COLUMN] == (expected, expected.casefold())
    for child in entry["children"]:
        shown = ground_qt.GroundPanel._cells(owner, entry, child, 0, None, False, guide.Route())
        assert shown["cells"][ground_qt.DEPOSITS_COLUMN] == (
            ground_qt.deposit_text(child),
            ground_qt.deposit_text(child).casefold(),
        )


def test_big_ore_count_uses_one_traversal_and_formats_the_old_key_before_the_display(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace: list[Any] = []
    real = i18n.interface()
    original_deposits, original_merged = ground_qt.deposits_text, ground_qt.merged_deposits

    class Template:
        def format(self, value: Any) -> str:
            trace.append(("format", value))
            return real.ntr(*ground_qt.DEPOSITS_COUNT_WORDS, BIG).format(value)

    class UI:
        source = real.source

        def ntr(self, *args: Any) -> Any:
            trace.append(("ntr", args[-1]))
            assert args[-1] == BIG
            return Template()

    monkeypatch.setattr(i18n, "interface", lambda: trace.append("ui") or UI())
    monkeypatch.setattr(
        ground_qt, "children_deposits", lambda entry: trace.append("children") or ([ground.Deposit("iridium")], BIG)
    )
    monkeypatch.setattr(
        ground_qt, "deposits_text", lambda deposits: trace.append("deposits") or original_deposits(deposits)
    )
    monkeypatch.setattr(
        ground_qt, "merged_deposits", lambda noted, gathered: trace.append("merge") or original_merged(noted, gathered)
    )
    result = ground_qt.GroundPanel._cells(_cell_owner(), _entry(2), None, 0, None, False, guide.Route())
    number = _pick(language, "9\u202f007\u202f199\u202f254\u202f740\u202f993", "9,007,199,254,740,993")
    assert trace == [
        "deposits",
        "children",
        "merge",
        "deposits",
        "ui",
        ("ntr", BIG),
        ("format", BIG),
        ("format", number),
    ]
    text, key = result["cells"][ground_qt.DEPOSITS_COLUMN]
    assert number in text and str(BIG) in key


@pytest.mark.parametrize("kind", ("capture", "proposed"))
def test_capture_and_proposed_rows_do_not_gain_a_visible_deposit_suffix(language: str, kind: str) -> None:
    entry = {"key": "parent", "number": 17, "deposits": [], "children": [{"kind": ground.CAPTURE}]}
    if kind == "proposed":
        entry["proposed"] = True
    result = ground_qt.GroundPanel._cells(_cell_owner(), entry, None, 0, None, False, guide.Route())
    expected = ("-", "-") if kind == "capture" else ("", None)
    assert result["cells"][ground_qt.DEPOSITS_COLUMN] == expected


def test_fold_and_silent_keep_separate_raw_plural_and_display_lengths(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace: list[Any] = []
    silent = ["Full <station & name>"]
    folded_counts, silent_counts = iter((1, 1234)), iter((1, 1234))
    choices: list[Any] = []

    class SignalReceipt:
        def __init__(self) -> None:
            self.slots: list[Any] = []

        def connect(self, slot: Any) -> None:
            self.slots.append(slot)

    class LabelReceipt(WidgetReceipt):
        def __init__(self, text: str = "") -> None:
            super().__init__()
            self.value = text
            self.clicked = SignalReceipt()
            self.props: dict[str, Any] = {}

        def setProperty(self, key: str, value: Any) -> None:  # noqa: N802
            self.props[key] = value

        def property(self, key: str) -> Any:
            return self.props.get(key)

        def toolTip(self) -> str:  # noqa: N802
            return self.tip

    def length(value: Any) -> int:
        if value is silent:
            result = next(silent_counts)
            trace.append(("silent", result))
            return result
        if isinstance(value, list) and value and value[0] == {"old marker": True}:
            result = next(folded_counts)
            trace.append(("folded", result))
            return result
        return len(value)

    real_ntr = markets_qt.ntr

    def plural(*args: Any) -> str:
        trace.append(("ntr", args[-1]))
        return real_ntr(*args)

    groups = {"fresh": [], "old": [{"old marker": True}], "other": [], "carriers": []}
    monkeypatch.setattr(markets_qt, "len", length, raising=False)
    monkeypatch.setattr(markets_qt, "ntr", plural)
    monkeypatch.setattr(markets_qt, "QLabel", LabelReceipt)
    monkeypatch.setattr(markets_qt, "QToolButton", LabelReceipt)

    def chips_for_unknown_pad(*_args: Any, **kwargs: Any) -> Any:
        assert kwargs["required_pad"] is None
        return groups

    monkeypatch.setattr(markets_view, "chips", chips_for_unknown_pad)
    owner = SimpleNamespace(
        _cache_commands_current=True,
        _effective_pad=lambda: None,
        _local_pad=lambda: None,
        data={"markets": [], "silent": silent},
        address=2,
        excluded=frozenset({2**60 + 1}),
        _now=lambda: NOW,
        carriers=False,
        old_open=False,
        _station_context=None,
        _head_signature=None,
        _chips=[],
        _selection_ui=SimpleNamespace(feedback={}, calculation_errors={}),
        head=WidgetReceipt(),
        head_holder=WidgetReceipt(),
        side="sell",
        side_buttons={},
        _sync_carriers=lambda _count: None,
        _clear_head=lambda: None,
        _chip=lambda _chip: pytest.fail("Folded chips stay hidden."),
        toggle_old=lambda: None,
        _set_excluded=lambda selected: choices.append(selected),
        restore_all=lambda: markets_qt.MarketsPanel.restore_all(owner),
    )
    markets_qt.MarketsPanel._show_head(owner)
    assert trace[:6] == [("folded", 1), ("ntr", 1), ("folded", 1234), ("silent", 1), ("ntr", 1), ("silent", 1234)]
    assert owner.old_toggle.value == _pick(language, "▸ 1\u202f234 autre", "▸ 1,234 other")
    quiet = next(widget for widget in owner._chips if widget.tip == silent[0])
    assert quiet.value == _pick(language, "1\u202f234 station sans relevé", "1,234 station with no reading")
    owner.restore_button.clicked.slots[0]()
    assert choices == [frozenset()] and owner.excluded == frozenset({2**60 + 1})


def test_native_market_head_counts_keep_callbacks_excluded_ids_and_full_silent_names(
    language: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exactly one small host per language; no engine, database or MainWindow is created.
    host = QWidget()
    layout = QHBoxLayout(host)
    carrier_box = QCheckBox(host)
    groups = {"fresh": [], "old": [{} for _ in range(1000)], "other": [], "carriers": [{} for _ in range(1234)]}
    markets = [SimpleNamespace(market_id=index) for index in range(2234)]
    silent = [f"Station <{index} & name>" for index in range(1234)]
    calls: list[str] = []
    owner = SimpleNamespace(
        _cache_commands_current=True,
        _effective_pad=lambda: None,
        _local_pad=lambda: None,
        data={"markets": markets, "silent": silent},
        address=2,
        excluded=frozenset(range(5000, 6234)),
        _now=lambda: NOW,
        carriers=False,
        old_open=False,
        _station_context=None,
        _head_signature=None,
        _chips=[],
        _selection_ui=SimpleNamespace(feedback={}, calculation_errors={}),
        head=layout,
        head_holder=host,
        side="sell",
        side_buttons={},
        carriers_box=carrier_box,
        _sync_carriers=lambda count: markets_qt.MarketsPanel._sync_carriers(owner, count),
        _clear_head=lambda: None,
        _chip=lambda _chip: pytest.fail("Hidden groups must not allocate chips."),
        toggle_old=lambda: calls.append("old"),
        restore_all=lambda: calls.append("restore"),
    )

    def chips_for_unknown_pad(*_args: Any, **kwargs: Any) -> Any:
        assert kwargs["required_pad"] is None
        return groups

    monkeypatch.setattr(markets_view, "chips", chips_for_unknown_pad)
    try:
        markets_qt.MarketsPanel._show_head(owner)
        host.show()
        QApplication.processEvents()
        assert _pick(language, "1\u202f234", "1,234") in carrier_box.text()
        assert _pick(language, "1\u202f000", "1,000") in owner.old_toggle.text()
        assert _pick(language, "1\u202f234", "1,234") in owner.restore_button.text()
        assert _pick(language, "1\u202f234", "1,234") in owner.restore_button.toolTip()
        quiet = next(widget for widget in owner._chips if widget.toolTip() == "\n".join(silent))
        assert _pick(language, "1\u202f234", "1,234") in quiet.text()
        hidden = next(
            widget
            for widget in owner._chips
            if isinstance(widget, markets_qt.QLabel) and _pick(language, "masqué", "hidden") in widget.text()
        )
        assert _pick(language, "1\u202f234", "1,234") in hidden.text()
        for button in (owner.old_toggle, owner.restore_button):
            button.setFocus()
            QTest.keyClick(button, Qt.Key.Key_Space)
        assert calls == ["old", "restore"] and owner.excluded == frozenset(range(5000, 6234))
        assert all(widget.property("market_id") is None for widget in owner._chips)
    finally:
        host.close()
        host.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()
