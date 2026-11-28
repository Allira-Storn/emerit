# SPDX-License-Identifier: GPL-3.0-or-later
"""Critical-card previews stay bounded and keep the complete section intact."""

from datetime import datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from emerit import collector, i18n, strategy
from emerit.app import engine as engine_module
from emerit.app import live, qt, strategy_board
from emerit.app.strategy_qt import CardWidget
from emerit.i18n import tr
from emerit.storage import repo
from tests.test_fit import qapp  # noqa: F401
from tests.test_strategy import NOW, _universe


@pytest.mark.parametrize("section", ["defend_now", "faction_now"])
@pytest.mark.parametrize(("capacity", "hidden"), [(0, 6), (2, 4), (4, 2), (6, 0)])
def test_preview_prioritizes_critical_cards_without_mutating_model(section, capacity, hidden):
    target = {"name": "target", "severity": "élevée", "target": True}
    critical = [{"name": f"critical-{n}", "severity": "critique"} for n in range(6)]
    cards = [target, *critical, {"name": "unknown"}]
    snapshot = list(cards)
    shown, missing = strategy_board.preview_cards("now", section, cards, capacity)
    assert shown == critical[:capacity] and missing == hidden
    assert cards == snapshot and cards[0] is target


@pytest.mark.parametrize(
    ("board", "section"), [("plan", "defend_now"), ("now", "verify_now"), ("now", "attack_now"), ("now", "acquire_now")]
)
def test_other_boards_and_sections_keep_the_received_order(board, section):
    cards = [{"name": "target", "severity": "élevée"}, {"name": "critical", "severity": "critique"}]
    assert strategy_board.preview_cards(board, section, cards, 1) == ([cards[0]], 0)


def test_no_critical_and_duplicate_cards_are_counted_as_cards():
    card = {"name": "same system", "severity": "critique"}
    cards = [{"name": "unknown"}, card, card, {"name": "ordinary", "severity": "élevée"}]
    assert strategy_board.preview_cards("now", "faction_now", cards, 1) == ([card], 1)
    assert strategy_board.preview_cards("now", "defend_now", [{"name": "unknown"}], 2)[1] == 0


