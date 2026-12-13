# SPDX-License-Identifier: GPL-3.0-or-later
"""Human labels use canonical RAM receipts without changing session data."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from emerit import i18n, terms
from emerit.app import session_configuration, settings_view

NOW = datetime(2026, 10, 27, 10, tzinfo=UTC)
KEY = "stronghold_carrier_names"
WORDS = {"fr": "  Client FR <synthétique> Ω  ", "en": "  Synthetic EN <Client> Ω  "}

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

# Independent literals from the closed domain/English contract, not product metadata.
OTHER = (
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
    (KEY, "Noms reconnus : {0}\nstronghold_carrier_names", "Recognised names: {0}\nstronghold_carrier_names"),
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


def forbidden(*_args, **_kwargs):
    pytest.fail("A RAM-only configuration operation acquired or persisted external state")


def block_resources(monkeypatch):
    for name in ("entry", "tip", "term", "lexicon", "current"):
        monkeypatch.setattr(terms, name, forbidden)
    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)


def block_engine(monkeypatch, engine):
    for name in ("_read", "_write", "ui_state", "game_terms", "set_ui_state", "settings_view"):
        monkeypatch.setattr(engine, name, forbidden)
    monkeypatch.setattr(type(engine.settings), "describe", forbidden)


@pytest.mark.parametrize("language,index", [("fr", 1), ("en", 2)])
@pytest.mark.parametrize("row", OTHER, ids=[row[0] for row in OTHER])
def test_other_twenty_five_labels_have_exact_received_words_and_two_distance_units(monkeypatch, language, index, row):
    lang = i18n.lang(language)
    term = session_configuration.TermReceipt(object(), 4, "en", lang, WORDS["en"], "exact received tip")
    block_resources(monkeypatch)
    assert settings_view.session_configuration_label(row[0], lang, term=term) == row[index].format(WORDS["en"])
    assert settings_view.session_configuration_tip(row[0], lang, term=term) == (
        "exact received tip" if row[0] == KEY else ""
    )


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("change", ["absent", "language", "code", "family", "key", "empty", "word_type", "tip_type"])
def test_unreceived_or_mismatched_presenter_terms_keep_raw_key_and_empty_tooltip(language, change):
    lang = i18n.lang(language)
    term = session_configuration.TermReceipt(object(), 8, "en", lang, WORDS["en"], "old tooltip")
    changes = {
        "language": {"lang": i18n.Lang(language, None)},
        "code": {"installed_code": "unknown"},
        "family": {"family": "commodity"},
        "key": {"key": "another_item"},
        "empty": {"word": ""},
        "word_type": {"word": 12},
        "tip_type": {"tooltip": None},
    }
    term = None if change == "absent" else replace(term, **changes[change])
    assert settings_view.session_configuration_label(KEY, lang, term=term) == KEY
    assert settings_view.session_configuration_tip(KEY, lang, term=term) == ""


def test_term_receipt_is_immutable_and_does_not_join_the_snapshot_or_copy(settings):
    lang = i18n.lang("fr")
    term = session_configuration.TermReceipt(object(), 1, "en", lang, WORDS["en"], "tooltip")
    with pytest.raises(FrozenInstanceError):
        term.word = "changed"
    raw = {KEY: "Original, Names", "bubble_radius_ly": "001.250", "offline_mode": "False", "custom": ""}
    snapshot = session_configuration.receive(settings, raw)
    before = session_configuration.to_text(snapshot, title="Title", notice="Notice")
    settings_view.session_configuration_label(KEY, lang, term=term)
    assert snapshot.rows == tuple(raw.items())
    assert (
        session_configuration.to_text(snapshot, title="Title", notice="Notice")
        == before
        == (
            "Title\nNotice\n\nstronghold_carrier_names = Original, Names\nbubble_radius_ly = 001.250\n"
            "offline_mode = False\ncustom = \n"
        )
    )


@pytest.fixture
def engines(settings, conn, monkeypatch):
    from emerit.app.engine import AppEngine

    created = []
    acquisitions = []
    entry = terms.Entry("item", "stronghold_carrier", WORDS, {"fr": "client", "en": "client"})

    def acquire(family, key):
        acquisitions.append(("entry", family, key))
        return entry

    def tip(family, key, code, *, translate):
        acquisitions.append(("tip", family, key, code, translate.__self__))
        return f"tip:{translate.__self__.code}:{code}"

    monkeypatch.setattr(terms, "entry", acquire)
    monkeypatch.setattr(terms, "tip", tip)

    def make(language="fr"):
        i18n.install(language)
        app = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        ranks = []
        monkeypatch.setattr(app, "_rank_in_terms", lambda code: ranks.append(code))
        created.append(app)
        return SimpleNamespace(app=app, language=i18n.interface(), ranks=ranks)

    yield SimpleNamespace(make=make, entry=entry, acquisitions=acquisitions)
    for app in created:
        app.stop_event.set()
        app._writes.stop(5)
    i18n.install("fr")


@pytest.mark.parametrize("boundary", ["apply", "set"])
@pytest.mark.parametrize("language,code", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_real_engine_boundaries_receive_explicit_terms_before_notification_and_keep_payload(
    engines, monkeypatch, boundary, language, code
):
    made = engines.make(language)
    app, lang = made.app, made.language
    assert app.configuration_term_context(expected_lang=lang) is None
    seen = []
    app.subscribe(
        lambda kind, payload: seen.append((kind, payload, app.configuration_term_context(expected_lang=lang)))
    )
    if boundary == "apply":
        monkeypatch.setattr(app, "game_terms", lambda: code)
        active = app.apply_game_terms()
        assert seen == []
    else:
        active = app.set_game_terms(code)
        assert app.game_terms() == code
    received = app.configuration_term_context(expected_lang=lang)
    assert active == code and type(active) is str
    assert received is not None and received.owner is app._configuration_term_owner
    assert received.generation == 1 and received.installed_code == code and received.lang is lang
    assert received.word == WORDS[code] and received.tooltip == f"tip:{language}:{code}"
    assert (received.family, received.key) == ("item", "stronghold_carrier")
    assert made.ranks == [code]
    if boundary == "set":
        assert seen == [("terms", {"choice": code, "terms": code}, received)]
    assert engines.acquisitions == [
        ("entry", "item", "stronghold_carrier"),
        ("tip", "item", "stronghold_carrier", code, lang),
    ]
    # A thread's pinned terms cannot change the owner's explicitly installed receipt.
    with terms.using("en" if code == "fr" else "fr"):
        block_engine(monkeypatch, app)
        block_resources(monkeypatch)
        monkeypatch.setattr(i18n, "interface", forbidden)
        assert app.configuration_term_context(expected_lang=lang) is received


@pytest.mark.parametrize(
    "failure",
    [
        "none",
        "missing_selected",
        "empty_selected",
        "non_string",
        "wrong_family",
        "wrong_key",
        "entry_error",
        "tip_error",
        "tip_type",
    ],
)
def test_annotation_failure_retires_old_receipt_without_borrowing_the_other_word_or_retrying_save(
    engines, monkeypatch, failure
):
    made = engines.make()
    app, lang = made.app, made.language
    app._install_configuration_terms("fr")
    old = app.configuration_term_context(expected_lang=lang)
    assert old is not None
    entry = engines.entry
    if failure == "none":
        entry = None
    elif failure == "missing_selected":
        entry = replace(entry, words={"fr": WORDS["fr"]})
    elif failure == "empty_selected":
        entry = replace(entry, words={"fr": WORDS["fr"], "en": ""})
    elif failure == "non_string":
        entry = replace(entry, words={"en": 18})
    elif failure == "wrong_family":
        entry = replace(entry, family="commodity")
    elif failure == "wrong_key":
        entry = replace(entry, key="unknown")

    def acquire(*_args):
        if failure == "entry_error":
            raise RuntimeError("synthetic annotation failure")
        return entry

    def tip(*_args, **_kwargs):
        if failure == "tip_error":
            raise RuntimeError("synthetic tooltip failure")
        return None if failure == "tip_type" else "unused"

    writes = []
    monkeypatch.setattr(terms, "entry", acquire)
    monkeypatch.setattr(terms, "tip", tip)
    monkeypatch.setattr(app, "_write", lambda label, operation: writes.append((label, operation)))
    assert app.set_game_terms("en") == "en"
    assert terms.current() == "en" and app._configuration_term_generation == 2
    assert app.configuration_term_context(expected_lang=lang) is None
    assert len(writes) == 1 and made.ranks == ["en"]


@pytest.mark.parametrize(
    "change", ["owner", "generation", "code", "language", "family", "key", "stopped", "same_code_other_lang_identity"]
)
def test_real_owner_getter_rejects_stale_receipts_using_ram_only(engines, monkeypatch, change):
    made = engines.make()
    app, lang = made.app, made.language
    app._install_configuration_terms("en")
    received = app.configuration_term_context(expected_lang=lang)
    assert received is not None
    fields = {
        "owner": {"owner": object()},
        "generation": {"generation": received.generation - 1},
        "code": {"installed_code": "fr"},
        "language": {"lang": i18n.lang("en")},
        "family": {"family": "commodity"},
        "key": {"key": "other"},
    }
    expected = lang
    if change == "stopped":
        app.stop_event.set()
    elif change == "same_code_other_lang_identity":
        expected = i18n.Lang("fr", None)
    else:
        app._configuration_term_receipt = replace(received, **fields[change])
    block_engine(monkeypatch, app)
    block_resources(monkeypatch)
    monkeypatch.setattr(i18n, "interface", forbidden)
    assert app.configuration_term_context(expected_lang=expected) is None


@pytest.mark.parametrize("change", ["owner", "generation", "code", "language", "stop"])
def test_acquisition_late_changes_cannot_publish_a_stale_annotation(engines, monkeypatch, change):
    made = engines.make()
    app, lang = made.app, made.language

    def acquire(*_args):
        if change == "owner":
            app._configuration_term_owner = object()
        elif change == "generation":
            app._configuration_term_generation += 1
        elif change == "code":
            app._configuration_terms_code = "fr"
        elif change == "language":
            monkeypatch.setattr(i18n, "interface", lambda: i18n.Lang("fr", None))
        else:
            app.stop_event.set()
        return engines.entry

    monkeypatch.setattr(terms, "entry", acquire)
    assert app._install_configuration_terms("en") == "en"
    assert app.configuration_term_context(expected_lang=lang) is None
    assert app._configuration_term_receipt is None


@pytest.mark.parametrize("outer_failure", [False, True])
def test_reentrant_new_installation_survives_an_older_acquisition_or_failure(engines, monkeypatch, outer_failure):
    made = engines.make()
    app, lang = made.app, made.language
    nested = False
    newest = []

    def acquire(*_args):
        nonlocal nested
        if not nested:
            nested = True
            assert app._install_configuration_terms("fr") == "fr"
            newest.append(app.configuration_term_context(expected_lang=lang))
            if outer_failure:
                raise RuntimeError("older acquisition failed after a newer installation")
        return engines.entry

    monkeypatch.setattr(terms, "entry", acquire)
    assert app._install_configuration_terms("en") == "en"
    received = app.configuration_term_context(expected_lang=lang)
    assert received is newest[0] and received is not None
    assert received.installed_code == "fr" and received.generation == 2 and received.word == WORDS["fr"]
    assert terms.current() == "fr"


def test_current_ram_receipt_does_not_acknowledge_a_pending_or_failed_durable_choice(engines, monkeypatch):
    made = engines.make()
    app, lang = made.app, made.language
    assert app.game_terms() is None
    pending = []
    monkeypatch.setattr(app, "_write", lambda label, operation: pending.append((label, operation)))
    assert app.set_game_terms("en") == "en"
    current = app.configuration_term_context(expected_lang=lang)
    assert current is not None and current.installed_code == "en"
    assert app.game_terms() is None and len(pending) == 1
    assert app.apply_game_terms() == "fr"
    refreshed = app.configuration_term_context(expected_lang=lang)
    assert refreshed is not None and refreshed is not current and refreshed.installed_code == "fr"
    assert app.game_terms() is None and len(pending) == 1


def test_synchronous_write_failure_happens_before_install_and_keeps_old_active_receipt(engines, monkeypatch):
    made = engines.make()
    app, lang = made.app, made.language
    app._install_configuration_terms("fr")
    current = app.configuration_term_context(expected_lang=lang)
    events = []
    app.subscribe(lambda kind, payload: events.append((kind, payload)))
    acquired = list(engines.acquisitions)

    def refuse(*_args):
        raise RuntimeError("synthetic persistence refusal before install")

    monkeypatch.setattr(app, "_write", refuse)
    with pytest.raises(RuntimeError, match="before install"):
        app.set_game_terms("en")
    assert terms.current() == "fr" and app.configuration_term_context(expected_lang=lang) is current
    assert engines.acquisitions == acquired and made.ranks == [] and events == []


@pytest.mark.parametrize("stage", ["entry", "tip"])
def test_resource_acquisition_does_not_hold_the_owner_lock_against_another_ram_reader(engines, monkeypatch, stage):
    made = engines.make()
    app, lang = made.app, made.language
    completed, values, threads = [], [], []

    def probe():
        thread = Thread(target=lambda: values.append(app.configuration_term_context(expected_lang=lang)))
        threads.append(thread)
        thread.start()
        thread.join(1)
        completed.append(not thread.is_alive())

    if stage == "entry":

        def acquire(*_args):
            probe()
            return engines.entry

        monkeypatch.setattr(terms, "entry", acquire)
    else:

        def tip(*_args, **_kwargs):
            probe()
            return "received tooltip"

        monkeypatch.setattr(terms, "tip", tip)
    assert app._install_configuration_terms("en") == "en"
    for thread in threads:
        thread.join(1)
    assert completed == [True] and values == [None]
    assert app.configuration_term_context(expected_lang=lang) is not None


@pytest.mark.parametrize("language", ["fr", "en"])
def test_follow_interface_choice_still_emits_none_and_installs_that_interface_terms(engines, language):
    made = engines.make(language)
    app, lang = made.app, made.language
    events = []
    app.subscribe(lambda kind, payload: events.append((kind, payload)))
    assert app.set_game_terms(None) == language
    receipt = app.configuration_term_context(expected_lang=lang)
    assert receipt is not None and receipt.installed_code == language
    assert receipt.word == WORDS[language] and app.game_terms() is None
    assert events == [("terms", {"choice": None, "terms": language})]


@pytest.fixture
def term_ui(engines, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget, QVBoxLayout, QWidget

    from emerit.app import session_configuration_qt as module
    from emerit.app import views
    from emerit.app.settings_qt import ConfigValue

    qapp = QApplication.instance() or QApplication([])
    hosts = []

    class Host(module.SessionConfigurationMixin, QMainWindow):
        def __init__(self, engine):
            super().__init__()
            self.engine = engine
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
            self.values = []

        def setText(self, value):  # noqa: N802 - Qt-compatible facade
            self.values.append(value)

        def text(self):
            assert self.values
            return self.values[-1]

    clipboard = Clipboard()
    monkeypatch.setattr(module, "QApplication", SimpleNamespace(clipboard=lambda: clipboard))

    def make(language="fr", code="en"):
        made = engines.make(language)
        assert made.app._install_configuration_terms(code) == code
        host = Host(made.app)
        hosts.append(host)
        host.show()
        qapp.processEvents()
        host._sync_session_configuration()
        assert host._session_config_status == "received"
        return host, made

    def prohibit(host):
        block_engine(monkeypatch, host.engine)
        block_resources(monkeypatch)
        monkeypatch.setattr(views, "settings_view", forbidden)

    yield SimpleNamespace(make=make, app=qapp, clipboard=clipboard, prohibit=prohibit, Qt=Qt, QTextCursor=QTextCursor)
    for host in hosts:
        host.hide()
        host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


@pytest.mark.parametrize("language,code", [("fr", "fr"), ("fr", "en"), ("en", "fr"), ("en", "en")])
def test_native_rows_project_current_owner_terms_and_keep_all_raw_pairs_selection_and_copy(term_ui, language, code):
    host, made = term_ui.make(language, code)
    snapshot = host._session_config_snapshot
    assert len(snapshot.rows) == 41
    labels, fields = dict(host._session_config_labels), dict(host.session_configuration_values)
    label = labels[KEY]
    title = "Noms reconnus : " if language == "fr" else "Recognised names: "
    assert label.text() == title + WORDS[code] + "\n" + KEY
    assert label.toolTip() == f"tip:{language}:{code}"
    assert label.textFormat() == term_ui.Qt.TextFormat.PlainText and label.buddy() is fields[KEY]
    selected = fields[KEY]
    cursor = selected.textCursor()
    cursor.select(term_ui.QTextCursor.SelectionType.Document)
    selected.setTextCursor(cursor)
    selection = selected.textCursor().selectedText()
    words = host._session_config_words
    expected_copy = words[0] + "\n" + words[1] + "\n\n"
    expected_copy += "".join(f"{key} = {value}\n" for key, value in snapshot.rows)
    term_ui.prohibit(host)
    host._render_session_configuration()
    host.session_configuration_copy_button.click()
    assert host._session_config_snapshot is snapshot
    assert labels == host._session_config_labels and fields == host.session_configuration_values
    assert {key: value.toPlainText() for key, value in fields.items()} == {
        **dict(snapshot.rows),
        **EXPECTED_DISPLAY_VALUES[language],
    }
    assert tuple(fields) == tuple(key for key, _value in snapshot.rows)
    assert selected.textCursor().selectedText() == selection
    assert term_ui.clipboard.values == [expected_copy]
    assert made.app.configuration_term_context(expected_lang=made.language).word == WORDS[code]


@pytest.mark.parametrize("change", ["absent", "raising", "generation", "code", "owner", "language"])
def test_render_clears_an_old_tooltip_when_current_annotation_is_unavailable(term_ui, monkeypatch, change):
    host, made = term_ui.make()
    label = host._session_config_labels[KEY]
    assert label.toolTip() == "tip:fr:en"
    snapshot = host._session_config_snapshot
    app = made.app
    if change == "absent":
        app._configuration_term_receipt = None
    elif change == "raising":
        monkeypatch.setattr(
            app,
            "configuration_term_context",
            lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("synthetic unavailable")),
        )
    elif change == "generation":
        app._configuration_term_generation += 1
    elif change == "code":
        app._configuration_terms_code = "fr"
    elif change == "owner":
        app._configuration_term_owner = object()
    else:
        monkeypatch.setattr(i18n, "interface", lambda: i18n.lang("en"))
    term_ui.prohibit(host)
    host._render_session_configuration()
    assert label.text() == KEY and label.toolTip() == ""
    assert host._session_config_snapshot is snapshot and host._session_config_content.isVisible()


@pytest.mark.parametrize("change", ["new_receipt", "missing", "language", "retired_owner"])
def test_late_render_change_never_reinstalls_an_old_word_or_tooltip(term_ui, monkeypatch, change):
    host, made = term_ui.make()
    app = made.app
    current = app.configuration_term_context(expected_lang=made.language)
    assert current is not None
    label = host._session_config_labels[KEY]
    oldtext, oldtip = label.text(), label.toolTip()
    getter = app.configuration_term_context
    calls = []

    def late(*, expected_lang):
        calls.append(expected_lang)
        if len(calls) == 2:
            if change == "new_receipt":
                app._configuration_term_generation += 1
                app._configuration_term_receipt = replace(
                    current, generation=app._configuration_term_generation, word="new word", tooltip="new tip"
                )
            elif change == "missing":
                app._configuration_term_receipt = None
            elif change == "language":
                monkeypatch.setattr(i18n, "interface", lambda: i18n.lang("en"))
            else:
                host._session_config_generation += 1
        return getter(expected_lang=expected_lang)

    monkeypatch.setattr(app, "configuration_term_context", late)
    term_ui.prohibit(host)
    host._render_session_configuration()
    assert len(calls) == 2
    if change == "retired_owner":
        assert (label.text(), label.toolTip()) == (oldtext, oldtip)
    else:
        assert label.text() == KEY and label.toolTip() == ""


def test_same_raw_keys_relabel_for_a_new_received_term_and_preserve_the_previous_snapshot(term_ui, monkeypatch):
    host, made = term_ui.make()
    snapshot = host._session_config_snapshot
    labels, fields = dict(host._session_config_labels), dict(host.session_configuration_values)
    host.engine.settings = replace(host.engine.settings, required_pad="L")

    def refuse(**_kwargs):
        raise RuntimeError("synthetic failed settings acquisition")

    monkeypatch.setattr(host.engine, "settings_view", refuse)
    host._sync_session_configuration()
    assert host._session_config_status == "previous"
    assert host.engine._install_configuration_terms("fr") == "fr"
    term_ui.prohibit(host)
    host._render_session_configuration()
    assert host._session_config_labels[KEY].text() == "Noms reconnus : " + WORDS["fr"] + "\n" + KEY
    assert host._session_config_labels[KEY].toolTip() == "tip:fr:fr"
    assert host._session_config_snapshot is snapshot and labels == host._session_config_labels
    assert fields == host.session_configuration_values
    assert {key: value.toPlainText() for key, value in fields.items()} == {
        **dict(snapshot.rows),
        **EXPECTED_DISPLAY_VALUES["fr"],
    }
