# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Owned Rules state transitions and two counter-proofs on real background views."""

from __future__ import annotations

import builtins
import io
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import activities, i18n, terms
from emerit.app import rules_qt as feature
from emerit.config import Settings

NOW = datetime(2026, 10, 28, 16, tzinfo=UTC)
A = '<h3><a name="rules-catalogue"></a>Synthetic section</h3><p>RULES_A</p>'
B = '<h3><a name="rules-catalogue"></a>Synthetic section</h3><p>RULES_B</p>'
C1, C2 = "<p>COMPACT_C1</p>", "<p>COMPACT_C2</p>"
DATE_FR = "Calcul du document des règles terminé le 28/10/2026 16:00 UTC."
DATE_EN = "Rules document calculation completed on 28 Oct 2026 16:00 UTC."


def received_view(body):
    if type(body) is str and body.strip():
        return activities.RulesDocumentView("Synthetic rules", body, (("rules-catalogue", "Synthetic section"),))
    return body


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    instance = QApplication.instance() or QApplication([])
    assert instance.platformName() == "offscreen"
    instance.setFont(QFont("Segoe UI", 9))
    instance.setQuitOnLastWindowClosed(False)
    state, game_language = i18n.capture_interface(), terms.language()
    i18n.install("fr")
    terms.install("fr")
    yield instance
    i18n.restore_interface(state)
    terms.install(game_language)


@pytest.fixture
def host(app, tmp_path):
    from PySide6.QtWidgets import QPushButton, QTabWidget, QTextBrowser, QVBoxLayout, QWidget

    from emerit.app.fit import WrapLabel
    from emerit.app.qt import MainWindow, _RulesOutlineTree
    from emerit.app.rules_find_qt import RulesFindMixin

    class Engine:
        def __init__(self, settings):
            self.settings = settings
            self.rules = object()
            self.stop_event = threading.Event()
            self.body = A
            self.now = NOW
            self.calls = []
            self.languages = []
            self.expected_language = None
            self.clocks = 0

        @property
        def power(self):
            return self.settings.power

        def rules_document_for_ui(self, *, lang):
            assert lang is self.expected_language
            assert type(lang) is i18n.Lang
            self.languages.append(lang)
            self.calls.append(threading.current_thread().name)
            if isinstance(self.body, Exception):
                raise self.body
            return received_view(self.body)

        def clock(self):
            self.clocks += 1
            return self.now

    class Host(feature.RulesDocumentMixin, RulesFindMixin, QWidget):
        _render_rules_outline = MainWindow._render_rules_outline
        _defer_rules_navigation = MainWindow._defer_rules_navigation

        def __init__(self):
            super().__init__()
            self.settings = Settings(
                journal_dir=tmp_path / "synthetic-journals",
                data_dir=tmp_path / "data",
                power="Arissa Lavigny-Duval",
            )
            self.engine = Engine(self.settings)
            self.rules = self.engine.rules
            self.quitting = False
            self.tabs = QTabWidget()
            self.other, self.rules_page = QWidget(), QWidget()
            self.tabs.addTab(self.other, "Other")
            self.tabs.addTab(self.rules_page, "Rules")
            self.rules_view, self.rules_status, self.rules_refresh = QTextBrowser(), WrapLabel(), QPushButton()
            self.rules_outline = _RulesOutlineTree()
            self.rules_outline.setEnabled(False)
            layout = QVBoxLayout(self.rules_page)
            reader = self._create_rules_find_reader()
            for widget in (self.rules_refresh, self.rules_status, self.rules_outline):
                layout.addWidget(widget)
            self._add_rules_content(layout, reader)
            QVBoxLayout(self).addWidget(self.tabs)
            self.queued, self.history, self._appliers = [], [], {}
            self.combat_forces = []
            self._init_rules_document()
            self.tabs.currentChanged.connect(lambda _index: self._sync_rules_interest())
            self.rules_refresh.clicked.connect(self.refresh_rules)

        def _request_view(self, name, compute, apply):
            self.engine.expected_language = self._rules_inflight.context.language
            self._appliers[name] = apply
            self.queued.append((name, compute, apply))
            self.history.append((name, compute, apply))

        def _show_rules_combat(self, *, force=False):
            self.combat_forces.append(force)

        def finish(self):
            name, compute, _apply = self.queued.pop(0)
            result = compute()
            self._appliers[name](result)
            return result

    window = Host()
    window.resize(900, 650)
    window.show()
    app.processEvents()
    yield window
    window._stop_rules_document()
    window.quitting = True
    window.close()
    app.processEvents()


