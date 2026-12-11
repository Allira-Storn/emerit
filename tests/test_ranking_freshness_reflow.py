# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""First-paint profile reflow through the complete native bar, without window hosts."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QTableWidget, QTabWidget, QVBoxLayout, QWidget

from emerit import checks, i18n, market_selection, rank_prose, ship_role_reader, ship_roles, terms
from emerit.app import qt, theme
from emerit.rules import load_rules
from tests.test_role_profile_view import snapshot

NOW = datetime(2026, 9, 14, 20, tzinfo=UTC)
ADMITTED_ABSENT = ship_role_reader.Snapshot(ship_roles.RoleDocument(), (), (), "synthetic-admitted-absent")


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def _apply_palette(app: QApplication, dark: bool) -> None:
    received = theme.DARK if dark else theme.LIGHT
    palette = QPalette()
    roles = {
        "Window": received.card,
        "WindowText": received.text,
        "Base": received.card,
        "AlternateBase": received.stripe,
        "Button": received.card,
        "ButtonText": received.text,
        "Text": received.text,
        "BrightText": received.danger,
        "Highlight": received.accent,
        "HighlightedText": theme.ink_on(received.accent),
        "ToolTipBase": received.card,
        "ToolTipText": received.text,
        "Link": received.accent,
        "LinkVisited": received.accent,
        "PlaceholderText": received.muted,
        "Light": received.table_head,
        "Midlight": received.stripe,
        "Dark": received.border,
        "Mid": received.border,
        "Shadow": received.border,
        "Accent": received.accent,
    }
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive, QPalette.ColorGroup.Disabled):
        for name, value in roles.items():
            palette.setColor(group, getattr(QPalette.ColorRole, name), QColor(value))
    app.setPalette(palette)


