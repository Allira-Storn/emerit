# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Real collection widgets accept only their current, detached native observations."""

from __future__ import annotations

import builtins
import copy
import io
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from emerit import i18n
from tests import test_collection_health_view as view_cases


@pytest.fixture
def ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

    from emerit.app import collection_health_qt as feature

    application = QApplication.instance() or QApplication([])
    application.setFont(QFont("Segoe UI", 9))
    selected = [view_cases.language("fr")]
    monkeypatch.setattr(i18n, "interface", lambda: selected[0])

    def configuration():
        return SimpleNamespace(
            data_dir=tmp_path / "synthetic-data",
            db_path=tmp_path / "synthetic-data" / "synthetic.sqlite3",
            journal_dir=tmp_path / "synthetic-journals",
            log_dir=tmp_path / "synthetic-data" / "logs",
        )

    class Owner:
        def __init__(self):
            self.settings = configuration()
            self.stop_event = threading.Event()
            self.calls = []
            self.health_value = view_cases.health()
            self.dashboard_value = {
                "at": "2026-10-26T13:14:00Z",
                "status": view_cases.database()["status"],
                "jobs": view_cases.health()["jobs"],
            }

        def clock(self):
            self.calls.append("clock")
            return view_cases.NOW

        def health(self):
            self.calls.append("health")
            return self.health_value

        def dashboard(self):
            self.calls.append("dashboard")
            return self.dashboard_value

    class Host(feature.CollectionHealthMixin, QWidget):
        def __init__(self):
            super().__init__()
            self.settings, self.engine = configuration(), Owner()
            self.quitting = False
            self._local_stopping = False
            self.queued, self.logs, self.applied, self.navigation = [], [], [], []
            self.selected = selected
            self.owner_factory = Owner
            self.activity_page = self
            self._init_collection_health()
            self.collection_overview, self.collection_warnings = QLabel(), QLabel()
            for label in (self.collection_overview, self.collection_warnings):
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
            self.collection_health_panel = feature.CollectionHealthPanel(self)
            layout = QVBoxLayout(self)
            layout.addWidget(self.collection_overview)
            layout.addWidget(self.collection_health_panel)
            layout.addWidget(self.collection_warnings)
            self.resize(944, 900)

        def _request_view(self, name, compute, apply):
            self.queued.append((name, compute, apply))

        def _apply_activity(self, result):
            admitted = self._receive_collection_activity(result)
            self.applied.append((result, admitted))

        def _log_tail(self, *, path):
            self.logs.append(path)
            return "Synthetic technical log <&>"

        def show_journal_setting(self):
            self.navigation.append((self.engine, self.settings))

        def feed(self, value=None):
            stamp = self._capture_collection_health()
            self._receive_collection_health(view_cases.health() if value is None else value, stamp)

        def run_request(self):
            self._request_collection_activity()
            _, compute, apply = self.queued[-1]
            result = compute()
            apply(result)
            return result

    host = Host()
    host.show()
    application.processEvents()
    host.feed()
    try:
        yield host, feature, application
    finally:
        host._collection_stopping = True
        host.close()
        host.deleteLater()
        application.processEvents()


def missing() -> dict[str, Any]:
    return view_cases.health(journal_missing=True, journal={"reading": False, "why": "missing"})


def mutate(host: Any, change: str) -> None:
    if change == "engine":
        host.engine = host.owner_factory()
    elif change == "engine_settings":
        host.engine.settings = copy.copy(host.engine.settings)
    elif change == "window_settings":
        host.settings = copy.copy(host.settings)
    elif change == "engine_path":
        host.engine.settings.db_path = Path("synthetic-retired-engine.sqlite3")
    elif change == "window_path":
        host.settings.data_dir = Path("synthetic-retired-window")
    elif change == "language":
        host.selected[0] = view_cases.language("en")
    elif change == "token":
        host._capture_collection_health()
    elif change == "stopping":
        host._collection_stopping = True
    elif change == "owner_stopped":
        host.engine.stop_event.set()
    elif change == "quitting":
        host.quitting = True
    else:
        raise AssertionError(change)