def select_rules(host):
    host.tabs.setCurrentWidget(host.rules_page)
    host._sync_rules_interest()


def test_selected_tab_and_a_hidden_window_do_not_acquire_the_document(host, app):
    host.hide()
    host._sync_rules_interest(hidden=True)
    select_rules(host)
    host._sync_rules_document()
    host.refresh_rules()
    assert host.history == host.engine.calls == [] and host.engine.clocks == 0
    assert host._rules_interest[1] is False
    host.show()
    app.processEvents()
    host._sync_rules_interest()
    assert len(host.history) == 1 and not host.rules_refresh.isEnabled()


@pytest.mark.parametrize("code", ["fr", "en"])
def test_complete_current_pending_and_failed_metadata_keep_the_received_date(host, code):
    i18n.install(code)
    select_rules(host)
    assert (
        host.rules_status.text()
        == {
            "fr": "Calcul du document des règles…",
            "en": "Calculating the rules document…",
        }[code]
    )
    host.finish()
    date = DATE_FR if code == "fr" else DATE_EN
    assert host.rules_status.text() == date
    assert host._rules_base_html == host._rules_combat_html == A
    host.refresh_rules()
    assert (
        host.rules_status.text()
        == {
            "fr": "Calcul du document des règles…\nLe dernier document des règles calculé reste affiché.\n" + DATE_FR,
            "en": "Calculating the rules document…\nThe last calculated rules document is still shown.\n" + DATE_EN,
        }[code]
    )
    assert host.combat_forces == [True]
    host.engine.body = RuntimeError("SYNTHETIC_PRIVATE_DETAILS")
    host.finish()
    assert (
        host.rules_status.text()
        == {
            "fr": "Calcul du document des règles impossible.\nLe dernier document des règles calculé reste affiché.\n"
            + DATE_FR,
            "en": "Could not calculate the rules document.\nThe last calculated rules document is still shown.\n"
            + DATE_EN,
        }[code]
    )
    assert host._rules_base_html == host._rules_combat_html == A
    assert "SYNTHETIC_PRIVATE_DETAILS" not in host.rules_status.text() + host.rules_view.toPlainText()


def test_a_compatible_older_success_is_useful_but_cannot_clear_newer_dirty(host):
    select_rules(host)
    first = host._rules_inflight
    applier = host._appliers["rules_document"]
    host._invalidate_rules_document()
    host._invalidate_rules_document()
    wanted_revision = host._rules_revision
    host._sync_rules_document()
    assert len(host.history) == 1 and host._appliers["rules_document"] is applier
    host.finish()
    assert host._rules_received.request is first
    assert host._rules_received.completed_at == NOW and host._rules_base_html == A
    assert host._rules_dirty and host._rules_inflight.revision == wanted_revision
    assert len(host.history) == 2
    assert host.rules_status.text() == (
        "Calcul du document des règles…\nLe dernier document des règles calculé reste affiché.\n" + DATE_FR
    )
    host.engine.body, host.engine.now = B, NOW + timedelta(minutes=2)
    host.finish()
    assert host._rules_combat_html == B and not host._rules_dirty and host._rules_inflight is None
    assert host.rules_status.text() == "Calcul du document des règles terminé le 28/10/2026 16:02 UTC."


