# SPDX-License-Identifier: GPL-3.0-or-later
"""Duration explanations are presentation only; the accepted pairs remain exact."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import i18n
from emerit.app import settings_view
from emerit.app.session_configuration import to_text

NOW = datetime(2026, 10, 27, 9, tzinfo=UTC)

EXPECTED_DISPLAY_VALUES = {
    "fr": {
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

# Independently received domain/English contract, not the product metadata table.
LABELS = (
    (
        "eddn_max_age_hours",
        "Âge maximal accepté des messages EDDN (heures)\neddn_max_age_hours",
        "Maximum accepted EDDN message age (hours)\neddn_max_age_hours",
    ),
    (
        "eddn_future_tolerance_seconds",
        "Tolérance d’horodatage futur des messages EDDN (secondes)\neddn_future_tolerance_seconds",
        "EDDN future timestamp tolerance (seconds)\neddn_future_tolerance_seconds",
    ),
    (
        "eddn_idle_reconnect_seconds",
        "Inactivité EDDN avant reconnexion (secondes)\neddn_idle_reconnect_seconds",
        "EDDN inactivity before reconnection (seconds)\neddn_idle_reconnect_seconds",
    ),
    (
        "market_history_days",
        "Conservation de l’historique des marchés (jours)\nmarket_history_days",
        "Market history retention (days)\nmarket_history_days",
    ),
    (
        "pp_sample_interval_minutes",
        "Espacement des échantillons de l’historique Powerplay (minutes)\npp_sample_interval_minutes",
        "Powerplay history sample spacing (minutes)\npp_sample_interval_minutes",
    ),
    (
        "archive_days",
        "Journées complètes d’archives à rattraper (jours)\narchive_days",
        "Complete archive days to backfill (days)\narchive_days",
    ),
    (
        "history_retention_days",
        "Conservation de l’historique des factions et des conflits (jours)\nhistory_retention_days",
        "Faction and conflict history retention (days)\nhistory_retention_days",
    ),
    (
        "journal_poll_seconds",
        "Attente entre deux lectures des journaux (secondes)\njournal_poll_seconds",
        "Wait between journal reads (seconds)\njournal_poll_seconds",
    ),
    (
        "market_max_age_hours",
        "Seuil des prix anciens et âge maximal du marché de comparaison (heures)\nmarket_max_age_hours",
        "Old price threshold and maximum age of a comparison quote (hours)\nmarket_max_age_hours",
    ),
    (
        "market_fresh_hours",
        "Seuil d’ancienneté des prix à confirmer (heures)\nmarket_fresh_hours",
        "Price age threshold for confirmation (hours)\nmarket_fresh_hours",
    ),
    (
        "http_min_interval_seconds",
        "Espacement configuré des requêtes HTTP (secondes)\nhttp_min_interval_seconds",
        "Configured HTTP request spacing (seconds)\nhttp_min_interval_seconds",
    ),
    (
        "candidates_interval_minutes",
        "Intervalle configuré du calcul des destinations (minutes)\ncandidates_interval_minutes",
        "Configured destination calculation interval (minutes)\ncandidates_interval_minutes",
    ),
    (
        "markets_interval_hours",
        "Intervalle configuré de lecture des marchés Ardent (heures)\nmarkets_interval_hours",
        "Configured Ardent market reading interval (hours)\nmarkets_interval_hours",
    ),
    (
        "powerplay_interval_hours",
        "Intervalle général configuré des relevés Powerplay (heures)\npowerplay_interval_hours",
        "Configured general Powerplay observation interval (hours)\npowerplay_interval_hours",
    ),
    (
        "sites_interval_days",
        "Intervalle configuré de lecture des listes communautaires (jours)\nsites_interval_days",
        "Configured community list reading interval (days)\nsites_interval_days",
    ),
)

# Independently received D393 labels. The legacy engine below has no term receipt,
# so its stronghold_carrier_names label intentionally remains the exact raw key.
OTHER_LABELS = (
    ("journal_dir", "Dossier des journaux du jeu\njournal_dir", "Game journals folder\njournal_dir"),
    ("data_dir", "Dossier des données d’Emerit\ndata_dir", "Emerit data folder\ndata_dir"),
    ("offline_mode", "Mode hors ligne\noffline_mode", "Offline mode\noffline_mode"),
    ("log_level", "Niveau de détail du journal technique\nlog_level", "Technical log detail level\nlog_level"),
    ("eddn_enabled", "Activation de la réception EDDN\neddn_enabled", "EDDN reception enabled\neddn_enabled"),
    ("eddn_relay", "Adresse du relais EDDN\neddn_relay", "EDDN relay address\neddn_relay"),
    (
        "bubble_radius_ly",
        "Rayon des observations autour de Sol (AL)\nbubble_radius_ly",
        "Observation radius around Sol (LY)\nbubble_radius_ly",
    ),
    (
        "commodity_watchlist",
        "Liste configurée de marchandises suivies\ncommodity_watchlist",
        "Configured commodity watchlist\ncommodity_watchlist",
    ),
    (
        "keep_carrier_markets",
        "Conservation des marchés de vaisseaux de joueurs ou d’escadron\nkeep_carrier_markets",
        "Retention of markets on player or squadron ships\nkeep_carrier_markets",
    ),
    (
        "journal_backfill",
        "Import de l’historique des journaux\njournal_backfill",
        "Journal history import\njournal_backfill",
    ),
    ("power", "Puissance configurée\npower", "Configured power\npower"),
    ("required_pad", "Taille de pad requise\nrequired_pad", "Required landing pad size\nrequired_pad"),
    ("mining_methods", "Méthodes de minage configurées\nmining_methods", "Configured mining methods\nmining_methods"),
    ("reference_system", "Point de départ du profil\nreference_system", "Profile origin\nreference_system"),
    ("seed_url", "Adresse du manifeste des données de départ\nseed_url", "Starter data manifest address\nseed_url"),
    (
        "update_install",
        "Installation automatique au démarrage (version installée)\nupdate_install",
        "Automatic installation at startup (installed copy)\nupdate_install",
    ),
    ("update_check", "Vérification automatique de mise à jour\nupdate_check", "Automatic update check\nupdate_check"),
    ("update_url", "Adresse du manifeste des mises à jour\nupdate_url", "Update manifest address\nupdate_url"),
    (
        "market_radius_ly",
        "Rayon configuré de lecture des marchés (AL)\nmarket_radius_ly",
        "Configured market reading radius (LY)\nmarket_radius_ly",
    ),
    ("min_demand", "Seuil de demande configuré\nmin_demand", "Configured demand threshold\nmin_demand"),
    ("rules_file", "Fichier de règles\nrules_file", "Rules file\nrules_file"),
    ("jobs_enabled", "Activation des tâches automatiques\njobs_enabled", "Automatic tasks enabled\njobs_enabled"),
    (
        "enrich_per_run",
        "Limite configurée de systèmes à compléter par passage\nenrich_per_run",
        "Configured system enrichment limit per pass\nenrich_per_run",
    ),
    ("db_path", "Fichier de base de données\ndb_path", "Database file\ndb_path"),
    ("log_dir", "Dossier du journal technique\nlog_dir", "Technical log folder\nlog_dir"),
)


@pytest.mark.parametrize("language,index", [("fr", 1), ("en", 2)])
@pytest.mark.parametrize("entry", LABELS, ids=[entry[0] for entry in LABELS])
def test_all_fifteen_duration_explanations_and_four_units_match_the_received_contract(language, index, entry):
    assert settings_view.session_configuration_label(entry[0], i18n.lang(language)) == entry[index]


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("key", ["journal_dir", "custom_seconds", "EDDN_MAX_AGE_HOURS", "<b>extra_hours</b>"])
def test_unknown_technical_names_are_exact_and_do_not_infer_units_or_case(key, language):
    # Retain the inherited journal_dir case ID while asserting its newly known label.
    expected = (
        ("Dossier des journaux du jeu\njournal_dir" if language == "fr" else "Game journals folder\njournal_dir")
        if key == "journal_dir"
        else key
    )
    assert settings_view.session_configuration_label(key, i18n.lang(language)) == expected


@pytest.fixture
def ui(settings, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QFont, QTextCursor
    from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QTabWidget, QVBoxLayout, QWidget

    from emerit.app import session_configuration_qt as module
    from emerit.app import views
    from emerit.app.settings_qt import ConfigValue

    app = QApplication.instance() or QApplication([])
    previous_font = QFont(app.font())
    app.setFont(QFont("Segoe UI", 9))
    english = i18n.lang("en")
    hosts = []

    class Label(QLabel):
        def __init__(self, *args):
            self.text_writes = []
            super().__init__(*args)

        def setText(self, text):  # noqa: N802 - Qt-compatible counting subclass
            self.text_writes.append(text)
            super().setText(text)

    class Value(ConfigValue):
        def __init__(self, text):
            self.text_writes = []
            super().__init__(text)

        def setPlainText(self, text):  # noqa: N802 - Qt-compatible counting subclass
            self.text_writes.append(text)
            super().setPlainText(text)

    monkeypatch.setattr(module, "QLabel", Label)

    class Engine:
        def __init__(self, override=None):
            self.settings = settings
            self.calls = []
            self.stop_event = threading.Event()
            self.override = override
            self.failure = None

        def clock(self):
            return NOW

        def settings_view(self, *, expected_settings):
            assert expected_settings is self.settings
            self.calls.append(expected_settings)
            if self.failure is not None:
                raise self.failure
            return self.override if self.override is not None else views.settings_view(expected_settings)

        def ui_state(self, *_args):
            pytest.fail("Label rendering must not read preferences")

        def set_ui_state(self, *_args):
            pytest.fail("Label rendering must not write preferences")

    class Host(module.SessionConfigurationMixin, QMainWindow):
        def __init__(self, override=None):
            super().__init__()
            self.engine = Engine(override)
            self.settings = replace(settings)
            self.quitting = False
            self.tabs = QTabWidget()
            self.settings_page = QWidget()
            self.settings_page.section = "advanced"
            layout = QVBoxLayout(self.settings_page)
            layout.addWidget(self._build_session_configuration(value_factory=Value))
            self.tabs.addTab(self.settings_page, "Synthetic Advanced")
            self.setCentralWidget(self.tabs)
            self.resize(944, 800)

    class Clipboard:
        def __init__(self):
            self.operations = []
            self.payload = None

        def setText(self, text):  # noqa: N802 - Qt-compatible RAM facade
            self.operations.append("set")
            self.payload = text

        def text(self):
            assert self.operations and self.operations[-1] == "set"
            self.operations.append("read")
            return self.payload

    clipboard = Clipboard()
    monkeypatch.setattr(module, "QApplication", SimpleNamespace(clipboard=lambda: clipboard))

    def make(*, language="fr", override=None):
        i18n.install(language)
        host = Host(override)
        hosts.append(host)
        host.show()
        app.processEvents()
        host._sync_session_configuration()
        assert host._session_config_status == "received"
        return host

    def prohibit(host):
        def forbidden(*_args, **_kwargs):
            pytest.fail("A label-only render/copy attempted acquisition or persistence")

        monkeypatch.setattr(host.engine, "settings_view", forbidden)
        monkeypatch.setattr(views, "settings_view", forbidden)
        monkeypatch.setattr(type(settings), "describe", forbidden)
        monkeypatch.setattr(host.engine, "_read", forbidden, raising=False)
        monkeypatch.setattr(host.engine, "_write", forbidden, raising=False)

    yield SimpleNamespace(
        make=make,
        app=app,
        english=english,
        clipboard=clipboard,
        prohibit=prohibit,
        views=views,
        Qt=Qt,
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
def test_language_only_render_keeps_complete_pairs_widgets_selection_and_copy_owners(ui, monkeypatch, previous):
    host = ui.make()
    expected_rows = tuple(ui.views.settings_view(host.engine.settings).items())
    assert len(expected_rows) == 41
    if previous:
        host.engine.settings = replace(host.engine.settings, required_pad="L")
        host.engine.failure = RuntimeError("Synthetic unavailable observation")
        host._sync_session_configuration()
        assert host._session_config_status == "previous"
    snapshot = host._session_config_snapshot
    words_before = host._session_config_words
    copy_before = to_text(snapshot, title=words_before[0], notice=words_before[1])
    assert snapshot.rows == expected_rows
    labels = dict(host._session_config_labels)
    fields = dict(host.session_configuration_values)
    form_rows = host.session_configuration_form.rowCount()
    field = fields["journal_dir"]
    cursor = field.textCursor()
    cursor.select(ui.QTextCursor.SelectionType.Document)
    field.setTextCursor(cursor)
    selection = field.textCursor().selectedText()
    field_writes = {key: list(value.text_writes) for key, value in fields.items()}
    calls = list(host.engine.calls)
    expected_fr = {key: french for key, french, _english in (*LABELS, *OTHER_LABELS)}
    assert {key: label.text() for key, label in labels.items()} == {
        key: expected_fr.get(key, key) for key, _value in expected_rows
    }
    assert {key: value.toPlainText() for key, value in fields.items()} == {
        **dict(expected_rows),
        **EXPECTED_DISPLAY_VALUES["fr"],
    }

    ui.prohibit(host)
    monkeypatch.setattr(i18n, "interface", lambda: ui.english)
    host._render_session_configuration()
    expected_en = {key: english for key, _french, english in (*LABELS, *OTHER_LABELS)}
    assert {key: label.text() for key, label in host._session_config_labels.items()} == {
        key: expected_en.get(key, key) for key, _value in expected_rows
    }
    assert host._session_config_language is ui.english
    assert host._session_config_snapshot is snapshot and snapshot.rows == expected_rows
    assert to_text(snapshot, title=words_before[0], notice=words_before[1]) == copy_before
    assert host._session_config_labels == labels and host.session_configuration_values == fields
    assert host.session_configuration_form.rowCount() == form_rows
    assert tuple(host.session_configuration_values) == tuple(key for key, _value in expected_rows)
    for key, _value in expected_rows:
        label, value = labels[key], fields[key]
        assert label.textFormat() == ui.Qt.TextFormat.PlainText and label.wordWrap()
        assert label.buddy() is value and host.session_configuration_form.labelForField(value) is label
        expected = EXPECTED_DISPLAY_VALUES["en"].get(key, dict(expected_rows)[key])
        expected_writes = field_writes[key] + ([expected] if key in EXPECTED_DISPLAY_VALUES["en"] else [])
        assert value.toPlainText() == expected and value.text_writes == expected_writes
    assert field.textCursor().selectedText() == selection and host.engine.calls == calls
    field_writes = {key: list(value.text_writes) for key, value in fields.items()}
    label_writes = {key: list(label.text_writes) for key, label in labels.items()}
    host._render_session_configuration()
    host._render_session_configuration()
    assert {key: label.text_writes for key, label in labels.items()} == label_writes
    assert {key: value.text_writes for key, value in fields.items()} == field_writes
    assert host.engine.calls == calls

    notice = (
        "Reading unavailable. Previously received values are still shown."
        if previous
        else "Values read when this view was opened."
    )
    expected_copy = "Session configuration\n" + notice + "\n\n"
    expected_copy += "".join(f"{key} = {value}\n" for key, value in expected_rows)
    assert host._session_config_words == ("Session configuration", notice)
    host.session_configuration_copy_button.click()
    assert ui.clipboard.operations == ["set", "read"] and ui.clipboard.payload == expected_copy
    assert host.statusBar().currentMessage() == "Displayed configuration copied."
    assert host.session_configuration_status.text() == notice and host.engine.calls == calls
    assert host._session_config_snapshot is snapshot and field.textCursor().selectedText() == selection


@pytest.mark.parametrize("language", ["fr", "en"])
def test_unknown_html_keys_and_unformatted_values_stay_plain_exact_and_copy_in_received_order(ui, language):
    values = {
        "custom_seconds": "",
        "<b>extra_hours</b>": "  valeur Ω\nseconde\n",
        "EDDN_MAX_AGE_HOURS": "0",
        "eddn_max_age_hours": "-1.00",
    }
    host = ui.make(language=language, override=values)
    expected_rows = tuple(values.items())
    assert host._session_config_snapshot.rows == expected_rows
    assert tuple(host.session_configuration_values) == tuple(values)
    for key in tuple(values)[:3]:
        label = host._session_config_labels[key]
        assert label.text() == key and label.textFormat() == ui.Qt.TextFormat.PlainText
    assert {key: field.toPlainText() for key, field in host.session_configuration_values.items()} == values
    field = host.session_configuration_values["<b>extra_hours</b>"]
    cursor = field.textCursor()
    cursor.select(ui.QTextCursor.SelectionType.Document)
    field.setTextCursor(cursor)
    selection = field.textCursor().selectedText()
    ui.prohibit(host)
    host._render_session_configuration()
    host.session_configuration_copy_button.click()
    heading = (
        "Configuration de session\nValeurs lues à l'ouverture de cette vue.\n\n"
        if language == "fr"
        else "Session configuration\nValues read when this view was opened.\n\n"
    )
    assert ui.clipboard.payload == (
        heading
        + "custom_seconds = \n<b>extra_hours</b> =   valeur Ω\nseconde\n\n"
        + "EDDN_MAX_AGE_HOURS = 0\neddn_max_age_hours = -1.00\n"
    )
    assert ui.clipboard.operations == ["set", "read"] and field.textCursor().selectedText() == selection
    assert host._session_config_snapshot.rows == expected_rows


@pytest.mark.parametrize("change", ["engine", "base", "owner", "stop"])
def test_foreign_or_stopped_content_is_hidden_without_projecting_its_labels(ui, monkeypatch, change):
    host = ui.make()
    old_engine = host.engine
    old_calls = list(old_engine.calls)
    snapshot = host._session_config_snapshot
    labels = dict(host._session_config_labels)
    label_writes = {key: list(label.text_writes) for key, label in labels.items()}
    if change == "engine":
        host.engine = type(host.engine)()
    elif change == "base":
        host.engine.settings = replace(host.engine.settings, data_dir=host.engine.settings.data_dir / "foreign")
    elif change == "owner":
        host._session_config_generation += 1
    else:
        host.engine.stop_event.set()
    ui.prohibit(host)

    def forbidden(*_args):
        pytest.fail("An incompatible snapshot must not project duration labels")

    monkeypatch.setattr(settings_view, "session_configuration_label", forbidden)
    monkeypatch.setattr(i18n, "interface", lambda: ui.english)
    host._session_config_unavailable()
    assert host._session_config_status == "unavailable" and host._session_config_snapshot is snapshot
    assert not host._session_config_content.isVisible() and not host.session_configuration_copy_button.isEnabled()
    assert host._session_config_labels == labels
    assert {key: label.text_writes for key, label in labels.items()} == label_writes
    assert old_engine.calls == old_calls
