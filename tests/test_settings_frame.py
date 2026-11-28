# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Settings navigation remembers its destination without touching effective settings or shares."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import i18n
from emerit.app import present, settings_view
from emerit.config import Settings

EXPECTED_BOOLEAN_VALUES = {
    "fr": {
        "offline_mode": "non",
        "eddn_enabled": "non",
        "keep_carrier_markets": "non",
        "journal_backfill": "oui",
        "update_check": "oui",
        "jobs_enabled": "oui",
    },
    "en": {
        "offline_mode": "no",
        "eddn_enabled": "no",
        "keep_carrier_markets": "no",
        "journal_backfill": "yes",
        "update_check": "yes",
        "jobs_enabled": "yes",
    },
}


@pytest.mark.parametrize("language", ["fr", "en"])
def test_settings_paths_follow_both_registries(language: str) -> None:
    i18n.install(language)
    try:
        titles = (
            ("Profil de jeu", "Escadron", "Discord", "Données", "Application", "Avancé")
            if language == "fr"
            else ("Game profile", "Squadron", "Discord", "Data", "Application", "Advanced")
        )
        for (key, _title), title in zip(settings_view.SECTIONS, titles, strict=True):
            assert present.settings_path(key) == f"{present.screen('settings')[0]} › {title}"
        assert settings_view.section_key(None) == "profile"
        assert settings_view.section_key("old-page") == "profile"
        with pytest.raises(KeyError):
            present.settings_path("old-page")
    finally:
        i18n.install("fr")


def test_window_code_has_no_handwritten_settings_path() -> None:
    app = Path(present.__file__).parent
    for path in app.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and ast.get_docstring(node)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                assert not re.search(r"(?:Réglages|Settings)\s*›", node.value), (path.name, node.lineno)