def test_failure_is_not_a_new_revision_and_only_a_real_reopen_or_click_retries(host, app):
    host.engine.body = ValueError("SYNTHETIC_ERROR")
    select_rules(host)
    host.finish()
    for _ in range(5):
        host._sync_rules_interest()
        host._sync_rules_document()
    assert len(host.history) == 1 and host._rules_inflight is None
    assert host.rules_status.text() == "Calcul du document des règles impossible."
    host.tabs.setCurrentWidget(host.other)
    host.tabs.setCurrentWidget(host.rules_page)
    assert len(host.history) == 2
    host.finish()
    host.rules_refresh.click()
    assert len(host.history) == 3
    host.finish()
    host.hide()
    host._sync_rules_interest(hidden=True)
    host._sync_rules_document()
    app.processEvents()
    assert len(host.history) == 3


@pytest.mark.parametrize("code", ["fr", "en"])
def test_first_rules_calculation_and_keyboard_retry_share_one_visible_action(host, code):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    i18n.install(code)
    try:
        host.engine.body = RuntimeError("PRIVATE")
        select_rules(host)
        assert host.rules_empty.isVisible() and not host.rules_view.isVisible() and host.rules_status.isHidden()
        assert host.rules_empty.title.text() == i18n.tr(feature.CALCULATING)
        assert host.rules_empty_body.text() == i18n.tr(feature.WAITING_HELP)
        host.finish()
        assert host.rules_empty.title.text() == i18n.tr(feature.FAILED)
        assert i18n.tr("Recalculer avec tes mesures") in host.rules_empty_body.text()
        host._rules_combat_context = host._rules_context()
        host._rules_combat_fragment = C1
        host._render_rules_document()
        assert host.rules_empty.isVisible() and host.rules_view.isVisible()
        assert "COMPACT_C1" in host.rules_view.toPlainText()
        host.engine.body = A
        host.rules_refresh.setFocus()
        QTest.keyClick(host.rules_refresh, Qt.Key.Key_Return)
        assert len(host.queued) == 1 and not host.rules_refresh.isEnabled()
        host.finish()
        assert host.rules_view.isVisible() and not host.rules_empty.isVisible() and host.rules_status.isVisible()
        host.engine.body = ValueError("PRIVATE")
        host.rules_refresh.click()
        host.finish()
        assert "RULES_A" in host.rules_view.toPlainText() and not host.rules_empty.isVisible()
        assert i18n.tr(feature.PREVIOUS) in host.rules_status.text()
    finally:
        i18n.install("fr")


def test_an_old_result_cannot_consume_the_new_pending_even_at_the_new_applier(host):
    select_rules(host)
    old = host.finish()
    host.refresh_rules()
    current = host._rules_inflight
    host._appliers["rules_document"](old)
    assert host._rules_inflight is current and not host.rules_refresh.isEnabled()
    assert len(host.history) == 2
    host.finish()
    assert host._rules_inflight is None and host.rules_refresh.isEnabled()


def test_hiding_before_compute_retires_its_own_request_without_read_or_clock(host):
    select_rules(host)
    host.hide()
    host._sync_rules_interest(hidden=True)
    result = host.finish()
    assert result.status == "retired" and host.engine.calls == [] and host.engine.clocks == 0
    assert host._rules_inflight is None and host._rules_dirty


def test_a_started_read_can_finish_into_hidden_ram_without_any_setter(host, monkeypatch):
    select_rules(host)

    expected_language = host._rules_inflight.context.language

    def body(*, lang):
        assert lang is expected_language
        host.hide()
        host._sync_rules_interest(hidden=True)
        return received_view(A)

    def forbidden(*args, **kwargs):
        raise AssertionError("A hidden result must not paint")

    monkeypatch.setattr(host.engine, "rules_document_for_ui", body)
    for widget, setter in (
        (host.rules_status, "setText"),
        (host.rules_refresh, "setEnabled"),
        (host.rules_view, "setHtml"),
    ):
        monkeypatch.setattr(widget, setter, forbidden)
    result = host.finish()
    assert result.status == "ok" and host._rules_received is result
    assert host._rules_inflight is None and not host._rules_dirty


