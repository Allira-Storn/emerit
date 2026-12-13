# SPDX-License-Identifier: GPL-3.0-or-later
"""Grouped presentation never changes the canonical flat observation or copy."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import i18n
from emerit.app import session_configuration, settings_view

NOW = datetime(2026, 10, 27, 12, tzinfo=UTC)
KEYS = (
    "journal_dir",
    "data_dir",
    "offline_mode",
    "log_level",
    "eddn_enabled",
    "eddn_relay",
    "eddn_max_age_hours",
    "eddn_future_tolerance_seconds",
    "eddn_idle_reconnect_seconds",
    "bubble_radius_ly",
    "commodity_watchlist",
    "keep_carrier_markets",
    "market_history_days",
    "pp_sample_interval_minutes",
    "archive_days",
    "history_retention_days",
    "journal_backfill",
    "journal_poll_seconds",
    "stronghold_carrier_names",
    "power",
    "required_pad",
    "mining_methods",
    "reference_system",
    "seed_url",
    "update_check",
    "update_install",
    "update_url",
    "market_radius_ly",
    "market_max_age_hours",
    "market_fresh_hours",
    "min_demand",
    "http_min_interval_seconds",
    "rules_file",
    "jobs_enabled",
    "candidates_interval_minutes",
    "markets_interval_hours",
    "powerplay_interval_hours",
    "sites_interval_days",
    "enrich_per_run",
    "db_path",
    "log_dir",
)
GROUPS = (
    (
        "files",
        (
            "journal_dir",
            "data_dir",
            "log_level",
            "journal_backfill",
            "journal_poll_seconds",
            "rules_file",
            "db_path",
            "log_dir",
        ),
    ),
    (
        "network",
        (
            "offline_mode",
            "eddn_enabled",
            "eddn_relay",
            "eddn_max_age_hours",
            "eddn_future_tolerance_seconds",
            "eddn_idle_reconnect_seconds",
            "bubble_radius_ly",
            "stronghold_carrier_names",
            "seed_url",
            "update_check",
            "update_install",
            "update_url",
            "http_min_interval_seconds",
        ),
    ),
    (
        "markets",
        (
            "commodity_watchlist",
            "keep_carrier_markets",
            "market_radius_ly",
            "market_max_age_hours",
            "market_fresh_hours",
            "min_demand",
        ),
    ),
    (
        "jobs",
        (
            "jobs_enabled",
            "candidates_interval_minutes",
            "markets_interval_hours",
            "powerplay_interval_hours",
            "sites_interval_days",
            "enrich_per_run",
        ),
    ),
    ("history", ("market_history_days", "pp_sample_interval_minutes", "archive_days", "history_retention_days")),
    ("profile", ("power", "required_pad", "mining_methods", "reference_system")),
)
TITLES = (
    ("files", "Journaux et dossiers", "Journals and folders"),
    ("network", "Réseau et EDDN", "Network and EDDN"),
    ("markets", "Marchés", "Markets"),
    ("jobs", "Tâches", "Tasks"),
    ("history", "Historique et conservation", "History and retention"),
    ("profile", "Profil de jeu", "Game profile"),
    ("other", "Autres réglages", "Other settings"),
)


@pytest.mark.parametrize("language,index", [("fr", 1), ("en", 2)])
@pytest.mark.parametrize("count", [0, 1, 8])
@pytest.mark.parametrize("entry", TITLES, ids=[entry[0] for entry in TITLES])
def test_group_titles_are_categories_with_received_pair_counts(language, index, count, entry):
    assert (
        settings_view.session_configuration_group_label(entry[0], count, i18n.lang(language))
        == f"{entry[index]} ({count})"
    )


def test_the_whole_canonical_partition_has_exactly_six_groups_without_loss_or_duplicates():
    assert settings_view.session_configuration_groups(KEYS) == GROUPS
    members = [key for _group, keys in GROUPS for key in keys]
    assert len(KEYS) == len(members) == len(set(members)) == 41 and set(members) == set(KEYS)
    assert [len(keys) for _group, keys in GROUPS] == [8, 13, 6, 6, 4, 4]


@pytest.mark.parametrize("key", KEYS)
def test_each_known_key_has_one_group_without_empty_headers(key):
    expected_group = next(group for group, members in GROUPS if key in members)
    assert settings_view.session_configuration_groups((key,)) == ((expected_group, (key,)),)


@pytest.mark.parametrize(
    "keys,expected",
    [
        ((), ()),
        (("future",), (("other", ("future",)),)),
        (
            ("Power", "power", "opaque", "<b>future</b>"),
            (("profile", ("power",)), ("other", ("Power", "opaque", "<b>future</b>"))),
        ),
        (
            ("min_demand", "journal_dir", "extra", "commodity_watchlist", "extra_two"),
            (
                ("files", ("journal_dir",)),
                ("markets", ("min_demand", "commodity_watchlist")),
                ("other", ("extra", "extra_two")),
            ),
        ),
    ],
)
def test_partial_and_unknown_placement_is_complete_and_preserves_relative_input_order(keys, expected):
    assert settings_view.session_configuration_groups(keys) == expected


def test_reversed_canonical_rows_reverse_members_but_never_the_group_order():
    assert settings_view.session_configuration_groups(tuple(reversed(KEYS))) == tuple(
        (group, tuple(reversed(members))) for group, members in GROUPS
    )


def forbidden(*_args, **_kwargs):
    pytest.fail("A group-only gesture attempted rendering, acquisition, persistence or text replacement")


@pytest.fixture
def ui(settings, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QTextCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QFormLayout, QMainWindow, QTabWidget, QVBoxLayout, QWidget

    from emerit.app import session_configuration_qt as module
    from emerit.app import views
    from emerit.app.settings_qt import ConfigValue

    app = QApplication.instance() or QApplication([])
    original_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    languages = {code: i18n.lang(code) for code in ("fr", "en")}
    hosts = []

    class Form(QFormLayout):
        def __init__(self, *args):
            super().__init__(*args)
            self.visibility_calls = []
            self.after_visibility = None
            self.after_take = None

        def setRowVisible(self, field, visible):  # noqa: N802 - owner calls this Python subclass
            self.visibility_calls.append((field, visible))
            super().setRowVisible(field, visible)
            if self.after_visibility is not None:
                callback, self.after_visibility = self.after_visibility, None
                callback()

        def takeRow(self, row):  # noqa: N802 - owner calls this Python subclass
            result = super().takeRow(row)
            if self.after_take is not None:
                callback, self.after_take = self.after_take, None
                callback()
            return result

    monkeypatch.setattr(module, "QFormLayout", Form)

    class Value(ConfigValue):
        def __init__(self, text):
            self.writes = []
            super().__init__(text)

        def setPlainText(self, text):  # noqa: N802 - Qt-compatible counting subclass
            self.writes.append(text)
            super().setPlainText(text)

    class Engine:
        def __init__(self):
            self.settings = settings
            self.clock = lambda: NOW
            self.stop_event = threading.Event()
            self.calls = []
            self.failure = None
            self.override = None

        def settings_view(self, *, expected_settings):
            assert expected_settings is self.settings
            self.calls.append(expected_settings)
            if self.failure is not None:
                raise self.failure
            return self.override if self.override is not None else views.settings_view(expected_settings)

    class Host(module.SessionConfigurationMixin, QMainWindow):
        def __init__(self):
            super().__init__()
            self.engine = Engine()
            self.quitting = False
            self.tabs = QTabWidget()
            self.settings_page = QWidget()
            self.settings_page.section = "advanced"
            self.other = QWidget()
            QVBoxLayout(self.settings_page).addWidget(self._build_session_configuration(Value))
            self.tabs.addTab(self.settings_page, "Synthetic Advanced")
            self.tabs.addTab(self.other, "Synthetic other")
            self.setCentralWidget(self.tabs)
            self.resize(944, 820)

    def make(language="fr"):
        i18n.install(language)
        host = Host()
        hosts.append(host)
        host.show()
        host.activateWindow()
        app.processEvents()
        host._sync_session_configuration()
        assert host._session_config_status == "received"
        return host

    def prohibit(host, *, gestures_only=False):
        for name in ("settings_view", "_read", "_write", "ui_state", "set_ui_state"):
            monkeypatch.setattr(host.engine, name, forbidden, raising=False)
        monkeypatch.setattr(views, "settings_view", forbidden)
        monkeypatch.setattr(type(settings), "describe", forbidden)
        if gestures_only:
            for name in (
                "_render_session_configuration",
                "_apply_session_configuration",
                "_sync_session_configuration",
            ):
                monkeypatch.setattr(host, name, forbidden)
            for field in host.session_configuration_values.values():
                monkeypatch.setattr(field, "setPlainText", forbidden)
            for button in host._session_config_group_buttons.values():
                monkeypatch.setattr(button, "setText", forbidden)

    def select(field):
        cursor = field.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        field.setTextCursor(cursor)
        return field.textCursor().selectedText()

    def visible(host, group):
        return [
            host.session_configuration_form.isRowVisible(host.session_configuration_values[key])
            for key in host._session_config_group_members[group]
        ]

    yield SimpleNamespace(
        make=make,
        app=app,
        languages=languages,
        prohibit=prohibit,
        select=select,
        visible=visible,
        Qt=Qt,
        QTest=QTest,
        Form=QFormLayout,
    )
    for host in hosts:
        host.engine.stop_event.set()
        host.hide()
        host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.setFont(original_font)
    i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_grouped_form_has_47_rows_and_preserves_canonical_order(ui, language):
    host = ui.make(language)
    snapshot = host._session_config_snapshot
    assert tuple(key for key, _raw in snapshot.rows) == KEYS
    assert tuple(host.session_configuration_values) == tuple(host._session_config_labels) == KEYS
    assert tuple(host._session_config_group_members.items()) == GROUPS
    assert host.session_configuration_form.rowCount() == 47
    row = 0
    for group, members in GROUPS:
        button = host._session_config_group_buttons[group]
        assert host.session_configuration_form.itemAt(row, ui.Form.ItemRole.SpanningRole).widget() is button
        assert button.isCheckable() and not button.isChecked()
        assert button.focusPolicy() == ui.Qt.FocusPolicy.StrongFocus
        assert button.arrowType() == ui.Qt.ArrowType.RightArrow
        assert ui.visible(host, group) == [False] * len(members)
        row += 1
        for key in members:
            label, field = host._session_config_labels[key], host.session_configuration_values[key]
            assert host.session_configuration_form.itemAt(row, ui.Form.ItemRole.LabelRole).widget() is label
            assert host.session_configuration_form.itemAt(row, ui.Form.ItemRole.FieldRole).widget() is field
            assert label.buddy() is field and host.session_configuration_form.labelForField(field) is label
            row += 1
    assert row == 47 and host.session_configuration_copy_help.isVisible()


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("gesture", ["click", "space"])
def test_group_gestures_change_only_visibility_and_ram_without_render_getter_epoch_or_text_writes(
    ui, language, gesture
):
    host = ui.make(language)
    fields = dict(host.session_configuration_values)
    selected = {key: ui.select(field) for key, field in fields.items()}
    snapshot, epoch, render = (
        host._session_config_snapshot,
        host._session_config_epoch,
        host._session_config_render_generation,
    )
    calls = list(host.engine.calls)
    ui.prohibit(host, gestures_only=True)
    for group in ("files", "network"):
        button = host._session_config_group_buttons[group]
        if gesture == "space":
            button.setFocus()
            ui.QTest.keyClick(button, ui.Qt.Key.Key_Space)
        else:
            button.click()
        assert host._session_config_group_open[group] and all(ui.visible(host, group))
    host._session_config_group_buttons["files"].click()
    assert not any(ui.visible(host, "files")) and all(ui.visible(host, "network"))
    assert host._session_config_snapshot is snapshot and host._session_config_epoch == epoch
    assert host._session_config_render_generation == render and host.engine.calls == calls
    assert host.session_configuration_values == fields
    assert {key: field.textCursor().selectedText() for key, field in fields.items()} == selected


@pytest.mark.parametrize("language", ["fr", "en"])
def test_global_copy_keeps_all_raw_pairs_when_every_group_is_closed(ui, language):
    host = ui.make(language)
    snapshot = host._session_config_snapshot
    assert all(not any(ui.visible(host, group)) for group, _members in GROUPS)
    ui.prohibit(host)
    title, notice = host._session_config_words
    expected = title + "\n" + notice + "\n\n" + "".join(f"{key} = {raw}\n" for key, raw in snapshot.rows)
    host.session_configuration_copy_button.click()
    assert ui.app.clipboard().text() == expected
    assert "offline_mode = False\n" in expected and "journal_backfill = True\n" in expected
    assert host._session_config_snapshot is snapshot and host._session_config_status == "received"


@pytest.mark.parametrize("language", ["fr", "en"])
def test_closed_rows_receive_new_values_and_language_without_losing_open_choices_or_same_text_selection(
    ui, monkeypatch, language
):
    host = ui.make(language)
    host._session_config_group_buttons["files"].click()
    fields, labels = dict(host.session_configuration_values), dict(host._session_config_labels)
    selected = ui.select(fields["journal_dir"])
    host.engine.settings = replace(host.engine.settings, offline_mode=True)
    host._sync_session_configuration()
    assert fields == host.session_configuration_values and labels == host._session_config_labels
    assert fields["offline_mode"].toPlainText() == ("oui" if language == "fr" else "yes")
    assert not any(ui.visible(host, "network")) and all(ui.visible(host, "files"))
    assert fields["journal_dir"].textCursor().selectedText() == selected
    target = "en" if language == "fr" else "fr"
    ui.prohibit(host)
    monkeypatch.setattr(i18n, "interface", lambda: ui.languages[target])
    host._render_session_configuration()
    assert fields["offline_mode"].toPlainText() == ("oui" if target == "fr" else "yes")
    assert not any(ui.visible(host, "network")) and all(ui.visible(host, "files"))
    host._session_config_group_buttons["network"].click()
    assert all(ui.visible(host, "network"))
    assert fields["journal_dir"].textCursor().selectedText() == selected


@pytest.mark.parametrize("language", ["fr", "en"])
def test_reordering_and_partial_unknown_rows_reuse_widgets_and_restore_group_visibility(ui, language):
    host = ui.make(language)
    host._session_config_group_buttons["files"].click()
    fields, labels = dict(host.session_configuration_values), dict(host._session_config_labels)
    buttons = dict(host._session_config_group_buttons)
    selected = ui.select(fields["journal_dir"])
    raw = dict(reversed(host._session_config_snapshot.rows))
    ui.prohibit(host)
    host._apply_session_configuration(session_configuration.receive(host.engine.settings, raw))
    assert tuple(host.session_configuration_values) == tuple(host._session_config_labels) == tuple(reversed(KEYS))
    assert host.session_configuration_values == fields and host._session_config_labels == labels
    assert host._session_config_group_buttons == buttons
    assert host._session_config_group_members == {group: tuple(reversed(members)) for group, members in GROUPS}
    assert all(ui.visible(host, "files")) and not any(ui.visible(host, "network"))
    assert fields["journal_dir"].textCursor().selectedText() == selected
    partial = {"future_key": "", "power": "True", "journal_dir": raw["journal_dir"], "Second": "False"}
    host._apply_session_configuration(session_configuration.receive(host.engine.settings, partial))
    assert tuple(host.session_configuration_values) == tuple(host._session_config_labels) == tuple(partial)
    assert tuple(host._session_config_group_members.items()) == (
        ("files", ("journal_dir",)),
        ("profile", ("power",)),
        ("other", ("future_key", "Second")),
    )
    assert host.session_configuration_form.rowCount() == 7
    assert host.session_configuration_values["journal_dir"] is fields["journal_dir"]
    assert host._session_config_group_buttons["files"] is buttons["files"] and ui.visible(host, "files") == [True]
    assert host.session_configuration_values["power"].toPlainText() == "True"
    host._session_config_group_buttons["other"].click()
    other_field = host.session_configuration_values["future_key"]
    host._apply_session_configuration(
        session_configuration.receive(host.engine.settings, {"journal_dir": raw["journal_dir"]})
    )
    assert "other" not in host._session_config_group_buttons
    host._apply_session_configuration(session_configuration.receive(host.engine.settings, partial))
    assert all(ui.visible(host, "other"))
    assert host.session_configuration_values["future_key"] is not other_field
    assert fields["journal_dir"].textCursor().selectedText() == selected


@pytest.mark.parametrize("focused_group", ["files", "profile"])
def test_closing_a_group_returns_focus_only_from_a_member_being_hidden(ui, focused_group):
    host = ui.make()
    for group in ("files", "profile"):
        host._session_config_group_buttons[group].click()
    field = host.session_configuration_values["journal_dir" if focused_group == "files" else "power"]
    field.setFocus()
    ui.app.processEvents()
    assert field.hasFocus()
    host._session_config_group_buttons["files"].click()
    if focused_group == "files":
        assert host._session_config_group_buttons["files"].hasFocus()
    else:
        assert field.hasFocus()


@pytest.mark.parametrize("change", ["hidden", "engine", "base", "owner", "stop", "unavailable"])
def test_incompatible_or_hidden_group_callbacks_cannot_reveal_rows_or_change_fold_choices(ui, change):
    host = ui.make()
    button = host._session_config_group_buttons["files"]
    choices = dict(host._session_config_group_open)
    if change == "hidden":
        host.tabs.setCurrentWidget(host.other)
    elif change == "engine":
        host.engine = type(host.engine)()
    elif change == "base":
        host.engine.settings = replace(host.engine.settings, data_dir=host.engine.settings.data_dir / "foreign")
    elif change == "owner":
        host._session_config_generation += 1
    elif change == "stop":
        host.engine.stop_event.set()
    else:
        host._session_config_status = "unavailable"
    host._session_config_unavailable() if change != "unavailable" else host._render_session_configuration()
    before = list(host.session_configuration_form.visibility_calls)
    ui.prohibit(host)
    button.toggled.emit(True)
    assert host._session_config_group_open == choices
    assert host.session_configuration_form.visibility_calls == before
    assert not any(ui.visible(host, "files"))


def test_removed_header_callback_is_rejected_during_and_after_row_reconciliation(ui):
    host = ui.make()
    raw = dict(host._session_config_snapshot.rows)
    old = host._session_config_group_buttons["network"]
    form = host.session_configuration_form
    attempted = []

    def during():
        before = len(form.visibility_calls)
        old.toggled.emit(True)
        attempted.append(len(form.visibility_calls) == before)

    form.after_take = during
    host._apply_session_configuration(
        session_configuration.receive(host.engine.settings, {"journal_dir": raw["journal_dir"]})
    )
    before = len(form.visibility_calls)
    old.toggled.emit(True)
    assert attempted == [True] and len(form.visibility_calls) == before
    assert tuple(host._session_config_group_buttons) == ("files",)
    assert host._session_config_snapshot.rows == (("journal_dir", raw["journal_dir"]),)


@pytest.mark.parametrize("change", ["same_group", "same_roundtrip", "other_group", "snapshot", "language"])
def test_newest_group_pass_or_snapshot_owns_reentrant_visibility_without_partial_independent_groups(
    ui, monkeypatch, change
):
    host = ui.make()
    form = host.session_configuration_form
    button = host._session_config_group_buttons["files"]
    old = host._session_config_snapshot
    nested_returned = False
    late = []
    original = form.setRowVisible

    def observed(field, visible):
        if nested_returned:
            late.append((field, visible))
        original(field, visible)

    monkeypatch.setattr(form, "setRowVisible", observed)

    def intervene():
        nonlocal nested_returned
        if change in {"same_group", "same_roundtrip"}:
            button.click()
            if change == "same_roundtrip":
                button.click()
        elif change == "other_group":
            host._session_config_group_buttons["network"].click()
        elif change == "snapshot":
            raw = dict(reversed(old.rows))
            raw["journal_dir"] = "new-snapshot-directory"
            host._apply_session_configuration(session_configuration.receive(host.engine.settings, raw))
        else:
            monkeypatch.setattr(i18n, "interface", lambda: ui.languages["en"])
            host._render_session_configuration()
        nested_returned = True

    form.after_visibility = intervene
    ui.prohibit(host)
    button.click()
    if change == "same_group":
        assert not any(ui.visible(host, "files")) and not late
    elif change == "other_group":
        assert all(ui.visible(host, "files")) and all(ui.visible(host, "network")) and late
    else:
        assert all(ui.visible(host, "files")) and not late
    if change == "snapshot":
        assert host._session_config_snapshot is not old
        assert host.session_configuration_values["journal_dir"].toPlainText() == "new-snapshot-directory"
        assert tuple(host.session_configuration_values) == tuple(host._session_config_labels) == tuple(reversed(KEYS))
    else:
        assert host._session_config_snapshot is old
    if change == "language":
        assert button.text() == "Journals and folders (8)"
        assert host._session_config_language is ui.languages["en"]
