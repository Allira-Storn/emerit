# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native system-sheet overflow, recap allocation and address-bound scroll resets."""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from emerit import i18n, strategy, terms
from emerit.app import engine as engine_module
from emerit.app import ground_qt, markets_qt, present, qt, system_sheet
from emerit.config import Settings
from emerit.storage import db, repo
from tests import test_tracking as tracking_cases

NOW = tracking_cases.NOW


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def _settle() -> None:
    for _ in range(12):
        QApplication.processEvents()


class FirstPaint(QObject):
    """Observe the first native label paint without changing its allocation."""

    def __init__(self, label: Any) -> None:
        super().__init__(label)
        self.frames: list[tuple[int, int, int, int]] = []
        label.installEventFilter(self)

    def eventFilter(self, watched: Any, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Paint and not self.frames:
            window = watched.window()
            self.frames.append(
                (window.width(), window.height(), watched.height(), watched.heightForWidth(watched.width()))
            )
        return False


@pytest.fixture(autouse=True)
def _fixed_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also usable as a pytest plugin for the unchanged loading witnesses."""
    for module in (engine_module, qt, markets_qt, ground_qt):
        monkeypatch.setattr(module, "datetime", FixedDatetime)
    for name in ("tests.test_here_screen", "tests.test_sheet_loading"):
        if name in sys.modules:
            monkeypatch.setattr(sys.modules[name], "datetime", FixedDatetime)
    monkeypatch.setattr(markets_qt.MarketsPanel, "_now", lambda self: NOW)
    fixed_time = SimpleNamespace(monotonic=lambda: 1000.0, perf_counter=time.perf_counter)
    monkeypatch.setattr(system_sheet, "time", fixed_time)
    monkeypatch.setattr(qt, "time", fixed_time)


@pytest.fixture(params=[("fr", "light"), ("en", "dark")])
def window(request: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    app = QApplication.instance()
    assert app is not None
    previous_palette = QPalette(app.palette())
    previous_font = QFont(app.font())
    language, mode = request.param
    palette = QPalette(previous_palette)
    palette.setColor(QPalette.ColorRole.Window, QColor("#ffffff" if mode == "light" else "#202020"))
    app.setPalette(palette)
    app.setFont(QFont("Segoe UI", 9))
    i18n.install(language)
    terms.install(language)
    settings = replace(settings, jobs_enabled=False, offline_mode=True, update_check=False)
    conn = tracking_cases._prepare(settings)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, strategy.FACTION_META_KEY, tracking_cases.VALE)
    repo.set_meta(conn, repo.SQUADRON_META_KEYS["name"], "Synthetic H Squadron")
    repo.set_meta(conn, repo.SQUADRON_META_KEYS["faction"], tracking_cases.VALE)
    repo.set_system_factions(
        conn,
        tracking_cases.LHS,
        [{"name": tracking_cases.VALE, "influence": 0.45, "allegiance": "Empire"}],
        "2026-09-29T11:00:00Z",
        "journal",
    )
    repo.upsert_body(
        conn,
        tracking_cases.LHS,
        "Aster 42",
        3,
        "Aster 42 3",
        "Rocky body",
        "rocky",
        True,
        1200.0,
        0.12,
        "2026-09-29T11:00:00Z",
        "journal",
    )
    conn.execute("COMMIT")
    conn.close()
    engine = engine_module.AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.live.feed_events(tracking_cases._journal())
    engine.live.feed_events(
        [
            {
                "timestamp": "2026-09-29T12:00:00Z",
                "event": "Location",
                "StarSystem": "Aster 42",
                "SystemAddress": tracking_cases.LHS,
                "Docked": False,
            }
        ]
    )
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    main.coalesce.stop()
    main.guide.timer.stop()
    main.resize(944, 800)
    try:
        yield main
    finally:
        main.timer.stop()
        main.stop_views()
        engine.unsubscribe(main.bridge.event.emit)
        main.quitting = True
        main.close()
        engine.stop()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _settle()
        app.setPalette(previous_palette)
        app.setFont(previous_font)
        i18n.install("fr")
        terms.install("fr")


def _grow_recap(owner: Any) -> None:
    for name in ("here_total", "here_lines", "here_last", "here_recap_live"):
        label = getattr(owner, name)
        before = QFont(label.font())
        grown = QFont(before)
        grown.setPointSizeF(max(12, before.pointSizeF()))
        label.setFont(grown)
        assert label.font().weight() == before.weight()
        assert label.font().pointSizeF() >= max(12, before.pointSizeF())


def _assert_recap(owner: Any) -> None:
    scroll = owner._guide_scroll
    assert scroll.horizontalScrollBar().maximum() == 0
    assert scroll.verticalScrollBar().value() == 0
    for name in ("here_total", "here_lines", "here_last", "here_recap_live"):
        label = getattr(owner, name)
        if label.isVisible():
            assert label.height() >= label.heightForWidth(label.width()), (name, label.geometry(), label.text())
            top = label.mapTo(scroll.viewport(), QPoint(0, 0)).y()
            assert top >= 0 and top + label.height() <= scroll.viewport().height(), name


@pytest.mark.parametrize("window", [("fr", "light"), ("fr", "dark"), ("en", "light"), ("en", "dark")], indirect=True)
def test_local_rule_selector_and_all_facet_labels_fit_the_window(window):
    owner = window.consulted
    window.open_system(tracking_cases.LHS, "Aster 42", facet="rules", allow_enrichment=False)
    window.show()
    selector = owner.activity_selector
    assert selector.pages
    for width in (944, 1536, 1920):
        window.resize(width, 900)
        _settle()
        bar = owner.facet_bar
        assert window.width() == width and bar.tabRect(bar.count() - 1).right() < bar.width()
        assert bar.tabText(bar.currentIndex()) == i18n.tr(present.FACET_LABELS["rules"])
        assert selector.isVisible() and selector.box.accessibleName() == i18n.tr("Activité")
        assert all(
            selector.box.fontMetrics().horizontalAdvance(page.label) + 38 <= selector.box.width()
            for page in selector.pages.values()
        )
        assert owner.facet_texts["rules"].horizontalScrollBar().maximum() <= 2


def test_returning_to_an_open_sheet_after_midnight_retires_yesterdays_merits(window):
    engine = window.engine
    award = next(event for event in tracking_cases._journal() if event["event"] == "PowerplayMerits")
    local_day = datetime.fromisoformat(award["timestamp"]).astimezone().date()
    midnight = datetime.combine(local_day + timedelta(days=1), datetime.min.time()).astimezone(UTC)
    moment = [midnight - timedelta(seconds=1)]
    engine.clock = lambda: moment[0]
    window.open_system(tracking_cases.LHS, "Aster 42", facet="mining", allow_enrichment=False)
    panel = window.consulted
    panel.here_period_box.setCurrentIndex(panel.here_period_box.findData("today"))
    old = panel.here_total.text()
    assert "46" in old
    window.tabs.setCurrentWidget(window.candidates_page)
    moment[0] = midnight + timedelta(seconds=1)
    window.tabs.setCurrentWidget(panel)
    expected = present.here_summary(engine.activity_here("today", tracking_cases.LHS))
    assert panel.here_total.text() == expected["empty"] and panel.here_total.text() != old


def test_native_overflow_keeps_recap_and_context_at_compact_first_paint(
    window: Any, monkeypatch: pytest.MonkeyPatch, request: Any
) -> None:
    owner = window.consulted
    window.open_system(tracking_cases.LHS, "Aster 42", facet="mining", allow_enrichment=False)
    owner.readings_toggle.setChecked(False)
    owner.refresh_here(force=True)
    data = window.engine.activity_here(owner.here_period(), owner.guide_address)
    expected = present.here_summary(data)
    assert owner._here_key[:2] == (tracking_cases.LHS, "tick")
    assert owner.here_lines.text() and owner.here_last.text()
    _grow_recap(owner)
    first = FirstPaint(owner.here_lines)
    window.show()
    _settle()
    assert first.frames and first.frames[0][:2] == (944, 800)
    assert first.frames[0][2] >= first.frames[0][3], first.frames
    request.node.user_properties.append(("first_paint_window_allocated_required", repr(first.frames[0])))
    assert (window.width(), window.height()) == (944, 800)
    assert owner.here_total.text() == expected["total"]
    _assert_recap(owner)

    scroll, body, splitter = owner._guide_scroll, owner._guide_body, owner.here_splitter
    public = window.engine.activity_payload("tick")
    conn = db.connect_readonly(window.engine.settings.db_path)
    raw = {
        name: [tuple(row) for row in conn.execute(f"SELECT * FROM {name}")]
        for name in (
            "journal_events",
            "system_visits",
            "mining_sessions",
            "sales",
            "pp_observations",
            "source_requests",
        )
    }
    conn.close()
    assert raw["source_requests"] == []
    for facet in present.SHEET_FACETS:
        owner.show_facet(facet)
        _settle()
        assert (window.width(), window.height()) == (944, 800)
        assert owner._guide_scroll is scroll and owner._guide_body is body and owner.here_splitter is splitter
        _assert_recap(owner)

    # A current callback keeps the scroll; an old address cannot overwrite the admitted recap.
    bar = scroll.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(min(25, bar.maximum()))
    previous = bar.value()
    owner._apply_here(data)
    _grow_recap(owner)
    _settle()
    assert bar.value() == min(previous, bar.maximum())
    old = {**data, "address": tracking_cases.HOME}
    text = owner.here_lines.text()
    owner._apply_here(old)
    _settle()
    assert owner.here_lines.text() == text and bar.value() == min(previous, bar.maximum())
    bar.setValue(bar.maximum())

    # Shrinking and re-expanding text uses the existing native LayoutRequest/resize path.
    tall = body.height()
    deep = bar.value()
    owner._show_recap({"total": "1", "lines": [], "last": "", "tip": ""})
    owner._apply_here_gauge(None)
    _settle()
    assert body.height() < tall
    assert bar.value() == min(deep, bar.maximum())
    bar.setValue(0)
    owner._apply_here(data)
    owner._apply_here_gauge(window.engine.here_gauge(tracking_cases.LHS))
    _grow_recap(owner)
    owner.here_total.setFont(QFont("Segoe UI", 14, owner.here_total.font().weight()))
    _grow_recap(owner)
    assert owner.here_total.font().pointSizeF() == 14
    _settle()
    _assert_recap(owner)
    for width, height in ((945, 800), (1520, 900), (1920, 1080), (944, 800)):
        window.resize(width, height)
        _settle()
        assert (window.width(), window.height()) == (width, height)
        _assert_recap(owner)
    window.tabs.setCurrentWidget(window.here)
    owner._apply_here(data)
    _grow_recap(owner)
    window.tabs.setCurrentWidget(owner)
    _settle()
    _assert_recap(owner)
    assert window.engine.activity_payload("tick") == public

    # Each native scroll receives its own PageDown; the document does not scroll the sheet.
    owner.show_facet("mining")
    browser = owner.facet_texts["mining"]
    owner._show_facet("mining", "".join(f"<p>Synthetic paragraph {i}</p>" for i in range(120)))
    _settle()
    assert browser.verticalScrollBar().maximum() > 0
    browser.setFocus()
    QTest.keyClick(browser, Qt.Key.Key_PageDown)
    _settle()
    assert browser.verticalScrollBar().value() > 0 and bar.value() == 0
    QTest.keyClick(bar, Qt.Key.Key_PageDown)
    _settle()
    assert bar.value() > 0
    bar.setValue(0)
    assert scroll.focusPolicy() == Qt.FocusPolicy.NoFocus

    # Native Tab reaches the already visible document without adding a focus stop.
    QApplication.setActiveWindow(window)
    owner.here_period_box.setFocus()
    for _ in range(30):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Tab)
        _settle()
        if QApplication.focusWidget() is browser:
            break
    assert QApplication.focusWidget() is browser
    top = browser.mapTo(scroll.viewport(), QPoint(0, 0)).y()
    assert top < scroll.viewport().height() and top + browser.height() > 0

    # A lower form field starts outside the outer viewport and is revealed by native Tab.
    window.open_system(tracking_cases.LHS, "Aster 42", facet="ground", allow_enrichment=False, ground_body="Aster 42 3")
    panel = owner.ground_panel
    panel.form_toggle.setChecked(True)
    _grow_recap(owner)
    _settle()
    bar.setValue(0)
    panel.form_scroll.verticalScrollBar().setValue(0)
    before_top = panel.note.mapTo(scroll.viewport(), QPoint(0, 0)).y()
    assert before_top >= scroll.viewport().height(), (before_top, scroll.viewport().height())
    panel.form_toggle.setFocus()
    assert panel.form_toggle.hasFocus()
    controls = {panel.form_frame, panel.entry_handle, *panel.form_frame.findChildren(QWidget)}
    visited = set()
    # Native Tab may visit every visible mineral, but must never escape or cycle before Note.
    while QApplication.focusWidget() is not panel.note:
        focused = QApplication.focusWidget()
        assert focused in controls and focused not in visited
        visited.add(focused)
        QTest.keyClick(focused, Qt.Key.Key_Tab)
        _settle()
    assert QApplication.focusWidget() is panel.note
    request.node.user_properties.append(("ground_native_tab_steps_to_note", len(visited)))
    request.node.user_properties.append(("ground_entry_control_population", len(controls)))
    request.node.user_properties.append(
        ("ground_visible_ore_checkboxes", sum(check.isVisible() for check in panel.ore_checks.values()))
    )
    shown_top = panel.note.mapTo(scroll.viewport(), QPoint(0, 0)).y()
    assert 0 <= shown_top and shown_top + panel.note.height() <= scroll.viewport().height()
    QTest.keyClicks(panel.note, "Synthetic draft")
    assert panel.note.text() == "Synthetic draft"
    panel.coordinates.setText("invalid coordinates")
    QTest.keyClick(panel.note, Qt.Key.Key_Tab)
    _settle()
    assert QApplication.focusWidget() is panel.save_button
    action_top = panel.save_button.mapTo(scroll.viewport(), QPoint(0, 0)).y()
    assert 0 <= action_top and action_top + panel.save_button.height() <= scroll.viewport().height()
    QTest.keyClick(panel.save_button, Qt.Key.Key_Backtab)
    _settle()
    assert QApplication.focusWidget() is panel.note
    QTest.keyClick(panel.note, Qt.Key.Key_Tab)
    QTest.keyClick(panel.save_button, Qt.Key.Key_Return)
    _settle()
    assert QApplication.focusWidget() is panel.coordinates
    error = panel.coordinates_field.readout
    assert error.text() and error.height() >= error.heightForWidth(error.width())
    error_top = error.mapTo(scroll.viewport(), QPoint(0, 0)).y()
    assert 0 <= error_top and error_top + error.height() <= scroll.viewport().height()
    assert panel.note.text() == "Synthetic draft"
    request.node.user_properties.append(
        ("ground_focus_before_after_error", repr((before_top, shown_top, error_top, scroll.viewport().height())))
    )

    # A real handle drag remains manual across native layout requests.
    handle = splitter.handle(1)
    start = handle.rect().center()
    QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(handle, start + QPoint(0, 25))
    QTest.mouseRelease(handle, Qt.MouseButton.LeftButton, pos=start + QPoint(0, 25))
    _settle()
    assert owner._here_narrow_moved
    manual = splitter.sizes()
    owner._schedule_fit_tasks()
    _settle()
    assert splitter.sizes() == manual

    # Observe the exact reset boundary while exercising all real loading mutations.
    calls: list[tuple[str, Any]] = []

    class Bar:
        def value(self) -> int:
            return bar.value()

        def setValue(self, value: int) -> None:  # noqa: N802 - Qt API
            calls.append(("reset", value))

    original_sync = owner._sync_busy

    def sync() -> None:
        original_sync()
        calls.append(("busy", owner._loading))

    with monkeypatch.context() as patches:
        patches.setattr(owner, "_guide_scroll", SimpleNamespace(verticalScrollBar=lambda: Bar()))
        patches.setattr(owner, "_sync_busy", sync)
        for address, reset in (
            (tracking_cases.LHS, False),
            (tracking_cases.HOME, True),
            (tracking_cases.HOME, False),
            (tracking_cases.LHS, True),
        ):
            calls.clear()
            owner._show_loading(address, "Renamed")
            assert calls == [("busy", (address, "Renamed"))] + ([("reset", 0)] if reset else [])
    assert owner._loading == (tracking_cases.LHS, "Renamed")
    assert owner.here_name.text() == "Renamed" and owner.here_copy.isEnabled()
    before_failure = (owner._loading, owner._document_navigation, owner.here_name.text(), bar.value())

    class BadAddress:
        def __int__(self) -> int:
            raise ValueError("synthetic rejected address")

    with pytest.raises(ValueError, match="synthetic rejected address"):
        owner._show_loading(BadAddress(), "Rejected")
    assert (owner._loading, owner._document_navigation, owner.here_name.text(), bar.value()) == before_failure
    assert owner.here_copy.isEnabled()
    conn = db.connect_readonly(window.engine.settings.db_path)
    after = {name: [tuple(row) for row in conn.execute(f"SELECT * FROM {name}")] for name in raw}
    conn.close()
    assert after == raw