@pytest.mark.parametrize("section", ["defend_now", "faction_now"])
@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("width", [800, 944, 1520, 1920])
def test_board_preview_actions_and_viewport(section, language, width, qapp, tmp_path):  # noqa: F811
    previous = i18n.capture_interface()
    i18n.install(language)
    opened = []
    cards = [{"name": "Target", "address": 100, "severity": "élevée", "target": "squad"}]
    cards += [
        {"name": f"Critical {n}", "address": 200 + n, "severity": "critique", "headline": "Synthetic warning"}
        for n in range(6)
    ]
    board = strategy_board.Board(
        "now",
        make_card=CardWidget,
        see_all=opened.append,
        title=lambda key: strategy.section_title(key, "Alliance synthétique des explorateurs impériaux", tr),
    )
    try:
        board.resize(width, 850)
        board.show()
        board.show_sections([{"key": section, "horizon": "urgent", "cards": cards}])
        qapp.processEvents()
        box = board.section_boxes[section]
        columns = strategy_board.columns_for(board.viewport().width())
        assert board.columns == columns
        names = [widget.card["name"] for widget in box.findChildren(CardWidget)]
        assert names == [f"Critical {n}" for n in range(min(2 * columns, 6))]
        assert board.sections[0]["cards"] is cards and cards[0]["name"] == "Target"
        buttons = box.findChildren(QPushButton)
        see_all = next(button for button in buttons if button.text().startswith(("Tout voir", "See all")))
        omitted = max(6 - 2 * columns, 0)
        extras = [button for button in buttons if button is not see_all]
        assert len(extras) == bool(omitted)
        if omitted:
            hidden = extras[0]
            assert str(omitted) in hidden.text() and hidden.width() <= board.viewport().width()
            assert hidden.focusPolicy() != Qt.FocusPolicy.NoFocus
            see_all.setFocus()
            assert see_all.hasFocus()
            QTest.keyClick(see_all, Qt.Key.Key_Tab)
            assert hidden.hasFocus()
            QTest.keyClick(hidden, Qt.Key.Key_Space)
            assert opened == [section]
            assert hidden.hasFocus()
        assert board.grab().save(str(tmp_path / f"{language}-{section}-{width}.png"))
        QTest.mouseClick(see_all, Qt.MouseButton.LeftButton)
        assert opened[-1] == section
    finally:
        board.close()
        board.deleteLater()
        i18n.restore_interface(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_one_hidden_critical_card_uses_singular(language, qapp):  # noqa: F811
    previous = i18n.capture_interface()
    i18n.install(language)
    cards = [{"name": f"Critical {n}", "address": 200 + n, "severity": "critique"} for n in range(5)]
    board = strategy_board.Board("now", make_card=CardWidget, see_all=lambda _key: None, title=lambda _key: "Section")
    try:
        board.resize(944, 850)
        board.show()
        board.show_sections([{"key": "defend_now", "cards": cards}])
        qapp.processEvents()
        assert board.columns == 2
        texts = [button.text() for button in board.section_boxes["defend_now"].findChildren(QPushButton)]
        assert (
            "Voir 1 carte critique hors aperçu" if language == "fr" else "View 1 critical card not shown here"
        ) in texts
    finally:
        board.close()
        board.deleteLater()
        i18n.restore_interface(previous)


def test_resizing_one_board_recomputes_the_visible_and_hidden_cards(qapp):  # noqa: F811
    cards = [{"name": "Target", "address": 100, "severity": "élevée"}]
    cards += [{"name": f"Critical {n}", "address": 200 + n, "severity": "critique"} for n in range(6)]
    board = strategy_board.Board("now", make_card=CardWidget, see_all=lambda _key: None, title=lambda _key: "Section")
    try:
        board.resize(800, 850)
        board.show()
        board.show_sections([{"key": "defend_now", "cards": cards}])
        for width, columns in ((800, 1), (944, 2), (1920, 3), (944, 2)):
            board.resize(width, 850)
            qapp.processEvents()
            assert board.columns == columns
            box = board.section_boxes["defend_now"]
            assert [item.card["name"] for item in box.findChildren(CardWidget)] == [
                f"Critical {n}" for n in range(2 * columns)
            ]
            buttons = box.findChildren(QPushButton)
            hidden = [button for button in buttons if "hors aperçu" in button.text()]
            assert len(hidden) == (columns < 3)
            if hidden:
                assert str(6 - 2 * columns) in hidden[0].text()
        assert board.sections[0]["cards"] is cards
    finally:
        board.close()
        board.deleteLater()


@pytest.mark.parametrize("section", ["defend_now", "faction_now"])
def test_critical_target_keeps_its_mark_and_action(section, qapp):  # noqa: F811
    pinned = {"name": "Target", "address": 100, "severity": "critique", "target": "squad", "pinned": True}
    other = {"name": "Other", "address": 200, "severity": "critique"}
    cards = [pinned, other, {"name": "Higher target", "address": 300, "severity": "élevée", "target": "squad"}]
    board = strategy_board.Board("now", make_card=CardWidget, see_all=lambda _key: None, title=lambda _key: "Section")
    try:
        board.resize(800, 600)
        board.show()
        board.show_sections([{"key": section, "cards": cards}])
        qapp.processEvents()
        widgets = board.section_boxes[section].findChildren(CardWidget)
        assert [widget.card for widget in widgets] == [pinned, other]
        assert widgets[0].name_label.text().startswith("★")
        copied = []
        widgets[0].copy_requested.connect(copied.append)
        QTest.mouseClick(widgets[0].copy_button, Qt.MouseButton.LeftButton)
        assert copied == ["Target"] and cards[0] is pinned and cards[0]["pinned"] is True
    finally:
        board.close()
        board.deleteLater()


@pytest.mark.parametrize("section", ["defend_now", "faction_now"])
@pytest.mark.parametrize("language", ["fr", "en"])
def test_dark_preview(section, language, qapp, tmp_path):  # noqa: F811
    previous = i18n.capture_interface()
    old_palette = QPalette(qapp.palette())
    palette = QPalette(old_palette)
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base, QPalette.ColorRole.Button):
        palette.setColor(role, QColor("#242424"))
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        palette.setColor(role, QColor("#eeeeee"))
    qapp.setPalette(palette)
    i18n.install(language)
    cards = [{"name": f"Critical {n}", "address": 300 + n, "severity": "critique"} for n in range(6)]
    opened = []
    board = strategy_board.Board(
        "now",
        make_card=CardWidget,
        see_all=opened.append,
        title=lambda key: strategy.section_title(key, "Alliance synthétique des explorateurs impériaux", tr),
    )
    try:
        board.resize(944, 850)
        board.show()
        board.show_sections([{"key": section, "horizon": "urgent", "cards": cards}])
        qapp.processEvents()
        assert board.columns == 2
        assert len(board.section_boxes[section].findChildren(CardWidget)) == 4
        buttons = board.section_boxes[section].findChildren(QPushButton)
        see_all = next(button for button in buttons if button.text().startswith(("Tout voir", "See all")))
        hidden = next(button for button in buttons if button is not see_all)
        see_all.setFocus()
        assert see_all.hasFocus()
        QTest.keyClick(see_all, Qt.Key.Key_Tab)
        assert hidden.hasFocus()
        QTest.keyClick(hidden, Qt.Key.Key_Space)
        assert opened == [section] and hidden.hasFocus()
        assert board.grab().save(str(tmp_path / f"dark-{language}-{section}.png"))
    finally:
        board.close()
        board.deleteLater()
        qapp.setPalette(old_palette)
        i18n.restore_interface(previous)


