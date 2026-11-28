"""A local market-pad choice must be visible and reject other contexts' replies."""

import copy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, markets
from emerit.app import markets_view
from emerit.app.markets_qt import MarketsPanel, _AroundResult
from emerit.app.sheet_cache import ProjectionKey, SheetCache
from tests.test_markets_errors import delayed  # noqa: F401
from tests.test_markets_location import (
    NOW,
    STAMP,
    around,
    here_result,
    panel,  # noqa: F401
)


def test_local_pad_recomposes_quotes_without_writing_the_global_profile(
    delayed: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # noqa: F811
    found = delayed.panel
    saved: list[tuple[Any, ...]] = []
    monkeypatch.setattr(delayed.main, "_persist", lambda *args: saved.append(args))
    found.data["markets"] = [
        markets.Market(1, "Large", "Coriolis", "L", seen_at=STAMP),
        markets.Market(2, "Medium", "Outpost", "M", seen_at=STAMP),
    ]
    found.data["listings"] = [
        markets.Listing(1, "platinum", 100, demand=20, seen_at=STAMP),
        markets.Listing(2, "platinum", 200, demand=20, seen_at=STAMP),
    ]
    monkeypatch.setattr(found, "_now", lambda: NOW)
    price = lambda: next(line.sell.price for line in found.lines if line.commodity == "platinum")  # noqa: E731
    found._compose()
    assert found._effective_pad() == "L"
    assert price() == 100
    found.pad_box.setCurrentIndex(found.pad_box.findData("M"))
    assert found._effective_pad() == "M"
    assert price() == 200
    assert found.data["required_pad"] == "L"
    assert found.around is None
    found.pad_box.setCurrentIndex(found.pad_box.findData("all"))
    assert found._effective_pad() is None
    assert found.data["required_pad"] == "L"
    found.pad_box.setCurrentIndex(found.pad_box.findData("global"))
    assert found._effective_pad() == "L"
    assert price() == 100
    assert saved == []


def test_late_nearby_reply_cannot_cross_pad_context(delayed: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    found, main = delayed.panel, delayed.main
    calls: list[str | None] = []

    def elsewhere(
        address: int, radius: int, *, cached: bool = False, force: bool = False, required_pad_override: str | None = "L"
    ) -> markets.Around | None:
        calls.append(required_pad_override)
        if cached:
            return None
        return replace(around(), address=address, radius=radius, required_pad=required_pad_override)

    monkeypatch.setattr(main.engine, "markets_around", elsewhere, raising=False)
    found.pad_box.setCurrentIndex(found.pad_box.findData("M"))
    old = delayed.requests[-1][1]()
    assert old.context.pad == "M" and calls[-1] == "M"
    found.pad_box.setCurrentIndex(found.pad_box.findData("L"))
    assert found.around is None
    found._apply_around(old)
    assert found.around is None
    current = delayed.requests[-1][1]()
    assert current.context.pad == "L" and calls[-1] == "L"
    found._apply_around(current)
    assert found.around is current.around and found.around.required_pad == "L"


def test_nearby_sheet_cache_keeps_pad_choices_separate(delayed: Any) -> None:  # noqa: F811
    found = delayed.panel
    cache = SheetCache()
    key = ProjectionKey(42, "synthetic")
    found.set_cache(cache, lambda: key)
    found._cache_key = key
    found._here_source_revision = cache.source_revision(42, "markets:here")
    found._around_source_revision = cache.source_revision(42, found._around_section(50))
    found._retain_here()
    found._retain_around()
    assert cache.get(key, "markets:around:50").value.required_pad == "L"
    found.pad_box.setCurrentIndex(found.pad_box.findData("M"))
    current = found._market_context(around=True)
    found._apply_around(_AroundResult(current, replace(around(), required_pad="M")))
    assert cache.get(key, "markets:around:50:pad:M").value.required_pad == "M"
    assert cache.get(key, "markets:around:50").value.required_pad == "L"


def test_navigating_to_another_system_returns_to_the_global_setting(delayed: Any) -> None:  # noqa: F811
    found = delayed.panel
    found.pad_box.setCurrentIndex(found.pad_box.findData("M"))
    assert found._pad_choice == "M"
    found.show_system(43, "Other")
    assert found._pad_choice == "global"
    assert found.pad_box.currentData() == "global"


def test_changed_global_pad_discards_old_nearby_offers(delayed: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    found = delayed.panel
    settings = SimpleNamespace(required_pad="L")
    monkeypatch.setattr(delayed.main.engine, "settings", settings, raising=False)
    old = delayed.elsewhere()
    assert found.around.required_pad == "L"
    settings.required_pad = "M"
    found.show_system(42, "Synthetic")
    assert found.around is None
    found._apply_around(old)
    assert found.around is None


def test_global_pad_is_captured_before_background_work(delayed: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    found, main = delayed.panel, delayed.main
    settings = SimpleNamespace(required_pad="L")
    monkeypatch.setattr(main.engine, "settings", settings, raising=False)
    received: list[str | None] = []

    def elsewhere(address: int, radius: int, *, force: bool, required_pad_override: str | None) -> markets.Around:
        received.append(required_pad_override)
        return replace(around(), address=address, radius=radius, required_pad=required_pad_override)

    monkeypatch.setattr(main.engine, "markets_around", elsewhere, raising=False)
    found.request_around(force=True)
    compute = delayed.requests[-1][1]
    settings.required_pad = "M"
    result = compute()
    assert received == ["L"]
    found.show_system(42, "Synthetic")
    settings.required_pad = "L"
    found.show_system(42, "Synthetic")
    assert found._here_pending
    found._apply_around(result)
    assert found.around is None and found._here_pending


def test_global_pad_change_while_here_is_pending_restarts_and_rejects_old_reply(
    delayed: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found, main = delayed.panel, delayed.main
    settings = SimpleNamespace(required_pad="L")
    monkeypatch.setattr(main.engine, "settings", settings, raising=False)
    old = delayed.here()
    assert found._here_pending
    settings.required_pad = "M"
    assert not found._apply_here(old)
    assert found._here_pending
    current = delayed.requests[-1][1]()
    assert current.context.pad == "M"
    assert found._apply_here(current)
    assert not found._here_pending
    assert found.around is current.around and found.around.required_pad == "M"


def test_missing_engine_settings_uses_the_received_pad_without_inventing_a_ship(delayed: Any) -> None:  # noqa: F811
    found, main = delayed.panel, delayed.main
    del main.engine.settings
    assert found._global_pad() == "L"
    assert found._effective_pad() == "L"
    found.pad_box.setCurrentIndex(found.pad_box.findData("M"))
    assert found._effective_pad() == "M"
    found.pad_box.setCurrentIndex(found.pad_box.findData("global"))
    assert found._effective_pad() == "L"


def test_global_pad_change_revokes_delayed_offer_and_station_actions(
    delayed: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found, main = delayed.panel, delayed.main
    settings = SimpleNamespace(required_pad="L")
    monkeypatch.setattr(main.engine, "settings", settings, raising=False)
    row = next(row for row in range(found.table.rowCount()) if found.table.row_key(row) == "lithium")
    old_action = found._resolve_elsewhere(row, "sell")[0]
    writes: list[Any] = []
    monkeypatch.setattr(main.engine, "set_markets_excluded", lambda *args: writes.append(args))
    settings.required_pad = "M"
    assert not found._valid_elsewhere(old_action)
    market_id = found.data["markets"][0].market_id
    found._market_toggled(42, market_id, False)
    assert not writes
    QApplication.processEvents()
    assert found._here_pending


def test_local_pad_choice_during_deferred_global_revalidation_keeps_a_read_pending(
    delayed: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found, main = delayed.panel, delayed.main
    settings = SimpleNamespace(required_pad="L")
    monkeypatch.setattr(main.engine, "settings", settings, raising=False)
    row = next(row for row in range(found.table.rowCount()) if found.table.row_key(row) == "lithium")
    old_action = found._resolve_elsewhere(row, "sell")[0]
    settings.required_pad = "M"
    assert not found._valid_elsewhere(old_action)
    assert found._pad_refresh_due and not found._cache_commands_current
    found.pad_box.setCurrentIndex(found.pad_box.findData("S"))
    assert found._here_pending and not found._pad_refresh_due
    assert found._sheet_cache is None and not found._commands_current()
    request_count = len(delayed.requests)
    QApplication.processEvents()
    assert found._here_pending and len(delayed.requests) == request_count
    here_request = next(request for request in reversed(delayed.requests) if request[0] == "markets")
    result = here_request[1]()
    assert result.context.pad == "S"
    assert found._apply_here(result)
    assert found._cache_commands_current and not found._here_pending


def test_pad_control_and_explanation_remain_visible_at_common_widths(panel: Any) -> None:  # noqa: F811
    main, found, language, _mode = panel
    for width in (944, 1520, 1920):
        main.resize(width, 800)
        QApplication.processEvents()
        for widget in (found.pad_label, found.pad_box, found.pad_note):
            origin = widget.mapTo(main, QPoint(0, 0))
            assert widget.isVisible() and 0 <= origin.x() and 0 <= origin.y()
            assert origin.x() + widget.width() <= main.width()
            assert origin.y() + widget.height() <= main.height()
        assert found.pad_label.buddy() is found.pad_box
        assert found.pad_box.currentData() == "global"
        assert "L" in found.pad_box.itemText(0)
        assert found.pad_note.text()
    if language == "en":
        assert found.pad_box.itemText(found.pad_box.findData("all")) == "All pads"
        assert "does not specify a ship" in found.pad_note.text()
    else:
        assert found.pad_box.itemText(found.pad_box.findData("all")) == "Tous les pads"
        assert "ne précise pas de vaisseau" in found.pad_note.text()


def test_native_pad_gesture_keeps_focus_and_scroll_at_944_and_font12(
    panel: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:  # noqa: F811
    main, found, language, mode = panel
    app = QApplication.instance()
    old_font = app.font()
    initial = copy.deepcopy(found.data)
    app.setFont(QFont("Segoe UI", 12))
    try:
        found = MarketsPanel(main, lambda name: name)
        main.setCentralWidget(found)
        found.address = 42
        assert found._apply_here(here_result(found, initial, around()))
        main.resize(944, 800)
        main.activateWindow()
        found.data["hold"] = {f"synthetic_{index:02d}": 1 for index in range(60)}
        monkeypatch.setattr(
            main.engine,
            "markets_around",
            lambda address, radius, *, force=False, required_pad_override=None, **kwargs: replace(
                around(), address=address, radius=radius, required_pad=required_pad_override
            ),
            raising=False,
        )
        found._compose()
        found._render()
        app.processEvents()
        assert found.pad_box.font().pointSize() == 12
        assert found.pad_note.font().pointSize() == 12
        assert main.width() == 944
        global_text = "Global setting: L" if language == "en" else "Réglage global : L"
        assert found.pad_box.currentText() == global_text
        assert found.pad_box.fontMetrics().horizontalAdvance(global_text) <= found.pad_box.width() - 25
        for widget in (
            found.pad_label,
            found.pad_box,
            found.scope_box,
            found.radius_box,
            found.recompute,
            found.tools.filter_edit,
            found.tools.columns_button,
            found.pad_note,
        ):
            origin = widget.mapTo(main, QPoint(0, 0))
            assert widget.isVisible() and origin.x() >= 0 and origin.y() >= 0
            assert origin.x() + widget.width() <= main.width()
            assert origin.y() + widget.height() <= main.height()
        assert found.table.rowCount() >= 60
        found.table.setCurrentCell(25, 0)
        found.table.verticalScrollBar().setValue(found.table.verticalScrollBar().maximum() // 2)
        old_row = found.table.row_key(found.table.currentRow())
        old_scroll = found.table.verticalScrollBar().value()
        assert old_scroll > 0
        found.pad_box.setFocus()
        app.processEvents()
        assert found.pad_box.hasFocus()
        QTest.keyClick(found.pad_box, Qt.Key.Key_Down)
        app.processEvents()
        assert found.pad_box.currentData() == "S"
        assert found.pad_box.hasFocus()
        assert found.table.row_key(found.table.currentRow()) == old_row
        assert found.table.verticalScrollBar().value() == old_scroll
        assert main.grab().save(str(tmp_path / f"{language}_{mode}.png"))
        QTest.keyClick(found.pad_box, Qt.Key.Key_End)
        app.processEvents()
        assert found.pad_box.currentData() == "all"
        monkeypatch.setattr(main.engine, "settings", SimpleNamespace(required_pad=None), raising=False)
        QTest.keyClick(found.pad_box, Qt.Key.Key_Home)
        found._update_pad_label()
        app.processEvents()
        assert found.pad_box.currentData() == "global"
        unknown = "Global setting: unknown" if language == "en" else "Réglage global : inconnu"
        assert found.pad_box.currentText() == unknown
        assert found.pad_box.fontMetrics().horizontalAdvance(unknown) <= found.pad_box.width() - 25
    finally:
        app.setFont(old_font)


@pytest.mark.parametrize("language", ("fr", "en"))
@pytest.mark.parametrize(
    "side,column",
    (
        ("sell", markets_view.SELL_ELSE),
        ("buy", markets_view.BUY_ELSE),
        ("all", markets_view.SELL_ELSE),
        ("all", markets_view.BUY_ELSE),
    ),
)
def test_nearby_and_folded_market_help_describes_the_selected_pad(language: str, side: str, column: str) -> None:
    previous = i18n.current()
    i18n.install(language)
    try:
        table = markets_view.table([], around(), side=side, ores=False, means={}, now=NOW, max_age_hours=720)
        help_text = table["column_help"][table["columns"].index(column)]
        old_help = i18n.tr(markets_view.OLD_TOGGLE_TIP).format("30 d")
        if language == "en":
            assert "selected pad" in help_text and "your ship" not in help_text
            assert "selected size" in old_help and "your ship" not in old_help
        else:
            assert "pad choisi" in help_text and "ton vaisseau" not in help_text
            assert "taille choisie" in old_help and "ton vaisseau" not in old_help
    finally:
        i18n.install(previous)
