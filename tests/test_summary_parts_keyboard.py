# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Summary parts keep one destination per gesture and cancel stale native presses."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from emerit import i18n, markets, strategy
from emerit.app import engine, ground_qt, markets_qt, qt, strategy_board, strategy_qt, system_sheet, theme
from emerit.rules import load_rules
from emerit.storage import repo

NOW = datetime(2026, 9, 29, 12, tzinfo=UTC)
KEYS = (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
HINT = (
    "Chaque nombre ouvre sa section, plus bas : « à défendre » ou « à vérifier sur place ». La tuile"
    " elle-même ouvre tous tes systèmes relevés depuis le tick (sous-onglet Puissance)."
)


@pytest.fixture(scope="module", autouse=True)
def fixed_clocks() -> Iterator[None]:
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    patch = pytest.MonkeyPatch()
    previous = i18n.current()
    for module in (engine, ground_qt, markets_qt, qt):
        patch.setattr(module, "datetime", FixedDatetime)
    patch.setattr(markets_qt.MarketsPanel, "_now", lambda _self: NOW)
    patch.setattr(system_sheet, "time", SimpleNamespace(monotonic=lambda: 1000.0))
    patch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    patch.setattr(markets, "time", SimpleNamespace(perf_counter=lambda: 1000.0))
    yield
    i18n.install(previous)
    patch.undo()


@pytest.fixture(params=("fr", "en"))
def language(request: pytest.FixtureRequest) -> Iterator[str]:
    previous = i18n.current()
    i18n.install(request.param)
    yield request.param
    i18n.install(previous)


class _Owner:
    def __init__(self) -> None:
        self._actionable = self.enabled = self.visible = True
        self.parts: list[tuple[Any, str]] = []
        self.trace: list[Any] = []
        self.part_clicked = SimpleNamespace(emit=lambda key: self.trace.append(("section", key)))

    def isEnabled(self) -> bool:  # noqa: N802
        return self.enabled

    def isVisible(self) -> bool:  # noqa: N802
        return self.visible

    def setFocus(self) -> None:  # noqa: N802
        self.trace.append("body_focus")


class _Part:
    """Record the real local helpers without allocating a Qt frame per protocol."""

    def __init__(self, owner: _Owner) -> None:
        self.owner = owner
        self.enabled = self.visible = self.focused = True
        self._pressed_key: int | None = None
        self._mouse_pressed = False
        self._key = "defend_now"
        self.trace: list[Any] = []
        self.label = SimpleNamespace(setText=lambda value: self.trace.append(("text", value)))
        owner.parts = [(self, "defend_now")]

    def parentWidget(self) -> _Owner:  # noqa: N802
        return self.owner

    def isEnabled(self) -> bool:  # noqa: N802
        return self.enabled and self.owner.enabled

    def isVisible(self) -> bool:  # noqa: N802
        return self.visible and self.owner.visible

    def hasFocus(self) -> bool:  # noqa: N802
        return self.focused

    def setDown(self, down: bool) -> None:  # noqa: N802
        self.trace.append(("down", down))

    def cancel_press(self) -> None:
        strategy_qt._SummaryPart.cancel_press(self)

    def click(self) -> None:
        self.trace.append("click")
        strategy_qt.SummaryCard._activate_part(self.owner, self)

    def setAccessibleName(self, value: str) -> None:  # noqa: N802
        self.trace.append(("name", value))

    def setAccessibleDescription(self, value: str) -> None:  # noqa: N802
        self.trace.append(("description", value))

    def rect(self) -> QRect:
        return QRect(0, 0, 100, 30)


class _Key:
    def __init__(self, key: Qt.Key, *, repeat: bool = False) -> None:
        self.value, self.repeat, self.accepted = key, repeat, False

    def key(self) -> Qt.Key:
        return self.value

    def isAutoRepeat(self) -> bool:  # noqa: N802
        return self.repeat

    def accept(self) -> None:
        self.accepted = True


@pytest.mark.parametrize("key", KEYS)
def test_real_key_handlers_emit_once_at_matching_release_and_ignore_repeats(language: str, key: Qt.Key) -> None:
    owner, event = _Owner(), _Key(key)
    part = _Part(owner)
    strategy_qt._SummaryPart.keyReleaseEvent(part, event)
    assert event.accepted and not owner.trace
    strategy_qt._SummaryPart.keyPressEvent(part, event)
    assert part._pressed_key == key and part.trace[-1] == ("down", True) and not owner.trace
    for handler in (strategy_qt._SummaryPart.keyPressEvent, strategy_qt._SummaryPart.keyReleaseEvent):
        repeated = _Key(key, repeat=True)
        handler(part, repeated)
        assert repeated.accepted and part._pressed_key == key and not owner.trace
    strategy_qt._SummaryPart.keyReleaseEvent(part, event)
    strategy_qt._SummaryPart.keyReleaseEvent(part, event)
    assert owner.trace == [("section", "defend_now")]
    assert part.trace.count("click") == 1 and part._pressed_key is None


@pytest.mark.parametrize("guard", ("role", "enabled", "visible", "focus", "parent_enabled", "parent_visible"))
def test_unavailable_part_cannot_arm_an_activation(language: str, guard: str) -> None:
    owner = _Owner()
    part = _Part(owner)
    if guard == "role":
        owner._actionable = False
    elif guard == "focus":
        part.focused = False
    elif guard.startswith("parent_"):
        setattr(owner, guard.removeprefix("parent_"), False)
    else:
        setattr(part, guard, False)
    press, release = _Key(Qt.Key.Key_Space), _Key(Qt.Key.Key_Space)
    strategy_qt._SummaryPart.keyPressEvent(part, press)
    strategy_qt._SummaryPart.keyReleaseEvent(part, release)
    assert press.accepted and release.accepted and not owner.trace and "click" not in part.trace


@pytest.mark.parametrize("cancel", ("escape", "explicit", "mismatch"))
def test_cancelled_key_cannot_be_rearmed_by_an_isolated_release(language: str, cancel: str) -> None:
    owner = _Owner()
    part = _Part(owner)
    strategy_qt._SummaryPart.keyPressEvent(part, _Key(Qt.Key.Key_Space))
    part._mouse_pressed = True
    if cancel == "escape":
        event = _Key(Qt.Key.Key_Escape)
        strategy_qt._SummaryPart.keyPressEvent(part, event)
        assert event.accepted
    elif cancel == "explicit":
        part.cancel_press()
    else:
        strategy_qt._SummaryPart.keyReleaseEvent(part, _Key(Qt.Key.Key_Return))
    assert part._pressed_key is None and not part._mouse_pressed
    strategy_qt._SummaryPart.keyReleaseEvent(part, _Key(Qt.Key.Key_Space))
    assert not owner.trace and "click" not in part.trace


@pytest.mark.parametrize("site", ("current", "removed", "role", "owner_hidden", "part_hidden", "disabled"))
def test_dispatcher_uses_current_control_identity_and_couple_key(language: str, site: str) -> None:
    class Foreign:
        def __eq__(self, other: Any) -> bool:
            raise AssertionError("Control equality must never define identity.")

    owner = _Owner()
    part = _Part(owner)
    owner.parts = [(Foreign(), "unrelated"), (part, "")]
    part._key = "not_the_current_couple"
    if site == "removed":
        owner.parts.pop()
    elif site == "role":
        owner._actionable = False
    elif site == "owner_hidden":
        owner.visible = False
    elif site == "part_hidden":
        part.visible = False
    elif site == "disabled":
        part.enabled = False
    strategy_qt.SummaryCard._activate_part(owner, part)
    assert owner.trace == ([("section", "")] if site == "current" else [])


@pytest.mark.parametrize("changed", (False, True))
def test_set_part_cancels_before_replacing_exact_text_and_accessibility(language: str, changed: bool) -> None:
    owner = _Owner()
    part = _Part(owner)
    part._pressed_key, part._mouse_pressed = Qt.Key.Key_Space, True
    text = "<A & B> Ω · "
    key = "verify_now" if changed else "defend_now"
    strategy_qt._SummaryPart.set_part(part, text, key, i18n.tr(HINT))
    assert part.trace == [("down", False), ("text", text), ("name", text), ("description", i18n.tr(HINT))]
    assert part._key == key and part._pressed_key is None and not part._mouse_pressed
    assert owner.trace == (["body_focus"] if changed else [])


@pytest.mark.parametrize("available", (True, False))
def test_focus_paint_is_local_without_metric_or_background_changes(
    language: str, available: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _Owner()
    part = _Part(owner)
    owner._actionable = available
    drawn: list[Any] = []

    class Painter:
        def __init__(self, widget: Any) -> None:
            assert widget is part

        def setPen(self, pen: Any) -> None:  # noqa: N802
            drawn.append(("pen", pen.color().name(), pen.widthF(), pen.style()))

        def setBrush(self, brush: Any) -> None:  # noqa: N802
            drawn.append(("brush", brush))

        def drawRect(self, rect: Any) -> None:  # noqa: N802
            drawn.append(("rect", rect.x(), rect.y(), rect.width(), rect.height()))

        def end(self) -> None:
            drawn.append("end")

    monkeypatch.setattr(strategy_qt, "QPainter", Painter)
    strategy_qt._SummaryPart.paintEvent(part, None)
    assert drawn == (
        [
            ("pen", theme.color("accent"), 1.0, Qt.PenStyle.SolidLine),
            ("brush", Qt.BrushStyle.NoBrush),
            ("rect", 0.5, 0.5, 99.0, 29.0),
            "end",
        ]
        if available
        else []
    )


class _Head(strategy_qt.StrategyPage):
    """Reuse the real head and section dispatcher, with no engine or MainWindow."""

    def __init__(self) -> None:
        QWidget.__init__(self)
        self.main = SimpleNamespace(
            engine=SimpleNamespace(clock=lambda: NOW, power="Arissa Lavigny-Duval"),
            rules=load_rules(),
            show_recap=lambda: None,
        )
        self.view = None
        self.destinations: list[tuple[str, str]] = []
        self.now_board = strategy_board.Board(
            "now",
            make_card=lambda data: QLabel(data["name"] + "\nSynthetic component fact" * 20),
            see_all=lambda _key: None,
            title=str,
        )
        self.boards = {"now": self.now_board}
        QVBoxLayout(self).addWidget(self.now_board)
        self._build_now_head()

    def _build_targets_row(self) -> None:
        pass

    def show_subtab(self, kind: str) -> None:
        self.destinations.append(("subtab", kind))

    def open_table(self, kind: str) -> None:
        self.destinations.append(("table", kind))


@pytest.fixture(scope="module")
def native_frames(fixed_clocks: None) -> Iterator[tuple[Any, Any, _Head]]:
    made: list[QWidget] = []
    hosts = []
    for actionable in (True, False):
        host = QWidget()
        layout = QVBoxLayout(host)
        card = strategy_qt.SummaryCard("<A & B> Ω", "power", i18n.tr(HINT), actionable=actionable)
        following = QPushButton("Following action")
        layout.addWidget(card)
        layout.addWidget(following)
        host.resize(500, 190)
        made.append(host)
        hosts.append((host, card, following))
    head = _Head()
    head.resize(944, 400)
    made.append(head)
    yield hosts[0], hosts[1], head
    for frame in reversed(made):
        frame.close()
        frame.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    assert len(made) == 3  # Two hosts and one real head across both languages.


def _focus(widget: QWidget) -> None:
    widget.window().show()
    widget.window().activateWindow()
    QApplication.processEvents()
    widget.setFocus()
    QApplication.processEvents()
    assert widget.hasFocus()


def _parts(card: strategy_qt.SummaryCard) -> list[tuple[str, str]]:
    return [
        (i18n.tr(strategy.DEFEND_WORDS).format("0"), "defend_now"),
        (i18n.tr(strategy.VERIFY_WORDS).format("2"), "verify_now"),
    ]


def _move_with_left(part: QWidget) -> None:
    center = QPointF(part.rect().center())
    event = QMouseEvent(
        QEvent.Type.MouseMove,
        center,
        center,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(part, event)


def test_native_parts_keys_mouse_updates_and_tab_reuse_one_host(native_frames: tuple[Any, Any, _Head]) -> None:
    (host, card, following), _informative, _head = native_frames
    body, sections = QSignalSpy(card.clicked), QSignalSpy(card.part_clicked)
    for language in ("fr", "en"):
        body_before = body.count()
        i18n.install(language)
        card.hint = i18n.tr(HINT)
        card.show_parts("<A & B> Ω", _parts(card), ["<b>Existing rich fact</b>"])
        _focus(card)
        first, second = [part for part, _key in card.parts]
        for widget in (first, second):
            assert widget.font().pointSizeF() == widget.label.font().pointSizeF() == 14
            assert widget.font().bold() and widget.shortcut().isEmpty()
            assert widget.text() == widget.accessibleName()
            assert widget.accessibleDescription() == i18n.tr(HINT)
            assert widget.sizeHint() == widget.label.sizeHint()
        for widget in host.findChildren(QWidget):
            font = widget.font()
            font.setPointSizeF(max(12, font.pointSizeF()))
            widget.setFont(font)
        QApplication.processEvents()
        assert all(part.font().pointSizeF() == part.label.font().pointSizeF() == 14 for part, _key in card.parts)
        assert card.value_text() == _parts(card)[0][0] + " · " + _parts(card)[1][0]
        for widget in (first, second, following):
            current = QApplication.focusWidget()
            QTest.keyClick(current, Qt.Key.Key_Tab)
            assert widget.hasFocus()
        for widget in (second, first, card):
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
            assert widget.hasFocus()
        for part, key in card.parts:
            _focus(part)
            for activation in KEYS:
                before = sections.count()
                QTest.keyRelease(part, activation)
                QTest.keyPress(part, activation)
                assert sections.count() == before and part.isDown()
                for event_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                    QApplication.sendEvent(
                        part, QKeyEvent(event_type, activation, Qt.KeyboardModifier.NoModifier, "", True)
                    )
                assert sections.count() == before and part.isDown()
                QTest.keyRelease(part, activation)
                assert sections.count() == before + 1 and sections.at(before) == [key] and not part.isDown()
                QTest.keyRelease(part, activation)
                assert sections.count() == before + 1
            before = sections.count()
            QTest.mouseClick(part, Qt.MouseButton.LeftButton)
            assert sections.count() == before + 1 and sections.at(before) == [key]
        assert body.count() == body_before
        for gesture in ("key", "mouse"):
            for cancellation in (
                "same",
                "replace",
                "aba",
                "remove",
                "values",
                "role",
                "hide",
                "disable",
                "parent_hide",
                "parent_disable",
                "focus",
                "escape",
                "mismatch",
            ):
                card.show_parts("Power", _parts(card), [])
                part = card.parts[0][0]
                _focus(part)
                before = sections.count()
                if gesture == "key":
                    QTest.keyPress(part, Qt.Key.Key_Space)
                else:
                    QTest.mousePress(part, Qt.MouseButton.LeftButton)
                assert part.isDown()
                if cancellation == "same":
                    card.show_parts("Power", _parts(card), [])
                elif cancellation in ("replace", "aba"):
                    card.show_parts("Power", [("B", "other"), ("Verify", "verify_now")], [])
                    assert card.hasFocus()
                    if cancellation == "aba":
                        card.show_parts("Power", _parts(card), [])
                elif cancellation == "remove":
                    card.show_parts("Power", [], [])
                    assert card.hasFocus()
                    card.show_parts("Power", _parts(card), [])
                elif cancellation == "values":
                    card.show_values("Power", "Combined", [])
                    assert card.hasFocus() and card.value_text() == "Combined"
                    card.show_parts("Power", _parts(card), [])
                elif cancellation == "role":
                    card.set_actionable(False)
                    card.set_actionable(True)
                elif cancellation == "hide":
                    part.hide()
                    part.show()
                elif cancellation == "disable":
                    part.setEnabled(False)
                    part.setEnabled(True)
                elif cancellation == "parent_hide":
                    card.hide()
                    card.show()
                elif cancellation == "parent_disable":
                    card.setEnabled(False)
                    card.setEnabled(True)
                elif cancellation == "escape":
                    QTest.keyClick(part, Qt.Key.Key_Escape)
                elif cancellation == "mismatch":
                    QTest.keyRelease(part, Qt.Key.Key_Return)
                else:
                    following.setFocus()
                _focus(part)
                if gesture == "key":
                    QTest.keyRelease(part, Qt.Key.Key_Space)
                else:
                    _move_with_left(part)
                    QTest.mouseRelease(part, Qt.MouseButton.LeftButton)
                assert sections.count() == before and not part.isDown()
        first.set_part("A&B", "defend_now", card.hint)
        assert first.text() == first.accessibleName() == "A&B" and first.shortcut().isEmpty()
        before = body.count()
        QTest.mouseClick(card.title, Qt.MouseButton.LeftButton)
        assert body.count() == before + 1
    host.hide()


def test_informative_parts_remain_readable_without_body_or_section_actions(
    native_frames: tuple[Any, Any, _Head],
) -> None:
    _actionable, (host, card, following), _head = native_frames
    body, sections = QSignalSpy(card.clicked), QSignalSpy(card.part_clicked)
    for language in ("fr", "en"):
        i18n.install(language)
        card.show_parts("Informative <A & B>", _parts(card), ["Fact"])
        host.show()
        QApplication.processEvents()
        for part, _key in card.parts:
            assert part.isEnabled() and part.focusPolicy() == Qt.FocusPolicy.NoFocus
            assert part.cursor().shape() == Qt.CursorShape.ArrowCursor
            for key in KEYS:
                QTest.keyClick(part, key)
            QTest.mouseClick(part, Qt.MouseButton.LeftButton)
            part.click()
        assert body.count() == sections.count() == 0
        assert card.title.text() == "Informative <A & B>"
        card.set_actionable(True)
        _focus(card)
        first, second = [part for part, _key in card.parts]
        for widget in (first, second, following):
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
            assert widget.hasFocus()
        for widget in (second, first, card):
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
            assert widget.hasFocus()
        assert body.count() == sections.count() == 0
        card.set_actionable(False)
        assert all(part.focusPolicy() == Qt.FocusPolicy.NoFocus for part, _key in card.parts)
    host.hide()


def test_one_real_strategy_head_keeps_both_destinations_and_native_scroll(
    native_frames: tuple[Any, Any, _Head],
) -> None:
    _actionable, _informative, head = native_frames
    for language in ("fr", "en"):
        i18n.install(language)
        card = head.summary_power
        card.hint = i18n.tr(HINT)
        card.setToolTip(card.hint)
        card.show_parts(
            i18n.tr("Puissance"),
            [
                (i18n.tr(strategy.DEFEND_WORDS).format("1"), "defend_now"),
                (i18n.tr(strategy.VERIFY_WORDS).format("1"), "verify_now"),
            ],
            [],
        )
        head.now_board.show_sections(
            [
                {"key": "defend_now", "cards": [{"name": "Component defender"}]},
                {"key": "verify_now", "cards": [{"name": "Component verifier"}]},
            ]
        )
        head.show()
        QApplication.processEvents()
        _focus(card)
        first, second = [part for part, _key in card.parts]
        for widget in (first, second, head.summary_faction):
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
            assert widget.hasFocus()
        for widget in (second, first, card):
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Backtab)
            assert widget.hasFocus()
        for part, key in card.parts:
            _focus(part)
            before = len(head.destinations)
            QTest.keyClick(part, Qt.Key.Key_Return)
            QApplication.processEvents()
            assert head.destinations[before:] == [("subtab", "now")]
            assert head.shown_section == head.now_board.shown_section == key
            bar = head.now_board.verticalScrollBar()
            target = head.now_board.section_boxes[key].mapTo(head.now_board.widget(), QPoint()).y()
            assert bar.value() == min(max(target, bar.minimum()), bar.maximum())
        assert head.now_board.verticalScrollBar().value() > 0
        _focus(card)
        before = len(head.destinations)
        QTest.keyClick(card, Qt.Key.Key_Space)
        assert head.destinations[before:] == [("table", "power")]
        head.now_board.show_sections([])
        card.show_parts(i18n.tr("Puissance"), [("0", "defend_now"), ("0", "verify_now")], [])
        for part, key in card.parts:
            _focus(part)
            before = len(head.destinations)
            QTest.mouseClick(part, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            assert head.destinations[before:] == [("subtab", "now")]
            assert head.shown_section == head.now_board.shown_section == key
            assert head.now_board.section_boxes == {}
    head.hide()
