# SPDX-License-Identifier: GPL-3.0-or-later
"""Copy only the accepted RAM observation, with an exact local confirmation."""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

from emerit.app.session_configuration import Snapshot, to_text


def test_entire_forty_pair_text_preserves_order_empty_unicode_multiline_and_final_lf(settings):
    rows = (
        ("zeta", ""),
        ("alpha", "Étoile"),
        ("path", "D:\\Synthetic\\réglages"),
        ("multiline", "première\nseconde\n"),
        ("spaces", "  valeur  "),
        ("row05", "05"),
        ("row06", "06"),
        ("row07", "07"),
        ("row08", "08"),
        ("row09", "09"),
        ("row10", "10"),
        ("row11", "11"),
        ("row12", "12"),
        ("row13", "13"),
        ("row14", "14"),
        ("row15", "15"),
        ("row16", "16"),
        ("row17", "17"),
        ("row18", "18"),
        ("row19", "19"),
        ("row20", "20"),
        ("row21", "21"),
        ("row22", "22"),
        ("row23", "23"),
        ("row24", "24"),
        ("row25", "25"),
        ("row26", "26"),
        ("row27", "27"),
        ("row28", "28"),
        ("row29", "29"),
        ("row30", "30"),
        ("row31", "31"),
        ("row32", "32"),
        ("row33", "33"),
        ("row34", "34"),
        ("row35", "35"),
        ("row36", "36"),
        ("row37", "37"),
        ("row38", "38"),
        ("row39", "39"),
    )
    expected = (
        "Configuration de session\nValeurs déjà reçues.\n\n"
        "zeta = \nalpha = Étoile\npath = D:\\Synthetic\\réglages\n"
        "multiline = première\nseconde\n\nspaces =   valeur  \n"
        "row05 = 05\nrow06 = 06\nrow07 = 07\nrow08 = 08\nrow09 = 09\n"
        "row10 = 10\nrow11 = 11\nrow12 = 12\nrow13 = 13\nrow14 = 14\n"
        "row15 = 15\nrow16 = 16\nrow17 = 17\nrow18 = 18\nrow19 = 19\n"
        "row20 = 20\nrow21 = 21\nrow22 = 22\nrow23 = 23\nrow24 = 24\n"
        "row25 = 25\nrow26 = 26\nrow27 = 27\nrow28 = 28\nrow29 = 29\n"
        "row30 = 30\nrow31 = 31\nrow32 = 32\nrow33 = 33\nrow34 = 34\n"
        "row35 = 35\nrow36 = 36\nrow37 = 37\nrow38 = 38\nrow39 = 39\n"
    )
    snapshot = Snapshot(settings, rows)
    assert len(rows) == 40
    assert to_text(snapshot, title="Configuration de session", notice="Valeurs déjà reçues.") == expected
    assert snapshot.rows is rows


