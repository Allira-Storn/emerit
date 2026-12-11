# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Shared chip roles retain readable text, stable geometry and their existing offscreen gestures."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QToolButton, QVBoxLayout, QWidget

from emerit import i18n
from emerit.app import destinations_qt, markets_view, strategy_board, theme
from tests.test_market_selection_ui import ADDRESS, _chip, _facts, _here, _poll, _reply, _visible
from tests.test_market_selection_ui import main as market_main  # noqa: F401


@pytest.fixture(params=[False, True], ids=["light", "dark"])
def app(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[QApplication]:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    application = QApplication.instance() or QApplication([])
    original = QPalette(application.palette())
    original_font = QFont(application.font())
    palette = QPalette(original)
    shade = theme.DARK if request.param else theme.LIGHT
    palette.setColor(QPalette.ColorRole.Window, QColor(shade.card))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(shade.text))
    palette.setColor(QPalette.ColorRole.Button, QColor(shade.card))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(shade.text))
    application.setPalette(palette)
    application.setFont(QFont("Segoe UI", 9))
    yield application
    application.setPalette(original)
    application.setFont(original_font)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


def _dispose(widget: QWidget) -> None:
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _contrast(first: QColor, second: QColor) -> float:
    def luminance(colour: QColor) -> float:
        values = [channel / 255 for channel in colour.getRgb()[:3]]
        linear = [channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4 for channel in values]
        return sum(channel * factor for channel, factor in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))

    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("tone", ["text", "muted", "ok", "warn", "danger", "accent"])