CHANGES = (
    "engine",
    "engine_settings",
    "window_settings",
    "engine_path",
    "window_path",
    "language",
    "token",
    "stopping",
    "owner_stopped",
    "quitting",
)


def test_health_notification_after_local_stop_is_ignored(ui):
    from emerit.app import qt

    host, _, _ = ui
    host._local_stopping = True
    host.engine.calls.clear()
    qt.MainWindow.on_engine_event(host, "health", {"write": "ok"})
    assert host.engine.calls == []


def test_partial_health_notification_reacquires_one_complete_native_snapshot(ui, monkeypatch):
    from emerit.app import frame_view, qt

    host, _, _ = ui
    source, shared, locations = view_cases.health(), [], []
    host.engine.health_value = source
    host.engine.calls.clear()
    host.squad_page = SimpleNamespace(check_generation=lambda: False)
    host.sheets, host._opening_open = [], False
    host.health = SimpleNamespace(show_health=lambda _value: None)
    host.banner = SimpleNamespace(show_banners=lambda _value, **_routes: None)
    host._data_locations_current_context = lambda: (1, 2, "synthetic journals", "synthetic data")
    host._receive_data_locations_health = lambda value, **kw: locations.append((value, kw))
    host._show_health = lambda: qt.MainWindow._show_health(host)
    from emerit.app.collection_jobs_qt import CollectionJobsMixin

    host._collection_job_routes = CollectionJobsMixin._collection_job_routes.__get__(host, type(host))
    original_health, original_banners = frame_view.health_view, frame_view.banners

    def health(value, now):
        shared.append(value)
        return original_health(value, now)

    def banners(value, **kwargs):
        shared.append(value)
        return original_banners(value, **kwargs)

    monkeypatch.setattr(frame_view, "health_view", health)
    monkeypatch.setattr(frame_view, "banners", banners)
    qt.MainWindow.on_engine_event(host, "health", {"write": "ok", "journal_choice": "PARTIAL"})
    assert host.engine.calls.count("health") == 1
    assert len(shared) == 3 and all(value is source for value in shared)
    assert len(locations) == 1 and locations[0][0] is source
    assert host._collection_display["cards"][0]["status"] == "Lecture activée pour cette session"
    assert "PARTIAL" not in str(host._collection_display)


def test_health_receipt_is_detached_from_later_mutations_of_the_native_mapping(ui):
    host, _, _ = ui
    received = missing()
    host.feed(received)
    display = copy.deepcopy(host._collection_display)
    received["counters"]["journal"]["lines"] = 999999
    received["journal"]["why"] = "off"
    received["warnings"].append("LATE MUTATION")
    host._render_collection_health()
    assert host._collection_display == display
    assert "999" not in host.collection_health_panel.details["journals"].text()
    assert "LATE MUTATION" not in host.collection_warnings.text()


@pytest.mark.parametrize("change", CHANGES)
def test_a_retired_health_context_cannot_replace_an_admitted_receipt(ui, change):
    host, _, _ = ui
    previous = host._collection_health
    stamp = host._capture_collection_health()
    mutate(host, change)
    host._receive_collection_health(missing(), stamp)
    assert host._collection_health is previous


@pytest.mark.parametrize("change", CHANGES)
def test_an_old_journal_callback_cannot_borrow_new_ownership_or_a_new_capture_token(ui, monkeypatch, change):
    host, _, _ = ui
    callbacks = []
    show = host.collection_health_panel.show_view

    def capture(view, guard, action):
        callbacks.append((guard, action))
        return show(view, guard, action)

    monkeypatch.setattr(host.collection_health_panel, "show_view", capture)
    host.feed(missing())
    guard, callback = callbacks[-1]
    assert guard()
    mutate(host, change)
    assert not guard()
    callback()
    assert host.navigation == []