@pytest.mark.parametrize(
    "change",
    [
        "owner",
        "window_settings",
        "engine_settings",
        "window_data",
        "window_db",
        "window_journals",
        "engine_data",
        "engine_db",
        "engine_journals",
        "window_rules_file",
        "engine_rules_file",
        "window_power",
        "engine_power",
        "window_rules",
        "engine_rules",
        "interface",
        "terms",
        "stop",
    ],
)
def test_retired_contexts_do_not_acquire_or_become_the_new_contexts_previous_document(host, monkeypatch, change):
    # Separate settings allow each side of the context to change independently.
    host.engine.settings = replace(host.settings)
    select_rules(host)
    old_request = host._rules_inflight
    if change == "owner":

        def replacement(*, lang):
            assert lang is host._rules_context_held.language
            return received_view(B)

        host.engine = SimpleNamespace(
            settings=host.settings,
            rules=host.rules,
            stop_event=threading.Event(),
            rules_document_for_ui=replacement,
            clock=lambda: NOW,
        )
    elif change == "window_settings":
        host.settings = replace(host.settings)
    elif change == "engine_settings":
        host.engine.settings = replace(host.engine.settings)
    elif change in {"window_data", "window_db", "window_journals", "engine_data", "engine_db", "engine_journals"}:
        settings = host.engine.settings if change.startswith("engine_") else host.settings
        key = change.split("_", 1)[1]
        if key == "db":
            original = Settings.db_path
            retired = settings.data_dir / "retired-only-db.sqlite3"
            monkeypatch.setattr(
                Settings,
                "db_path",
                property(lambda current: retired if current is settings else original.fget(current)),
            )
        else:
            field = "journal_dir" if key == "journals" else "data_dir"
            object.__setattr__(settings, field, settings.data_dir / ("retired-" + key))
    elif change in {"window_rules_file", "engine_rules_file"}:
        settings = host.settings if change.startswith("window") else host.engine.settings
        object.__setattr__(settings, "rules_file", Path("synthetic-other-rules.toml"))
    elif change in {"window_power", "engine_power"}:
        settings = host.settings if change.startswith("window") else host.engine.settings
        object.__setattr__(settings, "power", "Synthetic other power")
    elif change == "window_rules":
        host.rules = object()
    elif change == "engine_rules":
        host.engine.rules = object()
    elif change == "interface":
        i18n.install("en")
    elif change == "terms":
        terms.install("en")
    else:
        host.engine.stop_event.set()
    assert not host._rules_context_valid(old_request.context)
    result = host.finish()
    assert result.status == "retired" and host._rules_received is None
    assert host._rules_inflight is not old_request
    assert host._rules_base_html == ""


@pytest.mark.parametrize(
    "body,moment",
    [
        (None, NOW),
        ({}, NOW),
        ("", NOW),
        (" \n", NOW),
        pytest.param(A, None, id="<p>RULES_A</p>-None"),
        pytest.param(A, NOW.replace(tzinfo=None), id="<p>RULES_A</p>-moment5"),
    ],
)
def test_invalid_html_or_completion_date_is_a_correlated_failure_without_retry(host, body, moment):
    host.engine.body, host.engine.now = body, moment
    select_rules(host)
    result = host.finish()
    assert result.status == "error" and result.html is None and result.completed_at is None
    assert host._rules_inflight is None and host._rules_received is None
    assert not host._rules_dirty and host.rules_status.text() == "Calcul du document des règles impossible."
    host._sync_rules_document()
    assert len(host.history) == 1


def test_completion_date_is_utc_and_never_borrowed_from_the_combat_result(host):
    host.engine.now = datetime(2026, 10, 28, 18, tzinfo=timezone(timedelta(hours=2)))
    select_rules(host)
    host.finish()
    assert host._rules_received.completed_at == NOW
    assert host.rules_status.text() == DATE_FR
    host._rules_combat_context = host._rules_context()
    host._rules_combat_fragment = C1
    host._render_rules_document()
    assert host.rules_status.text() == DATE_FR and host._rules_combat_html == C1 + A