@pytest.mark.parametrize("section_key", ["defend_now", "faction_now"])
@pytest.mark.parametrize("language", ["fr", "en"])
def test_real_strategy_page_opens_and_returns_to_the_same_section(section_key, language, settings, qapp, monkeypatch):  # noqa: F811
    previous = i18n.capture_interface()

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    for module in (collector, engine_module, live, qt):
        if hasattr(module, "datetime"):
            monkeypatch.setattr(module, "datetime", Frozen)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat())
    _universe(settings).close()
    engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    window = None
    try:
        i18n.install(language)
        window = qt.MainWindow(engine, settings, background_views=False)
        window.resize(1000, 850)
        window.show()
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        model = next(card for section in page.view["sections"] for card in section["cards"])
        cards = [{**model, "name": "Target", "address": 9000, "severity": "élevée"}]
        cards += [{**model, "name": f"Critical {i}", "address": 9100 + i, "severity": "critique"} for i in range(6)]
        section = {"key": section_key, "horizon": "urgent", "cards": cards}
        original_targets = page.view["targets"]
        page.view = {**page.view, "sections": [section]}
        page.show_subtab("now")
        page.now_board.show_sections([section])
        qapp.processEvents()
        box = page.now_board.section_boxes[section_key]
        buttons = box.findChildren(QPushButton)
        hidden = next(button for button in buttons if button.text().startswith(("Voir ", "View ")))
        QTest.mouseClick(hidden, Qt.MouseButton.LeftButton)
        assert page.current_table().kind == f"section:{section_key}"
        assert page.current_table().table.rowCount() == len(cards)
        page.back()
        assert page.current_key() == "now" and page.current_table() is None
        assert page.view["targets"] is original_targets
        box = page.now_board.section_boxes[section_key]
        see_all = next(
            button for button in box.findChildren(QPushButton) if button.text().startswith(("Tout voir", "See all"))
        )
        QTest.mouseClick(see_all, Qt.MouseButton.LeftButton)
        assert page.current_table().kind == f"section:{section_key}"
        assert page.current_table().table.rowCount() == len(cards)
    finally:
        if window is not None:
            window.timer.stop()
            engine.unsubscribe(window.listener)
            window.close()
        engine.stop()
        qapp.processEvents()
        i18n.restore_interface(previous)