def test_a_real_journal_button_delegates_only_while_its_received_cause_is_current(ui):
    host, _, _ = ui
    host.feed(missing())
    button = host.collection_health_panel.actions["journals"]
    assert not button.isHidden() and button.text() == "Réglages des journaux"
    button.click()
    assert host.navigation == [(host.engine, host.settings)]
    host.feed(view_cases.health())
    assert button.isHidden()
    button.click()
    assert host.navigation == [(host.engine, host.settings)]


def test_hidden_page_receives_facts_in_ram_and_renders_them_on_return_without_acquisition(ui, monkeypatch):
    host, _, application = ui
    before = host.collection_health_panel.statuses["journals"].text()
    host.hide()
    application.processEvents()
    host.feed(missing())
    assert host.collection_health_panel.statuses["journals"].text() == before

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Returning to the received cards must not acquire facts")

    monkeypatch.setattr(host.engine, "health", forbidden)
    monkeypatch.setattr(host.engine, "dashboard", forbidden)
    monkeypatch.setattr(host.engine, "clock", forbidden)
    host.show()
    application.processEvents()
    host._render_collection_health()
    assert host.collection_health_panel.statuses["journals"].text() == "Dossier des journaux introuvable"


@pytest.mark.parametrize(
    "change", ["engine", "engine_settings", "window_settings", "engine_path", "language", "stopping"]
)
def test_queued_dashboard_work_checks_the_captured_owner_before_reading_anything(ui, change):
    host, _, _ = ui
    original = host.engine
    host._request_collection_activity()
    _, compute, apply = host.queued[-1]
    original.calls.clear()
    mutate(host, change)
    result = compute()
    apply(result)
    assert result.failed and original.calls == []
    assert host.logs == [] and host.applied[-1][1] is False
    assert host._collection_database is None


def test_dashboard_result_detaches_source_counts_and_uses_the_captured_log_path(ui):
    host, _, _ = ui
    path = host.settings.log_dir / "emerit.log"
    host._request_collection_activity()
    _, compute, apply = host.queued[-1]
    result = compute()
    host.engine.dashboard_value["status"]["journal_events"] = 987654
    apply(result)
    assert host.applied[-1][1] is True
    assert host.logs == [path] and result.log == "Synthetic technical log <&>"
    assert result.dashboard["status"]["journal_events"] == 123456
    assert "Événements de journal : 123\u202f456" in host.collection_health_panel.details["database"].text()


@pytest.mark.parametrize("stage", ["dashboard", "log"])
def test_retirement_during_worker_work_blocks_the_next_dependent_acquisition(ui, monkeypatch, stage):
    host, _, _ = ui
    owner = host.engine
    original_dashboard, original_log = owner.dashboard, host._log_tail

    def dashboard():
        value = original_dashboard()
        if stage == "dashboard":
            host.engine = host.owner_factory()
        return value

    def log(**kwargs):
        value = original_log(**kwargs)
        if stage == "log":
            host.engine = host.owner_factory()
        return value

    monkeypatch.setattr(owner, "dashboard", dashboard)
    monkeypatch.setattr(host, "_log_tail", log)
    owner.calls.clear()
    result = host.run_request()
    assert result.failed and host.applied[-1][1] is False
    assert owner.calls == ["dashboard"]
    assert len(host.logs) == (1 if stage == "log" else 0)


def test_an_owned_dashboard_error_preserves_only_its_own_previous_dated_summary(ui, monkeypatch):
    host, _, _ = ui
    host.run_request()
    old = host._collection_database

    def failed():
        raise RuntimeError("PRIVATE SQL FAILURE")

    monkeypatch.setattr(host.engine, "dashboard", failed)
    result = host.run_request()
    assert result.failed and host.applied[-1][1] is False
    current = host._collection_database
    assert current[0] is old[0] and current[1] == old[1]
    assert current[2]["at"] == "2026-10-26T13:14:00Z" and current[2]["previous"] is True
    details = host.collection_health_panel.details["database"].text()
    assert "Résumé daté du 26/10/2026 13:14 UTC" in details
    assert "La nouvelle lecture du résumé a échoué. Le dernier résumé reçu reste affiché." in details
    assert "PRIVATE SQL FAILURE" not in details
    assert host.collection_health_panel.statuses["database"].text() == "Aucune erreur d’écriture signalée"