def test_passive_status_renders_a_tint_with_readable_text_and_preserves_its_outer_size(
    app: QApplication, tone: str
) -> None:
    label = QLabel("? À confirmer sur place")
    ink = theme.color(tone)
    try:
        label.setStyleSheet(f"color: {ink}; border: 1px solid {ink}; border-radius: 9px; padding: 1px 8px;")
        label.adjustSize()
        original = label.sizeHint()
        label.setStyleSheet(theme.chip_style(ink))
        label.adjustSize()
        label.show()
        app.processEvents()
        assert label.sizeHint() == original and label.height() == 20
        assert (
            label.focusPolicy() == Qt.FocusPolicy.NoFocus
            and not label.cursor().shape() == Qt.CursorShape.PointingHandCursor
        )
        assert "border: none" in label.styleSheet() and "background:" in label.styleSheet()
        rendered = label.grab().toImage().pixelColor(label.width() // 2, 2)
        assert rendered.name() != theme.color("card")
        assert _contrast(QColor(theme.color("text")), rendered) >= 4.5
        assert label.palette().color(QPalette.ColorRole.WindowText).name() == theme.color("text")
    finally:
        _dispose(label)


@pytest.mark.parametrize("role", ["included", "excluded", "old", "removable", "command"])
def test_each_command_role_has_readable_text_and_stable_visible_keyboard_focus(app: QApplication, role: str) -> None:
    button = QToolButton()
    text = "Tin Yard · L · 400 sl · 3 h"
    try:
        if role in ("included", "excluded", "old"):
            button.setText(theme.selection_chip_text(text, included=role != "excluded"))
            button.setStyleSheet(theme.selection_chip_style(excluded=role == "excluded", muted=role == "old"))
        elif role == "removable":
            button.setText("Prix min : 200 cr  ✕")
            button.setStyleSheet(theme.removable_chip_style())
        else:
            button.setText("À défendre 3")
            button.setStyleSheet(theme.command_chip_style())
        button.adjustSize()
        button.show()
        button.activateWindow()
        app.processEvents()
        original = button.size()
        assert original.height() == 23 and "border: 1px" in button.styleSheet()
        ink = button.palette().color(QPalette.ColorRole.ButtonText)
        assert _contrast(ink, QColor(theme.color("card"))) >= 4.5
        assert _contrast(QColor(theme.color("accent")), QColor(theme.color("card"))) >= 3
        if role in ("included", "excluded", "old"):
            assert _contrast(QColor(theme.color("border_hover")), QColor(theme.color("card"))) >= 3
        button.setFocus(Qt.FocusReason.TabFocusReason)
        app.processEvents()
        assert button.hasFocus() and button.size() == original
        image = button.grab().toImage()
        border = [image.pixelColor(x, 0) for x in range(9, image.width() - 9)]
        # The dashed 1 px outline is antialiased by Qt; observe a visible blend, not a full ink pixel.
        base = QColor(theme.color("card"))
        assert any(_contrast(pixel, base) > 1.3 for pixel in border)
        if role == "removable":
            assert button.text().endswith("✕") and "✓" not in button.text()
        elif role == "command":
            assert "✕" not in button.text() and "✓" not in button.text()
        elif role == "excluded":
            assert "dashed" in button.styleSheet() and "✓" not in button.text()
        else:
            assert button.text().startswith("✓ ") and button.text().count("✓") == 1
    finally:
        _dispose(button)


def test_a_removable_filter_keeps_its_existing_single_space_callback_and_native_tab_order(app: QApplication) -> None:
    removed: list[str] = []
    host = QWidget()
    column = QVBoxLayout(host)
    first = destinations_qt.chip("Prix min : 200 cr", "Remove only minimum price", lambda: removed.append("price"))
    second = destinations_qt.chip("Mérites/h ▼", "Remove only this sort level", lambda: removed.append("sort"))
    column.addWidget(first)
    column.addWidget(second)
    try:
        host.show()
        host.activateWindow()
        app.processEvents()
        first.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(first, Qt.Key.Key_Space)
        assert removed == ["price"]
        QTest.keyClick(first, Qt.Key.Key_Tab)
        app.processEvents()
        assert second.hasFocus()
        QTest.keyClick(second, Qt.Key.Key_Backtab)
        app.processEvents()
        assert first.hasFocus() and removed == ["price"]
        assert first.text() == "Prix min : 200 cr  ✕" and second.text() == "Mérites/h ▼  ✕"
    finally:
        _dispose(host)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_strategy_index_remains_a_command_and_space_scrolls_to_the_same_section(
    app: QApplication, language: str
) -> None:
    i18n.install(language)

    def make_card(card: dict[str, Any]) -> QWidget:
        label = QLabel(str(card["name"]))
        label.setFixedHeight(160)
        return label

    board = strategy_board.Board("now", make_card=make_card, see_all=lambda _key: None, title=str)
    sections = [
        {"key": "defend", "horizon": "urgent", "cards": [{"name": "Copper Town", "severity": "élevée"}]},
        {"key": "attack", "horizon": "avant le tick", "cards": [{"name": "Iron Gate", "severity": "info"}]},
        {"key": "empty", "horizon": "moyen terme", "cards": []},
    ]
    try:
        board.show_sections(sections)
        board.resize(620, 280)
        board.show()
        board.activateWindow()
        app.processEvents()
        assert list(board.chips) == ["defend", "attack", "empty"]
        chip = board.chips["attack"]
        assert not chip.isCheckable() and not chip.icon().isNull()
        assert chip.text() == "attack 1" and "✓" not in chip.text() and "✕" not in chip.text()
        assert chip.styleSheet() == theme.command_chip_style()
        assert chip.height() == 23
        chip.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(chip, Qt.Key.Key_Space)
        app.processEvents()
        assert board.shown_section == "attack" and board.verticalScrollBar().value() > 0
        chip = board.chips["empty"]
        chip.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(chip, Qt.Key.Key_Space)
        assert board.shown_section == "empty" and chip.text() == "empty 0"
        horizons = board.findChildren(QLabel, "sectionHorizon")
        assert len(horizons) == 2 and all("border: none" in label.styleSheet() for label in horizons)
    finally:
        _dispose(board)
        i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_quote_sources_keep_identity_plain_names_and_confirmed_glyphs_during_writes(
    app: QApplication,
    market_main: Any,  # noqa: F811 - imported fixture
    language: str,
) -> None:
    i18n.install(language)
    panel = market_main.add_panel()
    original = panel.data
    facts = _facts()
    payload = _here(facts)
    payload["markets"][1] = replace(payload["markets"][1], name="<A & B>")
    from tests.test_markets_location import here_result

    assert panel._apply_here(here_result(panel, payload, panel.around))
    try:
        panel.set_carriers(True)
        panel.toggle_old()
        for key in (51, 52, 53, 54):
            assert _chip(panel, key).text().startswith("✓ ") and _chip(panel, key).isChecked()
            assert _chip(panel, key).property("market_address") == ADDRESS
        target = _chip(panel)
        assert target.text().startswith("✓ <A & B>") and target.accessibleName().startswith("<A & B>")
        assert "✓" not in target.accessibleName()
        _visible(market_main, target)
        QTest.keyClick(target, Qt.Key.Key_Space)
        app.processEvents()
        assert _chip(panel).text().startswith("✓ <A & B>") and _chip(panel).isChecked()
        assert _chip(panel).text().endswith(" · …")
        assert len(market_main.engine.writes) == 1 and panel.excluded == frozenset()
        assert _chip(panel).hasFocus()
        market_main.engine.writes[-1][2].complete(committed=False, error=RuntimeError("refused"))
        _poll(panel)
        assert _chip(panel).text().startswith("✓ <A & B>") and not _chip(panel).font().strikeOut()
        _chip(panel).click()
        included = _facts(ids=frozenset({52}), revision=1)
        market_main.engine.writes[-1][2].complete(included)
        _poll(panel)
        _reply(market_main, _here(included))
        assert not _chip(panel).text().startswith("✓ ") and _chip(panel).font().strikeOut()
        assert _chip(panel).isEnabled() and "dashed" in _chip(panel).styleSheet()
        assert panel.lines[0].sell.market.market_id == 51
        assert len(market_main.engine.writes) == 2 and market_main.engine.refreshes == []
        assert original["market_selection"]["ids"] == []
    finally:
        i18n.install("fr")


def test_role_styles_are_distinct_and_passive_callers_remain_passive() -> None:
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "emerit" / "app"
    callers: list[str] = []
    for path in (root / "qt.py", root / "system_sheet.py", root / "strategy_board.py"):
        callers.extend(re.findall(r"theme\.chip_style\([^\n]+", path.read_text(encoding="utf-8")))
    historical_call = 'theme.chip_style(theme.color("warn")) if failed else theme.muted_style()'
    assert callers.count(historical_call) == 1
    tree = ast.parse((root / "qt.py").read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    show = next(node for node in main.body if isinstance(node, ast.FunctionDef) and node.name == "_show_freshness")
    branches = [
        node
        for node in show.body
        if isinstance(node, ast.If)
        and ast.unparse(node.test) == "getattr(self, '_ranking_display_state', None) == 'historical'"
    ]
    assert len(branches) == 1
    branch = branches[0]
    styles = [
        node.value
        for node in ast.walk(branch)
        if isinstance(node, ast.Assign) and any(ast.unparse(target) == "style" for target in node.targets)
    ]
    assert [ast.unparse(value) for value in styles] == [
        "theme.chip_style(theme.color('warn')) if failed else theme.muted_style()"
    ]
    label_calls = [
        node
        for node in ast.walk(branch)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and ast.unparse(node.func.value) == "self.freshness"
    ]
    assert {node.func.attr for node in label_calls} == {"setText", "setToolTip", "setStyleSheet"}
    assert [ast.unparse(node) for node in label_calls if node.func.attr == "setStyleSheet"] == [
        "self.freshness.setStyleSheet(style)"
    ]
    constructors = [
        node.value
        for node in ast.walk(main)
        if isinstance(node, ast.Assign) and any(ast.unparse(target) == "self.freshness" for target in node.targets)
    ]
    assert [ast.unparse(value) for value in constructors] == ["QLabel('')"]
    # Account for the verified passive historical branch; retain all four earlier callers.
    callers.remove(historical_call)
    assert len(callers) == 4
    for name in ("destinations_qt.py", "squad_qt.py", "markets_qt.py"):
        assert "theme.chip_style(" not in (root / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_an_unusable_market_keeps_its_full_literal_name_without_interactive_grammar(
    app: QApplication,
    market_main: Any,  # noqa: F811 - imported fixture
    language: str,
) -> None:
    i18n.install(language)
    panel = market_main.add_panel()
    payload = _here(_facts())
    name = "<A & B> Synthetic closed"
    payload["markets"][1] = replace(payload["markets"][1], name=name, status="Damaged")
    try:
        from tests.test_markets_location import here_result

        assert panel._apply_here(here_result(panel, payload, panel.around))
        panel.toggle_old()
        market_main.show()
        app.processEvents()
        label = next(widget for widget in panel._chips if isinstance(widget, QLabel) and name in widget.text())
        expected = markets_view.chips(payload["markets"], panel._now(), max_age_hours=24, required_pad="L")["other"][0]
        assert label.text() == expected["text"] and label.toolTip() == expected["tip"]
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert label.text().startswith(name) and not label.text().startswith("✓ ")
        assert label.isVisible() and label.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert label.property("market_id") is None and "border:" not in label.styleSheet()
        assert market_main.engine.writes == [] and market_main.engine.refreshes == []
    finally:
        i18n.install("fr")