@pytest.fixture
def ui(settings, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QFont, QTextCursor
    from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

    from emerit import i18n
    from emerit.app import session_configuration_qt as module
    from emerit.app import settings_view, views
    from emerit.app.settings_qt import ConfigValue

    app = QApplication.instance() or QApplication([])
    previous_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    hosts = []

    class Engine:
        def __init__(self):
            self.settings = settings
            self.stop_event = threading.Event()
            self.calls = []
            self.failure = None

        def settings_view(self, *, expected_settings):
            assert expected_settings is self.settings
            self.calls.append(expected_settings)
            if self.failure is not None:
                raise self.failure
            return views.settings_view(expected_settings)

        def ui_state(self, *_args):
            pytest.fail("Copy must not read preferences")

        def set_ui_state(self, *_args):
            pytest.fail("Copy must not persist a preference")

    class Host(module.SessionConfigurationMixin, QMainWindow):
        def __init__(self):
            super().__init__()
            self.engine = Engine()
            self.settings = replace(settings)
            self.quitting = False
            self.tabs = QTabWidget()
            self.settings_page = QWidget()
            self.settings_page.section = "advanced"
            layout = QVBoxLayout(self.settings_page)
            layout.addWidget(self._build_session_configuration(value_factory=ConfigValue))
            self.tabs.addTab(self.settings_page, "Synthetic Advanced")
            self.setCentralWidget(self.tabs)
            self.resize(944, 800)

    class Clipboard:
        def __init__(self):
            self.operations = []
            self.payload = None
            self.failure = None
            self.mismatch = False
            self.on_set = self.on_read = None

        def setText(self, payload):  # noqa: N802 - Qt-compatible RAM facade
            self.operations.append(("set", payload))
            if self.on_set is not None:
                self.on_set()
            if self.failure == "set":
                raise RuntimeError("Synthetic setter failure")
            self.payload = payload

        def text(self):
            assert self.operations and self.operations[0][0] == "set", "No clipboard read before the write"
            self.operations.append(("read", None))
            if self.on_read is not None:
                self.on_read()
            if self.failure == "read":
                raise RuntimeError("Synthetic readback failure")
            return "SYNTHETIC_PRIVATE_DIVERGENCE" if self.mismatch else self.payload

    clipboard = Clipboard()
    resolver = SimpleNamespace(action=None, failure=False, calls=0)

    def resolve():
        resolver.calls += 1
        if resolver.action is not None:
            resolver.action()
        if resolver.failure:
            raise RuntimeError("Synthetic clipboard resolver failure")
        return clipboard

    monkeypatch.setattr(module, "QApplication", SimpleNamespace(clipboard=resolve))

    def make(*, received=True):
        i18n.install("fr")
        host = Host()
        hosts.append(host)
        host.show()
        app.processEvents()
        if received:
            host._sync_session_configuration()
            assert host._session_config_status == "received"
        return host

    def prohibit_acquisition(host):
        def forbidden(*_args, **_kwargs):
            pytest.fail("Rendering or copying attempted a new configuration acquisition")

        monkeypatch.setattr(host.engine, "settings_view", forbidden)
        monkeypatch.setattr(views, "settings_view", forbidden)
        monkeypatch.setattr(type(settings), "describe", forbidden)

    def result(host, confirmed):
        return settings_view.session_configuration_copy_result(confirmed, host._session_config_language)

    yield SimpleNamespace(
        make=make,
        app=app,
        clipboard=clipboard,
        resolver=resolver,
        prohibit=prohibit_acquisition,
        result=result,
        QTextCursor=QTextCursor,
    )
    for host in hosts:
        host._stop_session_configuration()
        host.hide()
        host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.setFont(previous_font)
    i18n.install("fr")


@pytest.mark.parametrize("previous", [False, True])
def test_real_button_copies_the_whole_accepted_snapshot_without_acquisition_or_notice_selection_changes(ui, previous):
    host = ui.make()
    if previous:
        host.engine.settings = replace(host.engine.settings, required_pad="L")
        host.engine.failure = RuntimeError("Synthetic unavailable observation")
        host._sync_session_configuration()
        assert host._session_config_status == "previous"
        assert host._session_config_snapshot.settings is not host.engine.settings
    snapshot = host._session_config_snapshot
    words = host._session_config_words
    expected = to_text(snapshot, title=words[0], notice=words[1])
    notice = host.session_configuration_status.text()
    field = host.session_configuration_values["journal_dir"]
    cursor = field.textCursor()
    cursor.select(ui.QTextCursor.SelectionType.Document)
    field.setTextCursor(cursor)
    selection = field.textCursor().selectedText()
    calls = list(host.engine.calls)
    ui.prohibit(host)
    host._render_session_configuration()
    assert host.session_configuration_copy_button.isEnabled()
    host.session_configuration_copy_button.click()
    assert ui.clipboard.operations == [("set", expected), ("read", None)]
    assert host.statusBar().currentMessage() == ui.result(host, True)
    assert host.statusBar().currentMessage() != ui.result(host, False)
    assert host.session_configuration_status.text() == notice
    assert field.textCursor().selectedText() == selection
    assert host._session_config_snapshot is snapshot and host._session_config_words == words
    assert host.engine.calls == calls


@pytest.mark.parametrize("reason", ["snapshot", "hidden", "busy", "engine", "base", "stop", "owner", "status"])
def test_rejected_click_never_touches_the_clipboard_or_reloads_the_configuration(ui, reason):
    host = ui.make()
    old_engine = host.engine
    notice = host.session_configuration_status.text()
    calls = list(host.engine.calls)
    if reason == "snapshot":
        host._session_config_snapshot = None
    elif reason == "hidden":
        host.hide()
    elif reason == "busy":
        host._session_config_busy = True
    elif reason == "engine":
        host.engine = type(host.engine)()
    elif reason == "base":
        host.engine.settings = replace(host.engine.settings, data_dir=host.engine.settings.data_dir / "other")
    elif reason == "stop":
        host.engine.stop_event.set()
    elif reason == "owner":
        host._session_config_generation += 1
    else:
        host._session_config_status = "unavailable"
    ui.prohibit(host)
    host._copy_session_configuration()
    assert ui.clipboard.operations == [] and ui.resolver.calls == 0
    assert host.statusBar().currentMessage() == ui.result(host, False)
    assert host.session_configuration_status.text() == notice
    assert old_engine.calls == calls


@pytest.mark.parametrize("failure", ["resolver", "set", "read", "mismatch"])
def test_clipboard_failure_or_mismatch_never_claims_success_or_discloses_the_divergent_text(ui, failure, caplog):
    host = ui.make()
    notice = host.session_configuration_status.text()
    ui.prohibit(host)
    ui.resolver.failure = failure == "resolver"
    ui.clipboard.failure = failure
    ui.clipboard.mismatch = failure == "mismatch"
    host.session_configuration_copy_button.click()
    assert host.statusBar().currentMessage() == ui.result(host, False)
    assert host.statusBar().currentMessage() != ui.result(host, True)
    assert host.session_configuration_status.text() == notice
    assert "SYNTHETIC_PRIVATE_DIVERGENCE" not in caplog.text
    assert "SYNTHETIC_PRIVATE_DIVERGENCE" not in host.statusBar().currentMessage()
    if failure == "resolver":
        assert ui.clipboard.operations == []
    elif failure == "set":
        assert [operation for operation, _value in ui.clipboard.operations] == ["set"]
    else:
        assert [operation for operation, _value in ui.clipboard.operations] == ["set", "read"]


@pytest.mark.parametrize("stage", ["resolve", "set", "read"])
def test_reentrant_snapshot_replacement_is_not_announced_as_a_confirmed_copy(ui, stage):
    host = ui.make()
    snapshot = host._session_config_snapshot
    ui.prohibit(host)

    def replace_snapshot():
        host._session_config_snapshot = Snapshot(snapshot.settings, snapshot.rows)

    if stage == "resolve":
        ui.resolver.action = replace_snapshot
    elif stage == "set":
        ui.clipboard.on_set = replace_snapshot
    else:
        ui.clipboard.on_read = replace_snapshot
    host.session_configuration_copy_button.click()
    assert host.statusBar().currentMessage() == ui.result(host, False)
    if stage == "resolve":
        assert ui.clipboard.operations == []
    else:
        assert ui.clipboard.operations[0][0] == "set"
