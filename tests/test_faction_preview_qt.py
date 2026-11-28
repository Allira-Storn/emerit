# SPDX-License-Identifier: GPL-3.0-or-later
"""Faction preview tickets, RAM returns and actual Qt gestures remain separate."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import i18n
from emerit.app.faction_preview import Presence, Snapshot

NOW = datetime(2026, 10, 26, 12, tzinfo=UTC)


def snapshot(typed):
    return Snapshot(
        typed,
        "received",
        f"SYNTH {typed.strip()}",
        (
            Presence(
                2**53 + 1,
                "SYNTH <&> System",
                "2026-10-26T10:00:00Z",
                "synthetic",
                datetime(2026, 10, 26, 10, tzinfo=UTC),
                7200.0,
            ),
            Presence(2, None, None, "synthetic", None, None),
        ),
        NOW,
    )


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication,
        QFormLayout,
        QGroupBox,
        QLineEdit,
        QMainWindow,
        QTabWidget,
        QVBoxLayout,
        QWidget,
    )

    from emerit.app.faction_preview_qt import VIEW_KEY, FactionPreviewMixin

    app = QApplication.instance() or QApplication([])
    hosts = []

    class ManualWorker:
        def __init__(self):
            self._stopping = False
            self.jobs = []

        def request(self, key, compute):
            assert key == VIEW_KEY
            self.jobs.append(compute)

    class Engine:
        def __init__(self):
            self.settings = SimpleNamespace(db_path=Path("SYNTHETIC-NOT-OPENED.sqlite3"))
            self.stop_event = threading.Event()
            self.reads = []
            self.reader = snapshot

        def squadron_faction_preview(self, typed, *, expected_settings, cancelled):
            assert expected_settings is self.settings
            self.reads.append((typed, threading.get_ident()))
            return self.reader(typed)

    class Host(FactionPreviewMixin, QMainWindow):
        def __init__(self, *, form=False):
            super().__init__()
            self.engine = Engine()
            self.settings = self.engine.settings
            self.quitting = False
            self.faction_views = ManualWorker()
            self._appliers = {}
            self.tabs = QTabWidget()
            self.settings_page = QWidget()
            self.settings_page.section = "squadron"
            layout = QVBoxLayout(self.settings_page)
            self.squadron_faction = QLineEdit("A")
            if form:
                group = QGroupBox()
                group.setMaximumWidth(760)
                fields = QFormLayout(group)
                fields.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
                fields.addRow("Synthetic faction", self.squadron_faction)
                fields.addRow(self._build_faction_preview())
                layout.addWidget(group)
                layout.addStretch(1)
            else:
                layout.addWidget(self.squadron_faction)
                layout.addWidget(self._build_faction_preview())
            self.tabs.addTab(self.settings_page, "Synthetic settings")
            self.tabs.addTab(QWidget(), "Synthetic other")
            self.setCentralWidget(self.tabs)
            self.resize(944, 650)
            self.show()
            app.processEvents()

        def deliver(self, result):
            self._appliers[VIEW_KEY](result)

        def finish(self):
            self.deliver(self.faction_views.jobs.pop(0)())
            app.processEvents()

    def make(*, form=False):
        i18n.install("fr")
        host = Host(form=form)
        hosts.append(host)
        return host

    yield SimpleNamespace(make=make, app=app, QTest=QTest, worker=ManualWorker, key=VIEW_KEY)
    for host in hosts:
        host._faction_preview_stopping = True
        host._sync_faction_preview(hidden=True)
        host.hide()
        host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    i18n.install("fr")


def test_preview_only_requests_on_exposure_and_a_finished_new_edit(ui):
    host = ui.make()
    assert host.engine.reads == []
    host._sync_faction_preview()
    assert len(host.faction_views.jobs) == 1 and host.engine.reads == []
    host._sync_faction_preview()
    assert len(host.faction_views.jobs) == 1
    host.finish()
    assert len(host.engine.reads) == 1
    host.squadron_faction.setText("New typed faction")
    assert host._faction_preview_snapshot is None and host.faction_preview_button.isHidden()
    assert host.faction_views.jobs == []
    host.squadron_faction.editingFinished.emit()
    assert len(host.faction_views.jobs) == 1
    host.finish()
    assert host._faction_preview_snapshot.typed == "New typed faction"


def test_long_received_name_keeps_its_full_height_in_the_settings_form(ui):
    host = ui.make(form=True)
    name = "Synthetic faction with a deliberately long canonical name " * 4
    host.engine.reader = lambda typed: replace(snapshot(typed), resolved=name)
    host._sync_faction_preview()
    host.finish()
    for _ in range(4):
        ui.app.processEvents()
        ui.QTest.qWait(5)
    label = host.faction_preview_name
    needed = label.heightForWidth(label.width())
    assert label.text().endswith(name)
    assert label.height() >= needed, {"width": label.width(), "height": label.height(), "needed": needed}


def test_received_result_survives_tab_return_relabel_and_opening_without_another_reader(ui):
    from PySide6.QtCore import Qt

    host = ui.make()
    host._sync_faction_preview()
    host.finish()
    received = host._faction_preview_snapshot
    host.tabs.setCurrentIndex(1)
    host._sync_faction_preview()
    host.tabs.setCurrentIndex(0)
    host._sync_faction_preview()
    assert host._faction_preview_snapshot is received and len(host.engine.reads) == 1
    i18n.install("en")
    host._render_faction_preview()
    assert host.faction_preview_name.text() == "Faction found in local data: SYNTH A"
    host.squadron_faction.setFocus()
    ui.app.processEvents()
    ui.QTest.mouseClick(host.faction_preview_button, Qt.MouseButton.LeftButton)
    ui.app.processEvents()
    dialog = host._faction_preview_dialog
    assert dialog is not None and dialog.table.rowCount() == 2
    assert dialog.table.item(0, 0).text() == "SYNTH <&> System"
    assert dialog.table.item(1, 1).text() == "Date unknown"
    assert dialog.table.item(1, 2).text() == "Age unknown"
    assert len(host.engine.reads) == 1 and host.faction_views.jobs == []
    ui.QTest.keyClick(dialog, Qt.Key.Key_Escape)
    ui.app.processEvents()
    assert host._faction_preview_dialog is None
    assert host.focusWidget() is host.faction_preview_button
    # The offscreen platform does not restore OS activation after a modal closes.
    host.activateWindow()
    ui.app.processEvents()
    assert ui.app.focusWidget() is host.faction_preview_button


def test_old_payload_is_rejected_by_the_new_callback_even_after_a_b_a(ui):
    host = ui.make()
    host._sync_faction_preview()
    old_a = host.faction_views.jobs.pop(0)()
    host.squadron_faction.setText("B")
    host.squadron_faction.editingFinished.emit()
    old_b = host.faction_views.jobs.pop(0)()
    host.deliver(old_a)
    assert host._faction_preview_snapshot is None and host._faction_preview_pending is not None
    host.squadron_faction.setText("A")
    host.squadron_faction.editingFinished.emit()
    host.deliver(old_a)
    host.deliver(old_b)
    assert host._faction_preview_snapshot is None
    host.finish()
    assert host._faction_preview_snapshot.resolved == "SYNTH A"


def test_editing_revokes_an_open_detail_and_blank_does_not_read(ui):
    host = ui.make()
    host._sync_faction_preview()
    host.finish()
    host._open_faction_presence()
    dialog = host._faction_preview_dialog
    host.squadron_faction.setText(" ")
    assert host._faction_preview_dialog is None and not dialog.isVisible()
    host.squadron_faction.editingFinished.emit()
    assert host.faction_views.jobs == [] and host.faction_preview_box.isHidden()


@pytest.mark.parametrize("change", ["engine", "settings", "path"])
def test_context_replacement_rejects_old_results_and_revokes_detail_in_ram(ui, change):
    host = ui.make()
    host._sync_faction_preview()
    old_result = host.faction_views.jobs.pop(0)()
    if change == "engine":
        host.engine = type(host.engine)()
    elif change == "settings":
        host.engine.settings = SimpleNamespace(db_path=host.engine.settings.db_path)
    else:
        host.engine.settings.db_path = Path("SYNTHETIC-OTHER-NOT-OPENED.sqlite3")
    host.deliver(old_result)
    assert host._faction_preview_snapshot is None
    host._sync_faction_preview()
    host.finish()
    host._open_faction_presence()
    dialog = host._faction_preview_dialog
    host.engine.settings = SimpleNamespace(db_path=Path("SYNTHETIC-THIRD.sqlite3"))
    reads = len(host.engine.reads)
    host._render_faction_preview()
    assert host._faction_preview_dialog is None and not dialog.isVisible()
    assert host._faction_preview_snapshot is None and len(host.engine.reads) == reads


def test_worker_replacement_and_stop_never_leave_an_unreceivable_pending_state(ui):
    host = ui.make()
    host._sync_faction_preview()
    old_worker = host.faction_views
    old_result = old_worker.jobs.pop(0)()
    host.faction_views = ui.worker()
    host._sync_faction_preview()
    assert len(host.faction_views.jobs) == 1
    host.deliver(old_result)
    assert host._faction_preview_snapshot is None
    host.faction_views._stopping = True
    host._sync_faction_preview()
    assert host._faction_preview_pending is None
    assert host._faction_preview_snapshot.status == "unavailable"


def test_hide_cancels_inflight_read_and_rejects_its_late_result(ui):
    host = ui.make()
    host._sync_faction_preview()
    old = host.faction_views.jobs.pop(0)()
    cancelled = host._faction_preview_cancel
    host.tabs.setCurrentIndex(1)
    host._sync_faction_preview()
    assert cancelled.is_set()
    host.deliver(old)
    assert host._faction_preview_snapshot is None
    host.tabs.setCurrentIndex(0)
    host._sync_faction_preview()
    host.finish()
    assert host._faction_preview_snapshot.status == "received"


def test_malformed_received_payload_is_unavailable_not_zero(ui):
    host = ui.make()
    host.engine.reader = lambda typed: Snapshot(typed, "received")
    host._sync_faction_preview()
    host.finish()
    assert host._faction_preview_snapshot.status == "unavailable"
    assert host._faction_preview_snapshot.count is None and host.faction_preview_button.isHidden()


def test_stopped_engine_revokes_a_received_detail_without_another_reader(ui):
    host = ui.make()
    host._sync_faction_preview()
    host.finish()
    host._open_faction_presence()
    dialog = host._faction_preview_dialog
    reads = len(host.engine.reads)
    host.engine.stop_event.set()
    host._sync_faction_preview()
    host._render_faction_preview()
    host._open_faction_presence()
    assert host._faction_preview_dialog is None and not dialog.isVisible()
    assert host.faction_preview_button.isHidden() and len(host.engine.reads) == reads
    assert host.faction_preview_name.text() == "Aperçu local indisponible."


def test_bool_serial_is_not_an_integer_ticket(ui):
    host = ui.make()
    host._sync_faction_preview()
    payload = host.faction_views.jobs.pop(0)()
    payload["ticket"] = {**payload["ticket"], "serial": True}
    host.deliver(payload)
    assert host._faction_preview_snapshot is None


def test_zero_and_unknown_have_different_actions(ui):
    host = ui.make()
    host.engine.reader = lambda typed: Snapshot(typed, "received", "SYNTH Zero", (), NOW)
    host._sync_faction_preview()
    host.finish()
    assert host._faction_preview_snapshot.count == 0 and host.faction_preview_button.isVisible()
    host._open_faction_presence()
    assert host._faction_preview_dialog.table.rowCount() == 0
    assert host._faction_preview_dialog.empty.isVisible()
    host.squadron_faction.setText("Unknown")
    host.engine.reader = lambda typed: Snapshot(typed, "unrecognized", read_at=NOW)
    host.squadron_faction.editingFinished.emit()
    host.finish()
    assert host.faction_preview_button.isHidden() and host._faction_preview_snapshot.count is None


def test_real_dedicated_worker_delivers_while_the_general_worker_is_blocked(ui):
    from emerit.app.qt import Bridge, ViewWorker

    host = ui.make()
    blocked, release = threading.Event(), threading.Event()
    bridge = Bridge()
    bridge.event.connect(lambda _name, payload: host.deliver(payload))
    dedicated = ViewWorker(lambda name, value: bridge.event.emit(name, value), thread_name="synthetic-faction-test")
    general = ViewWorker(lambda *_args: None, thread_name="synthetic-blocked-test")
    host.faction_views = dedicated

    def slow():
        blocked.set()
        assert release.wait(5)

    try:
        general.request("synthetic-guide", slow)
        assert blocked.wait(2)
        host._sync_faction_preview()
        deadline = time.monotonic() + 3
        while host._faction_preview_snapshot is None:
            assert time.monotonic() < deadline
            ui.app.processEvents()
            ui.QTest.qWait(5)
        assert host._faction_preview_snapshot.status == "received"
        assert host.engine.reads[0][1] != threading.get_ident()
        assert not release.is_set()
    finally:
        host._faction_preview_stopping = True
        host._sync_faction_preview(hidden=True)
        release.set()
        dedicated.stop()
        general.stop()
        assert not dedicated._thread.is_alive() and not general._thread.is_alive()
