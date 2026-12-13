# SPDX-License-Identifier: GPL-3.0-or-later
"""Advanced receives the current session once per actual compatible exposure."""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest

EXPECTED_BOOLEAN_VALUES = {
    "offline_mode": "non",
    "eddn_enabled": "non",
    "keep_carrier_markets": "non",
    "journal_backfill": "oui",
    "update_check": "oui",
    "update_install": "oui",
    "jobs_enabled": "oui",
}


@pytest.fixture
def ui(settings, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

    from emerit import i18n
    from emerit.app import settings_view, views
    from emerit.app.session_configuration_qt import SessionConfigurationMixin
    from emerit.app.settings_qt import ConfigValue, SettingsPage

    app = QApplication.instance() or QApplication([])
    previous_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    hosts = []

    class Engine:
        def __init__(self, current):
            self.settings = current
            self.stop_event = threading.Event()
            self.calls = []
            self.action = None
            self.failure = None
            self.override = None

        def settings_view(self, *, expected_settings):
            assert expected_settings is self.settings
            self.calls.append(expected_settings)
            if self.action is not None:
                action, self.action = self.action, None
                action()
            if self.failure is not None:
                raise self.failure
            if self.override is not None:
                return self.override
            return views.settings_view(expected_settings)

        def ui_state(self, *_args):
            pytest.fail("The configuration projection must not read preferences")

        def set_ui_state(self, *_args):
            pytest.fail("The reduced configuration consumer must not persist preferences")

    class Host(SessionConfigurationMixin, QMainWindow):
        def __init__(self, *, selected="profile"):
            super().__init__()
            self.engine = Engine(settings)
            self.settings = replace(settings)
            self.quitting = False
            self.tabs = QTabWidget()
            self.other = QWidget()
            self.tabs.addTab(self.other, "Synthetic other page")
            sections = {}
            for key, _title in settings_view.SECTIONS:
                section = QWidget()
                QVBoxLayout(section)
                sections[key] = section
            box = self._build_session_configuration(value_factory=ConfigValue)
            sections["advanced"].layout().addWidget(box)
            self.settings_page = SettingsPage(sections, selected)
            self.tabs.addTab(self.settings_page, "Synthetic settings page")
            self.tabs.currentChanged.connect(lambda _index: self._sync_session_configuration())
            self.settings_page.section_changed.connect(lambda _key: self._sync_session_configuration())
            self.setCentralWidget(self.tabs)
            self.resize(944, 800)
            assert self.engine.calls == []

        def show_settings(self, section="advanced"):
            self.settings_page.select_section(section)
            self.tabs.setCurrentWidget(self.settings_page)
            self._sync_session_configuration()

        def showEvent(self, event):  # noqa: N802 - Qt API
            super().showEvent(event)
            if hasattr(self, "session_configuration_box"):
                self._sync_session_configuration()

        def hideEvent(self, event):  # noqa: N802 - Qt API
            self._sync_session_configuration(hidden=True)
            super().hideEvent(event)

    def make(*, selected="profile"):
        i18n.install("fr")
        host = Host(selected=selected)
        hosts.append(host)
        host.show()
        app.processEvents()
        return host

    def open_advanced(host):
        host.show_settings("advanced")
        app.processEvents()

    def rows(host):
        return {key: field.toPlainText() for key, field in host.session_configuration_values.items()}

    yield SimpleNamespace(
        make=make, open=open_advanced, rows=rows, app=app, views=views, Qt=Qt, QTest=QTest, QTextCursor=QTextCursor
    )
    for host in hosts:
        host._stop_session_configuration()
        host.hide()
        host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.setFont(previous_font)
    i18n.install("fr")


def test_hidden_mount_and_other_sections_do_not_project_then_advanced_receives_the_exact_engine_owner(ui):
    host = ui.make(selected="advanced")
    assert host._session_config_status == "initial" and host.engine.calls == []
    assert host.settings is not host.engine.settings
    host.show_settings("profile")
    assert host.engine.calls == []
    ui.open(host)
    assert host.engine.calls == [host.engine.settings]
    assert host._session_config_status == "received"
    assert host._session_config_snapshot.settings is host.engine.settings
    canonical = ui.views.settings_view(host.engine.settings)
    assert host._session_config_snapshot.rows == tuple(canonical.items())
    assert ui.rows(host) == {**canonical, **EXPECTED_BOOLEAN_VALUES}


def test_overlap_and_same_exposure_reuse_the_received_rows_without_another_projection(ui):
    host = ui.make()
    ui.open(host)
    before = dict(host.session_configuration_values)
    host._sync_session_configuration()
    host._render_session_configuration()
    host.show_settings("advanced")
    assert host.engine.calls == [host.engine.settings]
    assert host.session_configuration_values == before


def test_same_section_explicit_exposure_receives_replaced_engine_settings_without_changing_main_settings(ui):
    host = ui.make()
    ui.open(host)
    startup = host.settings
    current = replace(host.engine.settings, power="Synthetic replacement power", required_pad="L")
    host.engine.settings = current
    ui.open(host)
    assert host.settings is startup and host.settings is not current
    assert len(host.engine.calls) == 2 and host.engine.calls[-1] is current
    assert host._session_config_status == "received"
    canonical = ui.views.settings_view(current)
    assert host._session_config_snapshot.rows == tuple(canonical.items())
    assert ui.rows(host) == {**canonical, **EXPECTED_BOOLEAN_VALUES}


@pytest.mark.parametrize("route", ["section", "tab", "window"])
def test_a_genuine_return_receives_a_new_observation_even_when_settings_identity_is_unchanged(ui, route):
    host = ui.make()
    ui.open(host)
    if route == "section":
        host.show_settings("profile")
        host.settings_page.select_section("advanced")
    elif route == "tab":
        host.tabs.setCurrentWidget(host.other)
        host.tabs.setCurrentWidget(host.settings_page)
    else:
        host.hide()
        host.show()
    ui.app.processEvents()
    assert host.engine.calls == [host.engine.settings, host.engine.settings]
    assert host._session_config_status == "received"


def test_reentrant_sync_during_projection_does_not_start_a_second_acquisition(ui):
    host = ui.make()
    host.engine.action = host._sync_session_configuration
    ui.open(host)
    assert host.engine.calls == [host.engine.settings]
    assert host._session_config_status == "received" and host._session_config_busy is False


@pytest.mark.parametrize("failure", ["exception", "malformed"])
def test_refusal_keeps_only_the_compatible_previous_snapshot_until_a_new_valid_exposure(ui, failure):
    host = ui.make()
    ui.open(host)
    host._session_config_group_buttons["profile"].click()
    accepted = host._session_config_snapshot
    old_rows = ui.rows(host)
    host.engine.settings = replace(host.engine.settings, required_pad="L")
    if failure == "exception":
        host.engine.failure = RuntimeError("Synthetic unavailable projection")
    else:
        host.engine.override = {"required_pad": None}
    ui.open(host)
    assert host._session_config_snapshot is accepted
    assert host._session_config_status == "previous" and ui.rows(host) == old_rows
    assert host.session_configuration_status.text()
    assert host.session_configuration_values["required_pad"].isVisible()
    host._sync_session_configuration()
    assert len(host.engine.calls) == 2
    host.engine.failure = host.engine.override = None
    host.show_settings("profile")
    ui.open(host)
    assert len(host.engine.calls) == 3 and host._session_config_status == "received"
    canonical = ui.views.settings_view(host.engine.settings)
    assert host._session_config_snapshot.rows == tuple(canonical.items())
    assert ui.rows(host) == {**canonical, **EXPECTED_BOOLEAN_VALUES}


def test_first_malformed_mapping_is_unavailable_without_inventing_empty_received_configuration(ui):
    host = ui.make()
    host.engine.override = {"required_pad": None}
    ui.open(host)
    assert host._session_config_status == "unavailable" and host._session_config_snapshot is None
    assert host.session_configuration_values == {} and host.session_configuration_status.text()


@pytest.mark.parametrize("change", ["settings", "engine", "base", "stop", "owner"])
def test_projection_late_check_refuses_a_changed_owner_before_replacing_the_accepted_rows(ui, change):
    host = ui.make()
    ui.open(host)
    accepted = host._session_config_snapshot
    old_engine = host.engine
    old_engine.settings = replace(old_engine.settings, required_pad="L")

    def change_owner():
        if change == "settings":
            host.engine.settings = replace(host.engine.settings, required_pad="S")
        elif change == "engine":
            host.engine = type(old_engine)(old_engine.settings)
        elif change == "base":
            host.engine.settings = replace(host.engine.settings, data_dir=host.engine.settings.data_dir / "other")
        elif change == "stop":
            host.engine.stop_event.set()
        else:
            host._session_config_generation += 1

    old_engine.action = change_owner
    ui.open(host)
    assert host._session_config_snapshot is accepted
    assert host._session_config_busy is False and len(old_engine.calls) == 2
    assert host._session_config_status == ("previous" if change == "settings" else "unavailable")
    if change != "settings":
        assert not host.session_configuration_values["required_pad"].isVisible()


def test_stopped_consumer_never_reacquires_on_a_later_show_or_settings_change(ui):
    host = ui.make()
    ui.open(host)
    host._stop_session_configuration()
    host.engine.settings = replace(host.engine.settings, required_pad="L")
    host.hide()
    host.show()
    ui.open(host)
    assert len(host.engine.calls) == 1 and host._session_config_status == "unavailable"


def test_unchanged_value_keeps_its_widget_cursor_and_exact_copy_across_a_new_snapshot(ui):
    host = ui.make()
    ui.open(host)
    host._session_config_group_buttons["files"].click()
    field = host.session_configuration_values["journal_dir"]
    text = str(host.engine.settings.journal_dir)
    cursor = field.textCursor()
    cursor.select(ui.QTextCursor.SelectionType.Document)
    field.setTextCursor(cursor)
    before = field.textCursor().selectedText()
    host.engine.settings = replace(host.engine.settings, required_pad="L")
    ui.open(host)
    assert host.session_configuration_values["journal_dir"] is field
    assert field.textCursor().selectedText() == before == text
    assert len(host.engine.calls) == 2
    field.setFocus()
    ui.QTest.keyClick(field, ui.Qt.Key.Key_C, ui.Qt.KeyboardModifier.ControlModifier)
    assert ui.app.clipboard().text() == text
    host._render_session_configuration()
    assert len(host.engine.calls) == 2