@pytest.fixture
def window(
    settings: Settings, conn: Any, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[Any]:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    app = QApplication.instance() or QApplication([])
    app.setFont(QFont("Segoe UI", 9))
    engine = AppEngine(
        settings, enable_journal=False, enable_eddn=False, clock=lambda: datetime(2026, 10, 7, 12, tzinfo=UTC)
    )
    initial_section = getattr(request, "param", "discord")
    engine.set_ui_state(settings_view.SECTION_KEY, initial_section)
    startup_projections = []
    if initial_section == "advanced":
        engine._apply_pad("L")
        getter = engine.settings_view

        def capture_startup(*, expected_settings: Settings | None = None) -> dict[str, str]:
            startup_projections.append(expected_settings)
            return getter(expected_settings=expected_settings)

        monkeypatch.setattr(engine, "settings_view", capture_startup)
    writes: list[tuple[str, str]] = []
    persist = engine.set_ui_state

    def save(key: str, value: str) -> None:
        writes.append((key, value))
        persist(key, value)

    monkeypatch.setattr(engine, "set_ui_state", save)
    shown = None
    try:
        shown = MainWindow(engine, settings)
        shown.timer.stop()
        shown.resize(944, 800)
        if initial_section == "advanced":
            shown.tabs.setCurrentWidget(shown.settings_page)
            assert startup_projections == []
        shown.show()
        app.processEvents()
        shown.settings_writes = writes
        shown.configuration_startup_projections = startup_projections
        yield shown
    finally:
        if shown is not None:
            shown.close()
            shown.stop_views()
            shown.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
        engine.stop()


def test_restore_and_link_focus_do_not_modify_settings(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app import frame_view

    app = QApplication.instance()
    assert window.settings_page.section == "discord"
    assert (settings_view.SECTION_KEY, "discord") not in window.settings_writes
    before = window.engine.settings_view()

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Navigation attempted to change a setting or send a message")

    for name in ("set_auto_share", "set_game_terms", "set_webhook", "clear_webhook", "test_webhook"):
        if hasattr(window.engine, name):
            monkeypatch.setattr(window.engine, name, unexpected)
    for open_link, section, control in (
        (window.show_data_settings, "data", window.data_folder_button),
        (window.show_squadron_settings, "squadron", window.squadron_name),
        (window.show_journal_setting, "data", window.journal_button),
    ):
        open_link()
        app.processEvents()
        assert window.tabs.currentWidget() is window.settings_page
        assert window.settings_page.section == section
        assert control.hasFocus()
        assert control.isVisible()
    window.on_banner_action(frame_view.ACTION_UPDATE)
    app.processEvents()
    assert window.settings_page.section == "application"
    assert window.update_label.isVisible()
    assert not window.update_button.isVisible() and not window.update_button.isEnabled()
    assert window.settings_page.navigation.hasFocus()
    assert window.engine.settings_view() == before
    assert window.settings_writes[-1] == (settings_view.SECTION_KEY, "application")


def test_data_health_waits_for_exposure_and_uses_latest_language(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app import frame_view

    app = QApplication.instance()
    calls = []
    original = frame_view.journal_details_view
    original_starter = frame_view.starter_data_view

    def counted(value: Any) -> Any:
        calls.append(1)
        return original(value)

    def counted_starter(value: Any) -> Any:
        calls.append(1)
        return original_starter(value)

    monkeypatch.setattr(frame_view, "journal_details_view", counted)
    monkeypatch.setattr(frame_view, "starter_data_view", counted_starter)
    context = window._data_locations_current_context()
    health = {"journal": {"path": str(window.engine.settings.journal_dir), "reading": False, "why": "off"}}
    try:
        window._receive_data_locations_health(health, owner=window.engine, context=context)
        assert not calls
        window.show_settings("data")
        app.processEvents()
        assert window.journal_status_text.text() == i18n.tr("Lecture désactivée pour cette session")

        window.settings_page.select_section("profile")
        before = len(calls)
        health["journal"].update(reading=True, why=None)
        window._receive_data_locations_health(health, owner=window.engine, context=context)
        assert len(calls) == before
        window.settings_page.select_section("data")
        app.processEvents()
        assert window.journal_status_text.text() == i18n.tr("Lecture activée pour cette session")

        window.hide()
        health["journal"].update(reading=False, why="off")
        before = len(calls)
        window._receive_data_locations_health(health, owner=window.engine, context=context)
        assert len(calls) == before
        i18n.install("en")
        window.show()
        app.processEvents()
        assert window.journal_status_text.text() == "Journal reading disabled for this session"
    finally:
        i18n.install("fr")


def test_hidden_data_health_discards_a_previous_location(window: Any, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    previous_settings = window.settings
    old_context = window._data_locations_current_context()
    old_path = str(window.engine.settings.journal_dir)
    health = {"journal": {"path": old_path, "reading": True, "why": None}}
    window._receive_data_locations_health(health, owner=window.engine, context=old_context)
    try:
        window.settings = replace(previous_settings, data_dir=tmp_path / "other-data")
        window._receive_data_locations_health(health, owner=window.engine, context=old_context)
        assert window._data_locations_health is None
        window.show_settings("data")
        QApplication.instance().processEvents()
        assert old_path not in window.journal_label.text()
    finally:
        window.settings = previous_settings


def test_keyboard_selection_and_each_discord_channel_remain_reachable(window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    page = window.settings_page
    window.show_settings("profile")
    page.navigation.setFocus()
    QTest.keyClick(page.navigation, Qt.Key.Key_Down)
    app.processEvents()
    assert page.section == "squadron"
    assert window.engine.ui_state(settings_view.SECTION_KEY) == "squadron"
    window.show_settings("discord")
    for kind, edit in window.webhook_edits.items():
        page.ensureWidgetVisible(edit)
        edit.setFocus()
        app.processEvents()
        assert edit.isVisible() and edit.hasFocus(), kind
        assert page.scrolls["discord"].horizontalScrollBar().maximum() == 0


def test_each_section_fits_without_horizontal_scrolling_at_944(window: Any) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    for key, _title in settings_view.SECTIONS:
        window.show_settings(key)
        app.processEvents()
        assert window.width() == 944
        assert window.settings_page.scrolls[key].horizontalScrollBar().maximum() == 0, key
        assert window.settings_page.contents[key].width() <= 760


def test_long_configuration_paths_wrap_and_copy_without_added_characters(window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    path = "D:\\Synthetic\\" + "LongDirectoryName" * 11 + "\\Emerit\\emerit.sqlite3"
    window.engine.settings = replace(window.engine.settings, journal_dir=Path(path))
    window.show_settings("advanced")
    window._session_config_group_buttons["files"].click()
    value = window.session_configuration_values["journal_dir"]
    window.settings_page.ensureWidgetVisible(value)
    app.processEvents()
    assert window.settings_page.scrolls["advanced"].horizontalScrollBar().maximum() == 0
    assert value.horizontalScrollBar().maximum() == 0
    assert value.verticalScrollBar().maximum() == 0
    assert value.document().size().height() <= value.viewport().height()
    value.setFocus()
    QTest.keyClick(value, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(value, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert app.clipboard().text() == path


@pytest.mark.parametrize("window", ["advanced"], indirect=True)
def test_restored_advanced_first_exposure_uses_current_engine_settings_with_one_projection(window: Any) -> None:
    from emerit.app import views

    assert window.settings_page.section == "advanced"
    assert window.settings is not window.engine.settings
    assert window.configuration_startup_projections == [window.engine.settings]
    assert window._session_config_status == "received"
    canonical = views.settings_view(window.engine.settings)
    assert window._session_config_snapshot.rows == tuple(canonical.items())
    assert {key: field.toPlainText() for key, field in window.session_configuration_values.items()} == {
        **canonical,
        **EXPECTED_BOOLEAN_VALUES[i18n.interface().code],
    }


@pytest.mark.parametrize("route", ["section", "tab", "direct", "window"])
def test_advanced_exposure_routes_receive_current_engine_settings_without_rewriting_other_preferences(
    window: Any, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app import views

    app = QApplication.instance()
    getter = window.engine.settings_view
    calls = []

    def capture(*, expected_settings: Settings | None = None) -> dict[str, str]:
        assert expected_settings is window.engine.settings
        calls.append(expected_settings)
        return getter(expected_settings=expected_settings)

    monkeypatch.setattr(window.engine, "settings_view", capture)
    startup = window.settings
    window.show_settings("advanced")
    app.processEvents()
    assert len(calls) == 1
    window.engine._apply_pad("L")
    current = window.engine.settings
    assert current is not startup and window.settings is startup
    if route == "section":
        window.show_settings("profile")
        window.settings_page.navigation.setCurrentRow(window.settings_page.keys.index("advanced"))
    elif route == "tab":
        window.tabs.setCurrentWidget(window.here)
        window.tabs.setCurrentWidget(window.settings_page)
    elif route == "direct":
        window.show_settings("advanced")
    else:
        window.hide()
        window.show()
    app.processEvents()
    assert len(calls) == 2 and calls[-1] is current
    assert window._session_config_status == "received"
    canonical = views.settings_view(current)
    assert window._session_config_snapshot.rows == tuple(canonical.items())
    assert {key: field.toPlainText() for key, field in window.session_configuration_values.items()} == {
        **canonical,
        **EXPECTED_BOOLEAN_VALUES[i18n.interface().code],
    }
    window._sync_session_configuration()
    assert len(calls) == 2
    assert all(key == settings_view.SECTION_KEY for key, _value in window.settings_writes)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (
            "fr",
            "La configuration avancée par variables EMERIT_* ou fichier .env est facultative (voir .env.example). "
            "La fenêtre propose aussi des réglages de profil et des préférences. Redémarre Emerit après une "
            "modification manuelle de cette configuration ou d’un fichier TOML de règles personnalisé.",
        ),
        (
            "en",
            "Advanced configuration through EMERIT_* variables or a .env file is optional (see .env.example). "
            "The window also offers profile settings and preferences. Restart Emerit after manually changing "
            "this configuration or a custom TOML rules file.",
        ),
    ],
)
def test_optional_configuration_help_is_general_and_outside_the_observation(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, language: str, expected: str
) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel

    from emerit.app import session_configuration

    original = i18n.capture_interface()
    i18n.install(language)
    try:
        shown = request.getfixturevalue("window")
        shown.show_settings("advanced")
        note = shown.advanced_configuration_note
        box = shown.session_configuration_box
        content = shown.settings_page.contents["advanced"]
        assert note.text() == expected and note.wordWrap()
        assert note.textFormat() == Qt.TextFormat.PlainText
        assert note.focusPolicy() == Qt.FocusPolicy.NoFocus and not note.openExternalLinks()
        assert content.layout().indexOf(note) > content.layout().indexOf(box) >= 0
        assert not box.isAncestorOf(note)
        assert [label for label in content.findChildren(QLabel) if label.text() == expected] == [note]
        snapshot = shown._session_config_snapshot
        assert snapshot is not None and len(snapshot.rows) == 40
        source_help = shown.session_configuration_source_help.text()
        assert source_help and source_help != expected
        assert box.isAncestorOf(shown.session_configuration_source_help)
        title, notice = shown._session_config_words
        copied = session_configuration.to_text(snapshot, title=title, notice=notice)
        assert expected not in copied and all(expected not in value for _, value in snapshot.rows)

        def unexpected(**kwargs: Any) -> None:
            pytest.fail("Reading general help or rendering unavailable values acquired configuration")

        monkeypatch.setattr(shown.engine, "settings_view", unexpected)
        monkeypatch.setattr(shown.engine, "configuration_sources", unexpected)
        assert note.text() == expected and note.isVisible()
        shown._session_config_snapshot = None
        shown._session_config_status = "unavailable"
        shown._render_session_configuration()
        assert note.text() == expected and note.isVisible()
        assert shown.session_configuration_source_help.text() == source_help
        assert not shown.session_configuration_source_help.isVisible()
        assert not shown.session_configuration_copy_button.isEnabled()
    finally:
        i18n.restore_interface(original)