@pytest.fixture(params=[False, True], ids=["light", "dark"])
def native_app(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    monkeypatch.setattr(qt, "datetime", FixedDatetime)
    app = QApplication.instance() or QApplication([])
    previous_font, previous_palette = QFont(app.font()), QPalette(app.palette())
    previous_language, previous_terms = i18n.current(), terms.current()
    app.setFont(QFont("Segoe UI", 9))
    _apply_palette(app, request.param)
    try:
        yield app
    finally:
        app.setFont(previous_font)
        app.setPalette(previous_palette)
        i18n.install(previous_language)
        terms.install(previous_terms)


class ProfileHost(QWidget):
    # Exercise the native builder and show methods on a lightweight receiver.
    _build_destinations_profile = qt.MainWindow._build_destinations_profile
    _retire_profile_roles_read = qt.MainWindow._retire_profile_roles_read
    _request_profile_roles = qt.MainWindow._request_profile_roles
    _profile_state = qt.MainWindow._profile_state
    _show_profile = qt.MainWindow._show_profile
    _show_freshness = qt.MainWindow._show_freshness
    _show_recompute = qt.MainWindow._show_recompute
    _set_global_return_available = qt.MainWindow._set_global_return_available
    _show_local_global_status = qt.MainWindow._show_local_global_status

    def open_profile_editor(self) -> None:
        raise AssertionError("This probe does not open an editor")

    def apply_profile(self, values: Any) -> None:
        raise AssertionError("This probe does not write a profile")

    def _profile_applied(self, receipt: object) -> None:
        raise AssertionError("This profile-only probe must not receive a profile write")

    def recompute_destinations(self) -> None:
        self.clicks.append(True)

    def open_mineral_search(self) -> None:
        raise AssertionError("This profile-only probe does not open the mineral search")

    def open_rare_nearby(self) -> None:
        raise AssertionError("This profile-only probe does not open the rare search")

    def calculate_local_ranking(self) -> None:
        raise AssertionError("This profile-only probe does not calculate a local ranking")

    def show_global_ranking(self) -> None:
        raise AssertionError("This profile-only probe does not change the displayed ranking")


def _native_profile(app: QApplication, language: str) -> tuple[QWidget, ProfileHost]:
    i18n.install(language)
    terms.install("fr")
    host = ProfileHost()
    host.clicks = []
    host._local_stopping = False
    host._global_admission = None
    host.engine = SimpleNamespace(
        clock=lambda: NOW,
        power="Arissa Lavigny-Duval",
        activities=frozenset({"sell_mined_resources"}),
        mining_methods=frozenset({"laser"}),
        mining_capacity=None,
        profile_reference="",
        settings=SimpleNamespace(required_pad=None, jobs_enabled=False),
        reference_info=lambda: {"name": "Kamadhenu", "mode": "profil", "known": True},
        mining_ship=lambda: None,
        ranking_prose=lambda: rank_prose.RankProseContext(i18n.lang(language), "fr"),
        ranking_job_state=lambda: {"declared": False, "jobs_enabled": False, "available": False},
        role_snapshot=lambda: ADMITTED_ABSENT,
    )
    host.rules = load_rules()
    host._market_selection_stamp = "synthetic-current-selection"
    column = QVBoxLayout(host)
    host._build_destinations_profile(column)
    host.below = QLabel("Synthetic destination content below the native profile")
    column.addWidget(host.below)
    column.addWidget(QTableWidget(20, 5), 1)
    shell = QWidget()
    outer = QVBoxLayout(shell)
    outer.addWidget(QLabel("Synthetic context and navigation"))
    tabs = QTabWidget()
    tabs.addTab(host, "Synthetic Destinations")
    outer.addWidget(tabs, 1)
    shell.resize(944, 800)
    shell.show()
    _dispatch_and_capture(app, shell)
    return shell, host


def _dispatch_and_capture(app: QApplication, shell: QWidget) -> None:
    # One dispatch and the native capture stimulus. No heightForWidth query
    # precedes this call, and no extra drains are used to make a check pass.
    app.processEvents()
    shell.grab()


def _grow_after_fill(app: QApplication, shell: QWidget, host: ProfileHost) -> None:
    for widget in (host, *host.findChildren(QWidget)):
        grown = QFont(widget.font())
        grown.setPointSizeF(max(12, grown.pointSizeF()))
        widget.setFont(grown)
        before = widget.styleSheet()
        after = re.sub(
            r"(\bfont-size\s*:\s*)[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:pt|px)\b",
            lambda match, font=grown: match.group(1) + f"{font.pointSizeF():g}pt",
            before,
            flags=re.IGNORECASE,
        )
        if after != before:
            widget.setStyleSheet(after)
    _dispatch_and_capture(app, shell)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_profile_commands_stay_in_place_as_fleet_arrives_during_recalculation(native_app, language, conn, settings):
    shell, host = _native_profile(native_app, language)
    try:
        fleet = snapshot(conn, settings)
        job = {"requested": "journals", "available": True, "running": False}
        host.engine.settings.jobs_enabled = True
        host.engine.ranking_job_state = lambda: job
        host._ranking_display_state = "unavailable"
        host._global_admission = {"state": "unavailable", "read_failed": True, "admission_only": True}
        for width in (1920, 1520, 944):
            shell.resize(width, 800)
            job["running"] = False
            host.engine.role_snapshot = lambda: None
            host._show_profile()
            pending_summary = host.profile_summary.text()
            host._show_freshness()
            _dispatch_and_capture(native_app, shell)
            controls = (host.profile_button, host.local_ranking_button, host.freshness)
            before = [w.mapTo(host, QPoint(0, 0)) for w in controls]
            assert not host.recompute_button.isEnabled()
            assert host.recompute_button.isHidden() and host.local_global_status.isHidden()
            short_height = host.freshness.height()
            job["running"] = True
            host.engine.role_snapshot = lambda: fleet
            host._show_profile()
            assert len(host.profile_summary.text()) > len(pending_summary)
            host._show_freshness()
            _dispatch_and_capture(native_app, shell)
            assert not host.recompute_button.isEnabled()
            assert [w.mapTo(host, QPoint(0, 0)) for w in controls] == before
            assert short_height <= host.local_ranking_button.height() + 6
            assert host.freshness.height() <= host.local_ranking_button.height() + 6
            assert not host.profile_warning.isVisible()
            assert host.freshness.text() == i18n.tr("Recalcul en cours")
            _assert_geometry(shell, host, host.freshness.text(), manual=False)
        job.update(running=False, requested=None, due_at="later")
        host._show_freshness()
        assert host.recompute_button.isEnabled() and host.recompute_button.isVisibleTo(shell)
    finally:
        _close(native_app, shell)


def _five_facts(host: ProfileHost) -> str:
    host._last_run = {
        "generated_at": (NOW - timedelta(hours=43)).isoformat(),
        "parameters": {
            "prose_version": 1,
            "terms": "fr",
            checks.PARAMETER: checks.SIGNATURE,
            market_selection.PARAMETER: "synthetic-old-selection",
        },
        "candidate_count": 4,
    }
    host._table_error = "Synthetic read failure"
    host._show_freshness()
    return host.freshness.text()


def _needed_height(label: QLabel) -> int:
    available = max(1, label.contentsRect().width() - 2 * label.margin())
    return (
        QFontMetrics(label.font())
        .boundingRect(0, 0, available, 10000, int(Qt.TextFlag.TextWordWrap), label.text())
        .height()
    )


class PaintRecorder(QObject):
    def __init__(self, host: ProfileHost):
        super().__init__(host)
        self.host = host
        self.records: list[dict[str, Any]] = []
        host.freshness.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Paint:
            host = self.host
            pair_bottom = host.freshness_pair.mapTo(host.profile_bar, QPoint(0, 0)).y() + host.freshness_pair.height()
            bar_bottom = host.profile_bar.mapTo(host, QPoint(0, 0)).y() + host.profile_bar.height()
            self.records.append(
                {
                    "text": host.freshness.text(),
                    "height": host.freshness.height(),
                    "needed": _needed_height(host.freshness),
                    "pair_bottom": pair_bottom,
                    "bar_height": host.profile_bar.height(),
                    "bar_bottom": bar_bottom,
                    "below_top": host.below.mapTo(host, QPoint(0, 0)).y(),
                }
            )
        return False


def _assert_first_paint(recorder: PaintRecorder, text: str) -> None:
    assert recorder.records
    first = recorder.records[0]
    assert first["text"] == text
    assert first["height"] >= first["needed"]
    assert first["bar_height"] >= first["pair_bottom"]
    assert first["below_top"] >= first["bar_bottom"]


def _assert_geometry(shell: QWidget, host: ProfileHost, text: str, *, manual: bool = True) -> None:
    label, holder, bar, button = host.freshness, host.freshness_pair, host.profile_bar, host.recompute_button
    assert label.text() == text and label.textFormat() == Qt.TextFormat.PlainText
    assert label.wordWrap() and label.hasHeightForWidth()
    assert label.height() >= _needed_height(label)
    assert bar.height() >= bar.layout().heightForWidth(bar.width())
    assert bar.objectName() == "profileBar" and "QFrame#profileBar" in bar.styleSheet()
    assert holder.width() <= bar.contentsRect().width()
    assert holder.mapTo(bar, QPoint(0, 0)).y() + holder.height() <= bar.height()
    assert button.isVisibleTo(shell) == manual
    if manual:
        assert button.width() == button.sizeHint().width() and holder.rect().contains(button.geometry())
    assert host.below.mapTo(host, QPoint(0, 0)).y() >= bar.mapTo(host, QPoint(0, 0)).y() + bar.height()


def _close(app: QApplication, shell: QWidget) -> None:
    shell.close()
    shell.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_native_profile_reserves_five_facts_before_first_paint(native_app: QApplication, language: str) -> None:
    shell, host = _native_profile(native_app, language)
    try:
        _grow_after_fill(native_app, shell, host)
        recorder = PaintRecorder(host)
        text = _five_facts(host)
        assert len(text.removeprefix("⚠ ").split(" · ")) == 5
        _dispatch_and_capture(native_app, shell)
        _assert_first_paint(recorder, text)
        _assert_geometry(shell, host, text)
        heights = [host.profile_bar.height()]
        for width in (1520, 944):
            recorder.records.clear()
            shell.resize(width, 800)
            _dispatch_and_capture(native_app, shell)
            _assert_first_paint(recorder, text)
            _assert_geometry(shell, host, text)
            heights.append(host.profile_bar.height())
        assert heights[0] == heights[-1]
        host.engine.settings.jobs_enabled = True
        host._show_recompute()
        host.recompute_button.setFocus(Qt.FocusReason.OtherFocusReason)
        QTest.keyClick(host.recompute_button, Qt.Key.Key_Space)
        assert host.clicks == [True]
    finally:
        _close(native_app, shell)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_native_profile_shrinks_after_five_facts_before_first_paint(native_app: QApplication, language: str) -> None:
    shell, host = _native_profile(native_app, language)
    try:
        _grow_after_fill(native_app, shell, host)
        short_text, short_height = host.freshness.text(), host.profile_bar.height()
        recorder = PaintRecorder(host)
        text = _five_facts(host)
        _dispatch_and_capture(native_app, shell)
        _assert_first_paint(recorder, text)
        assert host.profile_bar.height() > short_height
        recorder.records.clear()
        host._last_run, host._table_error = None, None
        host._show_freshness()
        _dispatch_and_capture(native_app, shell)
        _assert_first_paint(recorder, short_text)
        _assert_geometry(shell, host, short_text)
        assert host.profile_bar.height() == short_height
    finally:
        _close(native_app, shell)
