# SPDX-License-Identifier: GPL-3.0-or-later
"""Six configured flags have localised values while accepted pairs stay raw."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from emerit import i18n, terms
from emerit.app import session_configuration, settings_view

NOW = datetime(2026, 10, 27, 11, tzinfo=UTC)
BOOLEAN_KEYS = (
    "offline_mode",
    "eddn_enabled",
    "keep_carrier_markets",
    "journal_backfill",
    "update_check",
    "update_install",
    "jobs_enabled",
)
OTHER_KEYS = (
    "journal_dir",
    "data_dir",
    "log_level",
    "eddn_relay",
    "eddn_max_age_hours",
    "eddn_future_tolerance_seconds",
    "eddn_idle_reconnect_seconds",
    "market_history_days",
    "pp_sample_interval_minutes",
    "bubble_radius_ly",
    "commodity_watchlist",
    "archive_days",
    "history_retention_days",
    "journal_poll_seconds",
    "stronghold_carrier_names",
    "power",
    "required_pad",
    "mining_methods",
    "reference_system",
    "seed_url",
    "update_url",
    "market_radius_ly",
    "market_max_age_hours",
    "market_fresh_hours",
    "min_demand",
    "http_min_interval_seconds",
    "rules_file",
    "candidates_interval_minutes",
    "markets_interval_hours",
    "powerplay_interval_hours",
    "sites_interval_days",
    "enrich_per_run",
    "db_path",
    "log_dir",
)
EXPECTED = {
    "fr": {
        "rules_file": "(règles embarquées)",
        "offline_mode": "non",
        "eddn_enabled": "non",
        "keep_carrier_markets": "non",
        "journal_backfill": "oui",
        "update_check": "oui",
        "update_install": "oui",
        "jobs_enabled": "oui",
    },
    "en": {
        "rules_file": "(built-in rules)",
        "offline_mode": "no",
        "eddn_enabled": "no",
        "keep_carrier_markets": "no",
        "journal_backfill": "yes",
        "update_check": "yes",
        "update_install": "yes",
        "jobs_enabled": "yes",
    },
}
FLIPPED = {
    "fr": {
        "offline_mode": "oui",
        "eddn_enabled": "oui",
        "keep_carrier_markets": "oui",
        "journal_backfill": "non",
        "update_check": "non",
        "update_install": "non",
        "jobs_enabled": "non",
    },
    "en": {
        "offline_mode": "yes",
        "eddn_enabled": "yes",
        "keep_carrier_markets": "yes",
        "journal_backfill": "no",
        "update_check": "no",
        "update_install": "no",
        "jobs_enabled": "no",
    },
}
HELP = {
    "fr": "La copie complète conserve les valeurs techniques True/False.",
    "en": "The full copy keeps the technical values True/False.",
}


def forbidden(*_args, **_kwargs):
    pytest.fail("A value-only projection attempted acquisition, persistence or a resource lookup")


@pytest.mark.parametrize("key", BOOLEAN_KEYS)
@pytest.mark.parametrize(
    "language,raw,expected",
    [("fr", "True", "oui"), ("fr", "False", "non"), ("en", "True", "yes"), ("en", "False", "no")],
)
def test_seven_exact_keys_and_two_canonical_strings_use_the_captured_interface_language(
    monkeypatch, key, language, raw, expected
):
    lang = i18n.lang(language)
    for name in ("entry", "tip", "term", "lexicon", "current"):
        monkeypatch.setattr(terms, name, forbidden)
    monkeypatch.setattr(i18n, "interface", forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    assert settings_view.session_configuration_value(key, raw, lang) == expected


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("key", BOOLEAN_KEYS)
@pytest.mark.parametrize("raw", ["true", "FALSE", "1", "0", " True", "False ", "True\n", "", "None", "oui"])
def test_noncanonical_flag_strings_are_returned_byte_for_byte_without_parsing_or_truthiness(language, key, raw):
    assert settings_view.session_configuration_value(key, raw, i18n.lang(language)) == raw


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    "key", ["custom_enabled", "OFFLINE_MODE", "jobs_Enabled", "<b>update_check</b>", "offline_mode ", "unknown"]
)
@pytest.mark.parametrize("raw", ["True", "False"])
def test_unknown_and_near_matching_names_never_localise_a_boolean_looking_string(language, key, raw):
    assert settings_view.session_configuration_value(key, raw, i18n.lang(language)) == raw


@pytest.mark.parametrize("language", ["fr", "en"])
def test_all_thirty_four_other_canonical_keys_keep_true_false_and_opaque_text_unchanged(language):
    assert len(OTHER_KEYS) == 34 and not set(OTHER_KEYS) & set(BOOLEAN_KEYS)
    for key in OTHER_KEYS:
        for raw in ("True", "False", "  Ω <raw>\nsecond line\n", ""):
            assert settings_view.session_configuration_value(key, raw, i18n.lang(language)) == raw


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("status", ["received", "previous", "unavailable"])
def test_copy_explanation_is_separate_from_the_observation_notice_and_global_copy_words(language, status):
    view = settings_view.session_configuration_view(status, i18n.lang(language))
    assert view["copy_help"] == HELP[language]
    assert view["status"] != HELP[language] and "True/False" not in view["status"]


@pytest.fixture
def ui(settings, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QTextCursor
    from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

    from emerit.app import views
    from emerit.app.session_configuration_qt import SessionConfigurationMixin
    from emerit.app.settings_qt import ConfigValue

    app = QApplication.instance() or QApplication([])
    original_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    languages = {code: i18n.lang(code) for code in ("fr", "en")}
    hosts = []

    class Value(ConfigValue):
        def __init__(self, text):
            self.writes = []
            self.on_set = None
            super().__init__(text)

        def setPlainText(self, text):  # noqa: N802 - Qt-compatible counting subclass
            self.writes.append(text)
            super().setPlainText(text)
            if self.on_set is not None:
                callback, self.on_set = self.on_set, None
                callback()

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

    class Host(SessionConfigurationMixin, QMainWindow):
        def __init__(self, unavailable):
            super().__init__()
            self.engine = Engine()
            if unavailable:
                self.engine.failure = RuntimeError("synthetic unavailable first observation")
            self.quitting = False
            self.tabs = QTabWidget()
            self.settings_page = QWidget()
            self.settings_page.section = "advanced"
            self.other = QWidget()
            layout = QVBoxLayout(self.settings_page)
            layout.addWidget(self._build_session_configuration(value_factory=Value))
            self.tabs.addTab(self.settings_page, "Synthetic Advanced")
            self.tabs.addTab(self.other, "Synthetic other")
            self.setCentralWidget(self.tabs)
            self.resize(944, 820)

    def make(language="fr", *, unavailable=False):
        i18n.install(language)
        host = Host(unavailable)
        hosts.append(host)
        host.show()
        app.processEvents()
        host._sync_session_configuration()
        assert host._session_config_status == ("unavailable" if unavailable else "received")
        return host

    def prohibit(host):
        for name in ("settings_view", "_read", "_write", "ui_state", "set_ui_state"):
            monkeypatch.setattr(host.engine, name, forbidden, raising=False)
        monkeypatch.setattr(views, "settings_view", forbidden)
        monkeypatch.setattr(type(settings), "describe", forbidden)
        for name in ("entry", "tip", "term", "lexicon", "current"):
            monkeypatch.setattr(terms, name, forbidden)
        monkeypatch.setattr(Path, "read_text", forbidden)
        monkeypatch.setattr(Path, "read_bytes", forbidden)

    def selections(host):
        result = {}
        for key, field in host.session_configuration_values.items():
            cursor = field.textCursor()
            cursor.select(QTextCursor.SelectionType.Document)
            field.setTextCursor(cursor)
            result[key] = field.textCursor().selectedText()
        return result

    yield SimpleNamespace(
        make=make, app=app, languages=languages, prohibit=prohibit, selections=selections, Qt=Qt, views=views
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
def test_initial_fields_are_created_with_displayed_values_once_while_snapshot_and_copy_remain_raw(ui, language):
    host = ui.make(language)
    snapshot = host._session_config_snapshot
    raw = ui.views.settings_view(host.engine.settings)
    assert snapshot.rows == tuple(raw.items()) and len(raw) == 41
    assert set(raw) == set(BOOLEAN_KEYS) | set(OTHER_KEYS)
    expected = {**raw, **EXPECTED[language]}
    assert {key: field.toPlainText() for key, field in host.session_configuration_values.items()} == expected
    assert {key: field.writes for key, field in host.session_configuration_values.items()} == {
        key: [value] for key, value in expected.items()
    }
    assert all(raw[key] in {"True", "False"} for key in BOOLEAN_KEYS)
    assert host.session_configuration_copy_help.text() == HELP[language]
    assert host.session_configuration_copy_help.isVisible()
    assert host.session_configuration_copy_help.textFormat() == ui.Qt.TextFormat.PlainText
    assert host.session_configuration_copy_help.wordWrap()
    assert host.engine.calls == [host.engine.settings]


@pytest.mark.parametrize("language", ["fr", "en"])
def test_same_values_on_a_new_snapshot_and_repeated_renders_never_write_or_lose_selection(ui, language):
    host = ui.make(language)
    old = host._session_config_snapshot
    widgets = dict(host.session_configuration_values)
    selected = ui.selections(host)
    before = {key: list(field.writes) for key, field in widgets.items()}
    host.engine.settings = replace(host.engine.settings)
    host._sync_session_configuration()
    assert host._session_config_snapshot is not old and host._session_config_snapshot.rows == old.rows
    assert len(host.engine.calls) == 2
    ui.prohibit(host)
    host._render_session_configuration()
    host._render_session_configuration()
    assert host.session_configuration_values == widgets
    assert {key: field.writes for key, field in widgets.items()} == before
    assert {key: field.textCursor().selectedText() for key, field in widgets.items()} == selected


@pytest.mark.parametrize("source,target", [("fr", "en"), ("en", "fr")])
def test_language_only_render_updates_translated_fields_without_reacquisition(ui, monkeypatch, source, target):
    host = ui.make(source)
    snapshot = host._session_config_snapshot
    widgets = dict(host.session_configuration_values)
    selected = ui.selections(host)
    before = {key: list(field.writes) for key, field in widgets.items()}
    calls = list(host.engine.calls)
    ui.prohibit(host)
    monkeypatch.setattr(i18n, "interface", lambda: ui.languages[target])
    host._render_session_configuration()
    assert host._session_config_snapshot is snapshot and host.engine.calls == calls
    assert host.session_configuration_values == widgets
    assert {key: field.toPlainText() for key, field in widgets.items()} == {**dict(snapshot.rows), **EXPECTED[target]}
    assert {key: field.writes for key, field in widgets.items()} == {
        key: before[key] + ([EXPECTED[target][key]] if key in EXPECTED[target] else []) for key in widgets
    }
    for key in set(OTHER_KEYS) - EXPECTED[target].keys():
        assert widgets[key].textCursor().selectedText() == selected[key]
    after = {key: list(field.writes) for key, field in widgets.items()}
    host._render_session_configuration()
    assert {key: field.writes for key, field in widgets.items()} == after
    assert host.session_configuration_copy_help.text() == HELP[target]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("key", BOOLEAN_KEYS)
def test_one_real_flag_change_updates_only_its_existing_widget(ui, language, key):
    host = ui.make(language)
    old = host._session_config_snapshot
    widgets = dict(host.session_configuration_values)
    selected = ui.selections(host)
    before = {name: list(field.writes) for name, field in widgets.items()}
    host.engine.settings = replace(host.engine.settings, **{key: not getattr(host.engine.settings, key)})
    host._sync_session_configuration()
    snapshot = host._session_config_snapshot
    raw = ui.views.settings_view(host.engine.settings)
    assert snapshot is not old and snapshot.rows == tuple(raw.items())
    expected = {**raw, **EXPECTED[language], key: FLIPPED[language][key]}
    assert {name: field.toPlainText() for name, field in widgets.items()} == expected
    assert host.session_configuration_values == widgets
    for name, field in widgets.items():
        assert field.writes == before[name] + ([FLIPPED[language][key]] if name == key else [])
        if name != key:
            assert field.textCursor().selectedText() == selected[name]
    assert len(host.engine.calls) == 2


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("key", BOOLEAN_KEYS)
def test_individual_selection_copies_displayed_text_and_global_button_copies_all_raw_pairs(ui, language, key):
    host = ui.make(language)
    snapshot = host._session_config_snapshot
    field = host.session_configuration_values[key]
    ui.selections(host)
    ui.prohibit(host)
    # Qt's offscreen platform owns this RAM clipboard; no clipboard or copy override.
    field.copy()
    assert ui.app.clipboard().text() == EXPECTED[language][key]
    words = host._session_config_words
    expected = words[0] + "\n" + words[1] + "\n\n" + "".join(f"{name} = {raw}\n" for name, raw in snapshot.rows)
    host.session_configuration_copy_button.click()
    assert ui.app.clipboard().text() == expected
    assert HELP[language] not in expected and len(snapshot.rows) == 41
    assert field.textCursor().selectedText() == EXPECTED[language][key]
    assert host._session_config_snapshot is snapshot


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    "state",
    ["received", "previous", "unavailable", "hidden", "foreign_engine", "foreign_base", "foreign_owner", "stopped"],
)
def test_copy_explanation_follows_only_compatible_exposed_received_content(ui, language, state):
    host = ui.make(language, unavailable=state == "unavailable")
    snapshot = host._session_config_snapshot
    if state == "previous":
        host.engine.settings = replace(host.engine.settings)
        host.engine.failure = RuntimeError("synthetic failed later observation")
        host._sync_session_configuration()
    elif state == "hidden":
        host.tabs.setCurrentWidget(host.other)
        host._sync_session_configuration(hidden=True)
    elif state == "foreign_engine":
        host.engine = type(host.engine)()
        host._session_config_unavailable()
    elif state == "foreign_base":
        host.engine.settings = replace(host.engine.settings, data_dir=host.engine.settings.data_dir / "foreign")
        host._session_config_unavailable()
    elif state == "foreign_owner":
        host._session_config_generation += 1
        host._session_config_unavailable()
    elif state == "stopped":
        host.engine.stop_event.set()
        host._session_config_unavailable()
    ui.prohibit(host)
    host._render_session_configuration()
    expected_visible = state in {"received", "previous"}
    assert host.session_configuration_copy_help.isVisible() is expected_visible
    assert host.session_configuration_copy_help.text() == HELP[language]
    assert host.session_configuration_copy_button.isEnabled() is expected_visible
    assert host._session_config_snapshot is snapshot
    if state == "previous":
        assert host._session_config_status == "previous"
        assert {key: field.toPlainText() for key, field in host.session_configuration_values.items()} == {
            **dict(snapshot.rows),
            **EXPECTED[language],
        }


@pytest.mark.parametrize("stage", ["before_setter", "after_setter"])
@pytest.mark.parametrize("change", ["snapshot", "status", "language", "language_roundtrip"])
@pytest.mark.parametrize("source,target", [("fr", "en"), ("en", "fr")])
def test_a_reentrant_render_change_cannot_restore_old_values_or_observation_prose(
    ui, monkeypatch, stage, change, source, target
):
    host = ui.make(source)
    old = host._session_config_snapshot
    widgets = dict(host.session_configuration_values)
    first = widgets["offline_mode"]
    newer = []
    monkeypatch.setattr(i18n, "interface", lambda: ui.languages[target])

    def intervene():
        if change == "snapshot":
            raw = dict(old.rows)
            raw["offline_mode"] = "True"
            raw["journal_dir"] = "synthetic-new-snapshot-path"
            incoming = session_configuration.receive(host.engine.settings, raw)
            newer.append(incoming)
            host._apply_session_configuration(incoming)
        elif change == "status":
            host._session_config_status = "previous"
            host._render_session_configuration()
        else:
            monkeypatch.setattr(i18n, "interface", lambda: ui.languages[source])
            host._render_session_configuration()
            if change == "language_roundtrip":
                monkeypatch.setattr(i18n, "interface", lambda: ui.languages[target])

    if stage == "after_setter":
        first.on_set = intervene
    else:
        present = settings_view.session_configuration_value
        pending = True

        def reentrant(key, raw, lang, **kwargs):
            nonlocal pending
            value = present(key, raw, lang, **kwargs)
            if key == "offline_mode" and pending:
                pending = False
                intervene()
            return value

        monkeypatch.setattr(settings_view, "session_configuration_value", reentrant)
    ui.prohibit(host)
    host._render_session_configuration()
    expected_lang = source if change in {"language", "language_roundtrip"} else target
    snapshot = newer[0] if change == "snapshot" else old
    expected = {**dict(snapshot.rows), **EXPECTED[expected_lang]}
    if change == "snapshot":
        expected["offline_mode"] = FLIPPED[expected_lang]["offline_mode"]
    assert host._session_config_snapshot is snapshot
    assert {key: field.toPlainText() for key, field in widgets.items()} == expected
    assert host.session_configuration_values == widgets
    expected_status = "previous" if change == "status" else "received"
    assert host._session_config_status == expected_status
    notice = {
        ("fr", "received"): "Valeurs lues à l'ouverture de cette vue.",
        ("en", "received"): "Values read when this view was opened.",
        ("fr", "previous"): "Lecture indisponible. Les valeurs précédemment reçues restent affichées.",
        ("en", "previous"): "Reading unavailable. Previously received values are still shown.",
    }[expected_lang, expected_status]
    assert host.session_configuration_status.text() == notice
    assert host._session_config_words == (
        "Configuration de session" if expected_lang == "fr" else "Session configuration",
        notice,
    )
    assert host._session_config_language is ui.languages[expected_lang]
    assert host.session_configuration_copy_help.text() == HELP[expected_lang]
    assert host.session_configuration_copy_help.isVisible()


@pytest.mark.parametrize("language,expected", [("fr", "(règles embarquées)"), ("en", "(built-in rules)")])
def test_default_rules_label_keeps_a_custom_path_and_the_canonical_value(language, expected):
    lang = i18n.lang(language)
    raw = "(règles embarquées)"
    assert settings_view.session_configuration_value("rules_file", raw, lang, built_in_rules=True) == expected
    assert settings_view.session_configuration_value("rules_file", raw, lang) == raw
    assert (
        settings_view.session_configuration_value("rules_file", "custom.toml", lang, built_in_rules=True)
        == "custom.toml"
    )
