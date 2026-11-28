# SPDX-License-Identifier: GPL-3.0-or-later
"""Activity choices are drafts until explicit confirmation and the final atomic save."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy

from emerit import candidates, i18n, seed
from emerit.app import activity_choices_qt, destinations_qt, first_launch, present, welcome_qt
from emerit.rules import METHODS, MINING_ACTIVITY, load_rules
from emerit.storage import db, repo
from tests.test_first_launch_flow_qt import NOW, drain, finish_ready_here
from tests.test_first_launch_flow_qt import app as app


@pytest.fixture(autouse=True)
def interface_language():
    before = i18n.capture_interface()
    i18n.install("fr")
    yield
    i18n.restore_interface(before)


@pytest.fixture
def make_dialog(settings, app):
    owned = []

    def make(activities=candidates.DEFAULT_ACTIVITIES, methods=frozenset({"laser"})):
        selected = replace(settings, seed_url="", offline_mode=True)
        fields = tuple(first_launch.MetaField(key, False, None, None) for key in first_launch.CHOICE_KEYS)
        facts = SimpleNamespace(
            power_candidate="Aisling Duval",
            snapshot=SimpleNamespace(state="database_absent", fields=fields),
            activity_choices=first_launch.StartupActivityFacts(activities, methods),
        )
        session = welcome_qt.FirstLaunchSession(selected)
        dialog = welcome_qt.FirstLaunchDialog(session, facts, clock=lambda: NOW)
        owned.append((session, dialog))
        for index in (dialog.GAME, dialog.CHOICES, dialog.ACTIVITIES):
            dialog._next()
            assert dialog.stack.currentIndex() == index
        return session, dialog

    yield make
    for session, dialog in reversed(owned):
        drain(app, dialog)
        session.close()
        dialog.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("context", ["welcome", "profile"])
@pytest.mark.parametrize("language", ["fr", "en"])
def test_shared_choices_keep_order_and_selections_when_relabelled(app, context, language):
    rules = load_rules()
    form = activity_choices_qt.ActivityChoices(rules, context=context)
    try:
        changes = QSignalSpy(form.changed)
        form.load(candidates.SCOREABLE_ACTIVITIES, METHODS)
        assert changes.count() == 0
        assert tuple(form.activity_boxes) == candidates.SCOREABLE_ACTIVITIES
        assert tuple(form.method_boxes) == tuple(METHODS)
        expected = {"activities": frozenset(candidates.SCOREABLE_ACTIVITIES), "methods": frozenset(METHODS)}
        assert form.values() == expected and not form.problem()
        i18n.install(language)
        form.relabel(rules)
        assert changes.count() == 0 and form.values() == expected
        assert all(box.toolTip() for box in (*form.activity_boxes.values(), *form.method_boxes.values()))
    finally:
        form.deleteLater()


def test_shared_form_retains_inactive_methods_but_rejects_invalid_active_choices(app):
    form = activity_choices_qt.ActivityChoices(load_rules(), context="welcome")
    try:
        form.load({MINING_ACTIVITY}, {"laser", "core"})
        form.activity_boxes[MINING_ACTIVITY].setChecked(False)
        assert form.problem() == "garde au moins une activité"
        form.activity_boxes["bounty_hunting"].setChecked(True)
        assert not form.problem()
        assert all(not box.isEnabled() for box in form.method_boxes.values())
        assert form.values()["methods"] == frozenset({"laser", "core"})
        assert "soute" not in form.method_boxes["laser"].toolTip()
        form.activity_boxes[MINING_ACTIVITY].setChecked(True)
        for box in form.method_boxes.values():
            box.setChecked(False)
        assert form.problem() == "garde au moins une méthode de minage"
    finally:
        form.deleteLater()


def test_welcome_help_changes_only_the_commitment_and_preserves_profile_default(app):
    rules = load_rules()
    for key in candidates.SCOREABLE_ACTIVITIES:
        profile = present.activity_box_help(key, rules)
        assert profile == present.activity_box_help(key, rules, context="profile")
        welcome = present.activity_box_help(key, rules, context="welcome")
        assert "Tes choix seront enregistrés à la fin de cet accueil" in welcome
        assert "La case s'enregistre" not in welcome
        assert profile.split("Tes choix")[0].split("Le score")[0] == welcome.split("Le score")[0]


@pytest.mark.parametrize(
    "activities,methods", [(None, None), (frozenset(), frozenset({"laser"})), (frozenset({MINING_ACTIVITY}), None)]
)
def test_unknown_or_empty_facts_never_silently_adopt_defaults(make_dialog, activities, methods):
    session, dialog = make_dialog(activities, methods)
    assert dialog._activity_intent is None and not dialog._seed_checked
    assert not session.settings.db_path.exists()
    assert not dialog.next_button.isEnabled()
    dialog._next()
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES
    assert dialog.activity_choices.values()["activities"] == (activities or frozenset())
    assert dialog.activity_choices.values()["methods"] == (methods or frozenset())
    assert dialog.activities_unknown.isHidden() == (activities is not None)


def test_visible_defaults_are_confirmed_before_seed_without_writing(make_dialog, app, monkeypatch):
    session, dialog = make_dialog()
    calls = []
    monkeypatch.setattr(seed, "offer_wanted", lambda path: calls.append(path) or False)
    assert dialog._activity_intent is None and not dialog._seed_checked
    assert dialog.next_button.isEnabled()
    dialog._next()
    drain(app, dialog)
    assert dialog.stack.currentIndex() == dialog.SEED and dialog._seed_ready
    assert dialog._activity_intent == (candidates.DEFAULT_ACTIVITIES, frozenset({"laser"}))
    assert not calls and not session.settings.db_path.exists()
    assert dialog.start_button.isEnabled()


def test_return_language_and_later_preserve_draft_without_any_save(make_dialog, app):
    session, dialog = make_dialog()
    page = dialog.seed_page
    form = dialog.activity_choices
    form.activity_boxes["power_kills"].setChecked(True)
    form.method_boxes["core"].setChecked(True)
    expected = form.values()
    dialog._next()
    drain(app, dialog)
    dialog._back()
    assert dialog.stack.currentIndex() == dialog.ACTIVITIES
    dialog.language_box.setCurrentIndex(dialog.language_box.findData("en"))
    dialog.language_box.activated.emit(dialog.language_box.currentIndex())
    assert i18n.current() == "en"
    dialog._back()
    dialog._next()
    assert dialog.activity_choices is form and dialog.seed_page is page
    assert form.values() == expected and dialog._activity_intent is not None
    form.activity_boxes["power_kills"].setChecked(False)
    assert dialog._activity_intent is None
    dialog.reject()
    assert session.outcome.kind == "later" and not session.settings.db_path.exists()


def test_non_mining_confirmation_preserves_the_methods_owner(make_dialog, app):
    session, dialog = make_dialog(frozenset({"bounty_hunting"}), frozenset({"core"}))
    assert not dialog.activity_choices.method_boxes["core"].isEnabled()
    dialog._next()
    drain(app, dialog)
    assert dialog._activity_intent == (frozenset({"bounty_hunting"}), None)
    dialog._save()
    drain(app, dialog)
    finish_ready_here(dialog, session)
    assert session.outcome.kind == "saved"
    conn = db.connect_readonly(session.settings.db_path)
    try:
        assert repo.get_meta(conn, repo.ACTIVITIES_META_KEY) == "bounty_hunting"
        assert repo.get_meta(conn, repo.MINING_METHODS_META_KEY) is None
    finally:
        conn.close()


def test_atomic_final_save_persists_the_confirmed_activity_and_method_sets(make_dialog, app):
    session, dialog = make_dialog(frozenset({MINING_ACTIVITY, "scan_ships_wakes"}), frozenset({"core", "laser"}))
    dialog._next()
    drain(app, dialog)
    dialog._save()
    drain(app, dialog)
    finish_ready_here(dialog, session)
    assert session.outcome.kind == "saved"
    assert dialog._save_choices.activities == frozenset({MINING_ACTIVITY, "scan_ships_wakes"})
    assert dialog._save_choices.methods == frozenset({"core", "laser"})
    conn = db.connect_readonly(session.settings.db_path)
    try:
        assert repo.chosen_activities(conn, candidates.DEFAULT_ACTIVITIES) == frozenset(
            {MINING_ACTIVITY, "scan_ships_wakes"}
        )
        assert repo.get_meta(conn, repo.MINING_METHODS_META_KEY) == "laser,core"
    finally:
        conn.close()


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    "activity_raw,method_raw",
    [(None, None), ("", ""), ("bounty_hunting", "core"), ("<opaque-activity>", "<opaque-method>")],
)
def test_reconfirmation_shows_human_states_without_exposing_raw_preferences(
    make_dialog, language, activity_raw, method_raw
):
    _, dialog = make_dialog()
    i18n.install(language)
    dialog._retranslate()
    values = {repo.ACTIVITIES_META_KEY: activity_raw, repo.MINING_METHODS_META_KEY: method_raw}
    dialog._baseline = tuple(
        first_launch.MetaField(
            key, values.get(key) is not None, "text" if values.get(key) is not None else None, values.get(key)
        )
        for key in first_launch.CHOICE_KEYS
    )
    before = dialog._baseline
    draft = dialog.activity_choices.values()
    dialog._changed_visible = True
    dialog._render_changed_facts()
    assert len(dialog._baseline) == len(first_launch.CHOICE_KEYS) and dialog._baseline == before
    assert dialog.activity_choices.values() == draft and dialog._activity_intent is None
    for label in (dialog.activities_preference, dialog.methods_preference):
        assert not label.isHidden() and label.textFormat() == Qt.TextFormat.PlainText
        assert label.text() and "<opaque-" not in label.text()
        assert "ui:activities" not in label.text() and "ui:mining_methods" not in label.text()
    if activity_raw == "bounty_hunting":
        assert present.activity_box_label("bounty_hunting") in dialog.activities_preference.text()
        assert present.method_name("core") in dialog.methods_preference.text()


def test_profile_editor_still_returns_inactive_methods_and_uses_the_shared_controls(app):
    applied = []
    editor = destinations_qt.ProfileEditor(None, ["Aisling Duval"], load_rules(), applied.append)
    try:
        assert type(editor.activity_choices) is activity_choices_qt.ActivityChoices
        assert editor.activity_boxes is editor.activity_choices.activity_boxes
        assert editor.method_boxes is editor.activity_choices.method_boxes
        assert editor.methods_caption is editor.activity_choices.methods_caption
        editor.load(
            {
                "power": "Aisling Duval",
                "activities": {"bounty_hunting"},
                "methods": {"core"},
                "capacity": 64,
                "pad": "L",
                "reference": "Synthetic",
            }
        )
        assert editor.values()["methods"] == {"core"}
        assert not editor.method_boxes["core"].isEnabled() and editor.apply_button.isEnabled()
        assert "soute" in editor.method_boxes["core"].toolTip()
        editor.apply()
        assert len(applied) == 1 and applied[0]["methods"] == {"core"}
        assert applied[0]["capacity"] == 64 and applied[0]["reference"] == "Synthetic"
    finally:
        editor.deleteLater()
