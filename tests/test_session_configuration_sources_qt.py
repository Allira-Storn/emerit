# SPDX-License-Identifier: GPL-3.0-or-later
"""Source annotations belong to their accepted snapshot, with no render-time read."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from emerit import i18n
from emerit.app import session_configuration as model
from tests import test_session_configuration_qt as ui_cases

ui = ui_cases.ui

BASE_LABELS = {
    "fr": {
        "power": "Puissance configurée\npower",
        "required_pad": "Taille de pad requise\nrequired_pad",
        "journal_dir": "Dossier des journaux du jeu\njournal_dir",
    },
    "en": {
        "power": "Configured power\npower",
        "required_pad": "Required landing pad size\nrequired_pad",
        "journal_dir": "Game journals folder\njournal_dir",
    },
}
BADGE = {"fr": "Choisi dans la fenêtre", "en": "Chosen in the window"}
ALL = frozenset({"power", "required_pad", "journal_dir"})


def attach(host, keys=ALL, *, action=None, result=None):
    source = model.SourceReceipt(host.engine, host.engine.settings, 4, keys)
    calls = []

    def getter(*, expected_settings):
        assert expected_settings is host.engine.settings
        calls.append(expected_settings)
        if action is not None:
            action()
        return source if result is None else result(source)

    host.engine.configuration_sources = getter
    return source, calls


def assert_labels(host, code, keys):
    for key, base in BASE_LABELS[code].items():
        expected = base + ("\n" + BADGE[code] if key in keys else "")
        assert host._session_config_labels[key].text() == expected


@pytest.mark.parametrize("code", ["fr", "en"])
@pytest.mark.parametrize(
    "keys", [frozenset(), frozenset({"power"}), frozenset({"required_pad"}), frozenset({"journal_dir"}), ALL]
)
def test_current_projection_captures_one_source_receipt_and_preserves_all_pairs_and_widgets(ui, code, keys):
    host = ui.make()
    i18n.install(code)
    source, calls = attach(host, keys)
    ui.open(host)
    snapshot = host._session_config_snapshot
    assert snapshot.sources is source and len(calls) == len(host.engine.calls) == 1
    assert snapshot.rows == tuple(ui.views.settings_view(host.engine.settings).items())
    assert len(snapshot.rows) == len(host.session_configuration_values) == 40
    assert host.session_configuration_form.rowCount() == 46
    assert tuple(host._session_config_labels) == tuple(host.session_configuration_values) == tuple(dict(snapshot.rows))
    assert_labels(host, code, keys)
    for key, label in host._session_config_labels.items():
        assert label.buddy() is host.session_configuration_values[key]
        assert label.textFormat() == ui.Qt.TextFormat.PlainText
    assert host.session_configuration_source_help.isVisibleTo(host)


@pytest.mark.parametrize(
    "invalid", ["exception", "none", "foreign-owner", "foreign-settings", "malformed", "generation", "unknown-key"]
)
def test_optional_source_failure_cannot_make_the_valid_configuration_unavailable(ui, invalid):
    host = ui.make()

    def result(source):
        if invalid == "exception":
            raise RuntimeError("SYNTHETIC optional receipt failed")
        return {
            "none": None,
            "foreign-owner": replace(source, owner=object()),
            "foreign-settings": replace(source, settings=replace(source.settings)),
            "malformed": SimpleNamespace(settings=source.settings, chosen_keys=ALL),
            "generation": replace(source, generation=True),
            "unknown-key": replace(source, chosen_keys=frozenset({"data_dir"})),
        }[invalid]

    _source, calls = attach(host, result=result)
    ui.open(host)
    assert host._session_config_status == "received" and len(calls) == 1
    assert host._session_config_snapshot.sources is None
    assert host._session_config_snapshot.rows == tuple(ui.views.settings_view(host.engine.settings).items())
    assert_labels(host, "fr", frozenset())


def test_old_engine_without_source_capability_still_receives_all_forty_values(ui):
    host = ui.make()
    assert not hasattr(host.engine, "configuration_sources")
    ui.open(host)
    assert host._session_config_status == "received" and len(host.engine.calls) == 1
    assert host._session_config_snapshot.sources is None
    assert len(host._session_config_snapshot.rows) == 40
    assert_labels(host, "fr", frozenset())


def test_previous_content_keeps_its_own_sources_when_the_new_mapping_is_unavailable(ui):
    host = ui.make()
    source, calls = attach(host, frozenset({"power"}))
    ui.open(host)
    previous = host._session_config_snapshot
    host.engine.settings = replace(host.engine.settings, required_pad="L")
    host.engine.failure = RuntimeError("SYNTHETIC current mapping refused")

    def forbidden(**_kwargs):
        pytest.fail("Previous sources must not be replaced by a current getter")

    host.engine.configuration_sources = forbidden
    host.show_settings("profile")
    ui.open(host)
    assert host._session_config_status == "previous"
    assert host._session_config_snapshot is previous and previous.sources is source
    assert len(calls) == 1
    assert_labels(host, "fr", frozenset({"power"}))
    assert host.session_configuration_source_help.isVisibleTo(host)


@pytest.mark.parametrize("change", ["settings", "engine", "stop", "base"])
def test_source_return_cannot_cross_the_canonical_late_owner_guard(ui, change):
    host = ui.make()

    def changed():
        if change == "settings":
            host.engine.settings = replace(host.engine.settings, power="Aisling Duval")
        elif change == "engine":
            host.engine = SimpleNamespace(settings=host.engine.settings)
        elif change == "stop":
            host.engine.stop_event.set()
        else:
            host.engine.settings = replace(host.engine.settings, data_dir=host.engine.settings.data_dir / "other")

    _source, calls = attach(host, action=changed)
    ui.open(host)
    if change == "settings":
        assert calls and len(calls) == len(host.engine.calls)
        assert all(source is mapping for source, mapping in zip(calls, host.engine.calls, strict=True))
        assert len({id(settings) for settings in calls}) == len(calls)
        assert all(settings is not host.engine.settings for settings in calls)
    else:
        assert len(calls) == 1
    assert host._session_config_snapshot is None
    assert host._session_config_status == "unavailable"
    assert not host.session_configuration_source_help.isVisibleTo(host)


def test_reentrant_optional_acquisition_does_not_acquire_a_second_configuration(ui):
    host = ui.make()
    source, calls = attach(host, action=host._sync_session_configuration)
    ui.open(host)
    assert len(calls) == len(host.engine.calls) == 1
    assert host._session_config_snapshot.sources is source


def test_language_render_group_click_selection_and_global_copy_never_reacquire_sources(ui, monkeypatch):
    from emerit.app import session_configuration_qt as module

    host = ui.make()
    source, calls = attach(host)
    ui.open(host)
    snapshot = host._session_config_snapshot
    fields = dict(host.session_configuration_values)
    epoch = host._session_config_epoch
    field = fields["journal_dir"]
    cursor = field.textCursor()
    cursor.select(ui.QTextCursor.SelectionType.Document)
    field.setTextCursor(cursor)
    selected = field.textCursor().selectedText()

    def forbidden(*_a, **_k):
        pytest.fail("A render, gesture or copy tried an acquisition")

    host.engine.configuration_sources = forbidden
    host.engine.settings_view = forbidden
    clipboard = SimpleNamespace(values=[])
    clipboard.setText = lambda value: clipboard.values.append(value)
    clipboard.text = lambda: clipboard.values[-1]
    actual_application = module.QApplication
    monkeypatch.setattr(
        module, "QApplication", SimpleNamespace(clipboard=lambda: clipboard, focusWidget=actual_application.focusWidget)
    )
    i18n.install("en")
    host._render_session_configuration()
    setters = []
    for key, value in fields.items():
        actual = value.setPlainText

        def observed(text, *, key=key, actual=actual):
            setters.append((key, text))
            actual(text)

        monkeypatch.setattr(value, "setPlainText", observed)
    button = host._session_config_group_buttons["files"]
    ui.QTest.mouseClick(button, ui.Qt.MouseButton.LeftButton)
    ui.QTest.keyClick(button, ui.Qt.Key.Key_Space)
    host._copy_session_configuration()
    assert len(calls) == 1 and host._session_config_snapshot is snapshot and snapshot.sources is source
    assert host._session_config_epoch == epoch and host.session_configuration_values == fields
    assert field.textCursor().selectedText() == selected and setters == []
    assert_labels(host, "en", ALL)
    title, notice = host._session_config_words
    expected = "\n".join((title, notice, "", *(f"{key} = {value}" for key, value in snapshot.rows))) + "\n"
    assert clipboard.values == [expected] and "Chosen in the window" not in expected
    assert dict(snapshot.rows)["journal_backfill"] == "True"


@pytest.mark.parametrize("state", ["received", "previous", "unavailable", "foreign", "hidden"])
def test_one_source_scope_note_follows_only_compatible_exposed_content(ui, state):
    host = ui.make()
    attach(host)
    ui.open(host)
    if state in {"received", "previous", "unavailable"}:
        host._session_config_status = state
        if state == "unavailable":
            host._session_config_snapshot = None
    elif state == "foreign":
        host.engine = SimpleNamespace(settings=host.engine.settings)
    else:
        host.show_settings("profile")
    host._render_session_configuration()
    assert host.session_configuration_source_help.isVisibleTo(host) is (state in {"received", "previous"})
    if state in {"received", "previous"}:
        assert host.session_configuration_source_help.text() == (
            "La mention “Choisi dans la fenêtre” indique un choix appliqué depuis tes réglages mémorisés. "
            "Les autres sources ne sont pas déterminées."
        )


@pytest.mark.parametrize("replacement", ["snapshot", "language"])
def test_reentrant_new_projection_cannot_receive_the_old_source_labels(ui, monkeypatch, replacement):
    host = ui.make()
    ui.open(host)
    current = host._session_config_snapshot
    positive = model.receive(
        current.settings, dict(current.rows), sources=model.SourceReceipt(host.engine, current.settings, 9, ALL)
    )
    newer = model.receive(current.settings, dict(current.rows))
    label = host._session_config_labels["power"]
    actual = label.setText
    entered = []

    def reentrant(text):
        actual(text)
        if text.endswith(BADGE["fr"]) and not entered:
            entered.append(text)
            if replacement == "snapshot":
                host._apply_session_configuration(newer)
            else:
                i18n.install("en")
                host._render_session_configuration()

    monkeypatch.setattr(label, "setText", reentrant)
    host._apply_session_configuration(positive)
    assert len(entered) == 1
    if replacement == "snapshot":
        assert host._session_config_snapshot is newer
        assert_labels(host, "fr", frozenset())
    else:
        assert host._session_config_snapshot is positive
        assert_labels(host, "en", ALL)