def test_first_dashboard_failure_is_explicit_without_inventing_a_previous_summary(ui, monkeypatch):
    host, _, _ = ui

    def failed():
        raise RuntimeError("PRIVATE first failure")

    monkeypatch.setattr(host.engine, "dashboard", failed)
    host.run_request()
    details = host.collection_health_panel.details["database"].text()
    assert "Événements de journal : inconnu" in details
    assert "Date du résumé inconnue" in details
    assert "Le résumé de la base n’a pas pu être lu." in details
    assert "Le dernier résumé reçu reste affiché" not in details and "PRIVATE" not in details


def test_an_old_failed_result_never_marks_a_new_summary_previous(ui):
    host, feature, _ = ui
    host._request_collection_activity()
    _, compute, _ = host.queued[-1]
    old = compute()
    host.run_request()
    current = host._collection_database
    late = feature.CollectionResult(old.context, old.token, old.now, failed=True)
    assert host._receive_collection_activity(late) is False
    assert host._collection_database is current and current[2]["previous"] is False


@pytest.mark.parametrize("change", ["engine", "engine_settings", "window_settings", "engine_path", "language"])
def test_an_old_database_summary_is_not_reused_by_a_new_context_after_failure(ui, monkeypatch, change):
    host, _, _ = ui
    host.run_request()
    mutate(host, change)

    def failed():
        raise RuntimeError("PRIVATE incompatible summary")

    monkeypatch.setattr(host.engine, "dashboard", failed)
    host.run_request()
    assert host._collection_database[2]["status"] is None
    details = host.collection_health_panel.details["database"].text()
    assert "123" not in details and "PRIVATE" not in details
    assert "dernier résumé reçu reste affiché" not in details


@pytest.mark.parametrize("change", ["health", "settings", "language", "summary"])
def test_reentrant_widget_setter_cannot_resume_an_old_projection_after_a_new_one(ui, monkeypatch, change):
    host, _, _ = ui
    label = host.collection_health_panel.statuses["journals"]
    setter = label.setText
    changed = []

    def reenter(value):
        setter(value)
        if changed:
            return
        changed.append(True)
        if change == "settings":
            host.engine.settings = copy.copy(host.engine.settings)
        if change == "language":
            host.selected[0] = view_cases.language("en")
        if change == "summary":
            host.engine.dashboard_value["status"]["journal_events"] = 987654
            host.run_request()
        else:
            host.feed(view_cases.health(journal={"reading": False, "why": "off"}))

    monkeypatch.setattr(label, "setText", reenter)
    host.feed(missing())
    assert changed == [True]
    if change == "summary":
        assert "987" in host.collection_health_panel.details["database"].text()
        assert host._collection_display["cards"][2]["lines"] == (
            host.collection_health_panel.details["database"].text().splitlines()
        )
    else:
        expected = (
            "Journal reading disabled for this session"
            if change == "language"
            else "Lecture désactivée pour cette session"
        )
        assert label.text() == expected
        assert host._collection_display["cards"][0]["status"] == expected
        assert host.collection_health_panel.actions["journals"].isHidden()


def test_rendering_and_predelegation_action_guard_do_not_acquire_resources(ui, monkeypatch):
    host, _, _ = ui
    host.feed(missing())

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A received-card render and predelegation guard must remain in RAM")

    with monkeypatch.context() as guard:
        for owner, names in (
            (host.engine, ("health", "dashboard", "clock")),
            (builtins, ("open",)),
            (io, ("open",)),
            (sqlite3, ("connect",)),
            (Path, ("open", "stat", "exists", "is_dir", "is_file", "glob", "iterdir")),
        ):
            for name in names:
                guard.setattr(owner, name, forbidden)
        host._render_collection_health()
        host.collection_health_panel.actions["journals"].click()
    assert host.navigation == [(host.engine, host.settings)]