def test_latest_combat_and_base_replies_compose_without_captured_composites(host):
    select_rules(host)
    host._rules_combat_context = host._rules_context()
    host._rules_combat_fragment = C1
    host._render_rules_document()
    host.finish()
    assert host._rules_combat_html == C1 + A
    host.refresh_rules()
    host._rules_combat_fragment, host._rules_combat_notice = C2, "<p>LOADING</p>"
    host._render_rules_document()
    assert host._rules_combat_html == "<p>LOADING</p>" + C2 + A
    host.engine.body = B
    host.finish()
    assert host._rules_combat_html == "<p>LOADING</p>" + C2 + B
    host._rules_combat_notice = ""
    host._render_rules_document()
    assert host._rules_combat_html == C2 + B


def test_reentrant_paint_cannot_restore_the_older_combat_composite(host, monkeypatch):
    select_rules(host)
    host.finish()
    host._rules_combat_context = host._rules_context()
    host._rules_combat_fragment = C1
    original, entered = host.rules_status.setText, []

    def reenter(text):
        original(text)
        if not entered:
            entered.append(True)
            host._rules_combat_fragment = C2
            host._render_rules_document()

    monkeypatch.setattr(host.rules_status, "setText", reenter)
    host._render_rules_document()
    assert host._rules_combat_html == C2 + A


def test_compute_never_reads_a_widget_and_painter_never_acquires_files_sql_or_clock(host, monkeypatch):
    select_rules(host)

    def forbidden(*args, **kwargs):
        raise AssertionError("Wrong side of the Rules acquisition/render boundary")

    with monkeypatch.context() as worker_only:
        for widget, getter in ((host.tabs, "currentWidget"), (host.rules_page, "isVisible"), (host, "isVisible")):
            worker_only.setattr(widget, getter, forbidden)
        _, compute, _ = host.queued.pop(0)
        result = compute()
    host._appliers["rules_document"](result)
    assert host._rules_received is result
    with monkeypatch.context() as paint_only:
        for owner, name in (
            (builtins, "open"),
            (io, "open"),
            (sqlite3, "connect"),
            (Path, "open"),
            (Path, "resolve"),
            (Path, "stat"),
            (i18n, "interface"),
            (host.engine, "rules_document_for_ui"),
            (host.engine, "clock"),
        ):
            paint_only.setattr(owner, name, forbidden)
        host._render_rules_document()
        assert host.rules_status.text() == DATE_FR and host._rules_combat_html == A


def test_worker_pins_game_terms_without_installing_a_global_interface(host, monkeypatch):
    terms.install("en")
    select_rules(host)
    seen = []
    expected_language = host._rules_inflight.context.language

    def body(*, lang):
        assert lang is expected_language
        seen.append(terms.language())
        return received_view(A)

    def forbidden(*args, **kwargs):
        raise AssertionError("The worker must not install a global interface")

    monkeypatch.setattr(host.engine, "rules_document_for_ui", body)
    state = i18n.capture_interface()
    with monkeypatch.context() as worker_only:
        worker_only.setattr(i18n, "install", forbidden)
        worker_only.setattr(i18n, "restore_interface", forbidden)
        result = host.queued.pop(0)[1]()
    assert result.status == "ok" and seen == ["en"]
    assert i18n.capture_interface() == state
    host._appliers["rules_document"](result)


def test_stop_retires_pending_without_acquisition_or_widget_access(host):
    select_rules(host)
    host._stop_rules_document()
    result = host.finish()
    assert result.status == "retired" and host.engine.calls == [] and host.engine.clocks == 0
    assert host._rules_inflight is None


def pump(app, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert predicate(), "Synthetic Rules condition did not settle"


def real_engine(settings):
    from emerit.app.engine import AppEngine
    from emerit.storage import db, schema

    settings = replace(settings, offline_mode=True, eddn_enabled=False, jobs_enabled=False, update_check=False)
    settings.data_dir.mkdir()
    connection = db.connect(settings.db_path)
    try:
        schema.initialize(connection)
    finally:
        connection.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, background_writes=True, clock=lambda: NOW)
    return engine, settings


def close_real(window, engine, app):
    window.timer.stop()
    window.coalesce.stop()
    window.stop_views()
    engine.unsubscribe(window.listener)
    window.quitting = True
    window.close()
    engine.stop()
    app.processEvents()
    assert engine.stop_event.is_set() and engine._writes._thread is None
    for name in ("views", "merits_views", "ground_views", "faction_views"):
        assert not getattr(window, name)._thread.is_alive()


def test_real_main_uses_visible_background_worker_and_the_gui_runs_while_canonical_getter_is_held(
    app, settings, monkeypatch
):
    from PySide6.QtCore import QTimer

    from emerit import net
    from emerit.app.qt import MainWindow, ViewWorker

    engine, settings = real_engine(settings)
    original = engine.rules_document_for_ui
    entered, release = threading.Event(), threading.Event()
    calls, pulse, languages = [], [], []

    def observed(*, lang):
        assert type(lang) is i18n.Lang
        languages.append(lang)
        calls.append(threading.current_thread().name)
        entered.set()
        assert release.wait(5), "Synthetic canonical Rules getter was not released"
        return original(lang=lang)

    monkeypatch.setattr(engine, "rules_document_for_ui", observed)
    monkeypatch.setattr(net.HttpClient, "request", lambda *a, **kw: pytest.fail("No network in local Rules test"))
    window = MainWindow(engine, settings, background_views=True)
    try:
        assert isinstance(window.views, ViewWorker) and calls == []
        window.tabs.setCurrentWidget(window.rules_page)
        app.processEvents()
        assert not window.isVisible() and calls == []
        window.show()
        pump(app, entered.is_set)
        assert calls == ["emerit-views"] and not release.is_set()
        assert window.rules_empty.isVisible() and window.rules_status.isHidden()
        assert languages == [window._rules_inflight.context.language]
        assert languages[0] is window._rules_inflight.context.language
        QTimer.singleShot(0, lambda: pulse.append(True))
        pump(app, lambda: bool(pulse))
        assert window._rules_received is None and not window.rules_refresh.isEnabled()
        release.set()
        pump(app, lambda: window._rules_received is not None and window._rules_inflight is None)
        assert set(calls) == {"emerit-views"}
        assert window._rules_received.completed_at == NOW and window._rules_base_html
        assert not window.rules_empty.isVisible() and window.rules_view.isVisible()
        assert DATE_FR in window.rules_status.text()
    finally:
        release.set()
        close_real(window, engine, app)


def test_real_view_worker_drops_a_queued_request_hidden_before_its_entry(app, settings, monkeypatch):
    from emerit.app.qt import MainWindow

    engine, settings = real_engine(settings)
    original = engine.rules_document_for_ui
    calls = []

    def observed(*, lang):
        assert type(lang) is i18n.Lang
        calls.append(True)
        return original(lang=lang)

    monkeypatch.setattr(engine, "rules_document_for_ui", observed)
    window = MainWindow(engine, settings, background_views=True)
    blocked, release = threading.Event(), threading.Event()

    def blocker():
        blocked.set()
        assert release.wait(5), "Synthetic preceding view was not released"

    try:
        assert calls == []
        window.views.request("synthetic-rules-preceding-view", blocker)
        pump(app, blocked.is_set)
        window.tabs.setCurrentWidget(window.rules_page)
        window.show()
        pump(app, lambda: window._rules_inflight is not None)
        request = window._rules_inflight
        assert calls == []
        window.hide()
        assert not window._rules_interest[1]
        release.set()
        pump(app, lambda: window._rules_inflight is None)
        assert calls == [] and window._rules_received is None and window._rules_dirty
        assert request.interest != window._rules_interest
    finally:
        release.set()
        close_real(window, engine, app)
