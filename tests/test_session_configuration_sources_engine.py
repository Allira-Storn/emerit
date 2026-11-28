# SPDX-License-Identifier: GPL-3.0-or-later
"""Only applied owner decisions qualify a configuration source."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import profile
from emerit.app import session_configuration
from emerit.app.engine import AppEngine
from emerit.storage import db, repo
from tests import test_revisit_choices_engine as revisit_cases

revisit_engine = revisit_cases.engine

NOW = datetime(2026, 10, 27, 14, tzinfo=UTC)


@pytest.fixture
def make_engine(settings, conn, monkeypatch):
    made = []

    def make(*, selection=None, **changes):
        current = replace(settings, offline_mode=True, jobs_enabled=False, update_check=False, **changes)
        if selection == "exact":
            selection = profile.JournalSelection(current)
        elif selection == "equal-foreign":
            selection = profile.JournalSelection(replace(current))
        value = AppEngine(
            current, enable_journal=False, enable_eddn=False, clock=lambda: NOW, journal_selection=selection
        )
        monkeypatch.setattr(value, "_request_safely", lambda *_a, **_k: None)
        made.append(value)
        return value

    yield make
    for value in reversed(made):
        value.stop()


def chosen(engine):
    result = engine.configuration_sources(expected_settings=engine.settings)
    if result is None:
        return frozenset()
    assert type(result) is session_configuration.SourceReceipt
    assert result.owner is engine and result.settings is engine.settings
    assert type(result.generation) is int and result.generation >= 0
    return result.chosen_keys


def save_meta(conn, **values):
    conn.execute("BEGIN IMMEDIATE")
    for key, value in values.items():
        repo.set_meta(conn, key, value)
    conn.execute("COMMIT")


@pytest.mark.parametrize("selection", [None, "exact", "equal-foreign", object()])
def test_only_the_exact_applied_journal_handoff_is_received(make_engine, selection):
    engine = make_engine(selection=selection)
    assert chosen(engine) == (frozenset({"journal_dir"}) if selection == "exact" else frozenset())


@pytest.mark.parametrize(
    ("stored_power", "pad", "expected"),
    [
        ("Aisling Duval", None, {"power"}),
        ("Arissa Lavigny-Duval", None, set()),
        (None, "L", {"required_pad"}),
        (None, "M", set()),
        (None, "invalid", set()),
        ("Aisling Duval", "L", {"power", "required_pad"}),
    ],
)
def test_start_marks_only_the_real_saved_surcharge_branches(make_engine, conn, stored_power, pad, expected):
    values = {}
    if stored_power is not None:
        values[profile.POWER_META_KEY] = stored_power
    if pad is not None:
        values[profile.PAD_META_KEY] = pad
    save_meta(conn, **values)
    engine = make_engine()
    engine.start()
    assert chosen(engine) == frozenset(expected)


def test_power_detected_from_journals_is_not_relabelled_as_a_window_choice(make_engine, monkeypatch):
    engine = make_engine(power="")
    monkeypatch.setattr(profile, "resolve_power", lambda *_a, **_k: "Aisling Duval")
    engine.start()
    assert engine.settings.power == "Aisling Duval"
    assert chosen(engine) == frozenset()


def test_controlled_transitions_carry_only_received_unchanged_causes(make_engine):
    engine = make_engine(selection="exact")
    first = engine.configuration_sources(expected_settings=engine.settings)
    power_settings = engine._apply_power("Aisling Duval", window_choice=True)
    assert power_settings is engine.settings
    assert chosen(engine) == frozenset({"journal_dir", "power"})
    both = engine.configuration_sources(expected_settings=engine.settings)
    pad_settings = engine._apply_pad("L", window_choice=True)
    assert pad_settings is engine.settings
    assert chosen(engine) == frozenset({"journal_dir", "power", "required_pad"})
    engine._apply_power("Denton Patreus")
    assert chosen(engine) == frozenset({"journal_dir", "required_pad"})
    assert first.settings is not engine.settings and first.chosen_keys == frozenset({"journal_dir"})
    assert both.chosen_keys == frozenset({"journal_dir", "power"})
    assert both.generation > first.generation


def test_unrecognized_settings_replacement_does_not_inherit_an_equal_old_cause(make_engine):
    engine = make_engine(selection="exact")
    received = engine.configuration_sources(expected_settings=engine.settings)
    engine.settings = replace(engine.settings)
    assert engine.settings == received.settings and engine.settings is not received.settings
    assert engine.configuration_sources(expected_settings=engine.settings) is None


@pytest.mark.parametrize("change", ["equal-settings", "retired-settings", "stopped"])
def test_ram_source_getter_rejects_unowned_or_retired_captures(make_engine, monkeypatch, change):
    engine = make_engine(selection="exact")
    expected = engine.settings
    if change == "equal-settings":
        expected = replace(expected)
    elif change == "retired-settings":
        engine._apply_pad("L", window_choice=True)
    else:
        engine.stop_event.set()

    def forbidden(*_a, **_k):
        pytest.fail("Source getter tried an acquisition or write")

    monkeypatch.setattr(engine, "_read", forbidden)
    monkeypatch.setattr(engine, "_write", forbidden)
    monkeypatch.setattr(engine, "ui_state", forbidden)
    monkeypatch.setattr(engine, "settings_view", forbidden)
    assert engine.configuration_sources(expected_settings=expected) is None


def test_current_source_getter_is_ram_only_and_reuses_the_received_object(make_engine, monkeypatch):
    engine = make_engine(selection="exact")
    expected = engine.settings
    received = engine.configuration_sources(expected_settings=expected)

    def forbidden(*_a, **_k):
        pytest.fail("Source getter acquired configuration instead of RAM")

    for name in ("_read", "_write", "ui_state", "settings_view"):
        monkeypatch.setattr(engine, name, forbidden)
    monkeypatch.setattr(profile, "stored_journal_dir", forbidden)
    assert engine.configuration_sources(expected_settings=expected) is received


@pytest.mark.parametrize("keys", [{"power"}, ["power"], frozenset({"data_dir"}), frozenset({1})])
def test_private_source_admission_refuses_noncanonical_causes_without_promoting_them(make_engine, keys):
    engine = make_engine()
    before = engine.configuration_sources(expected_settings=engine.settings)
    assert engine._receive_configuration_source(engine.settings, keys) is False
    assert engine.configuration_sources(expected_settings=engine.settings) is before
    assert chosen(engine) == frozenset()


def test_profile_commit_publishes_both_causes_before_its_existing_event(make_engine, monkeypatch):
    engine = make_engine()
    events = []
    monkeypatch.setattr(engine, "_emit", lambda event, payload: events.append((event, chosen(engine))))
    result = engine.set_profile(power="Aisling Duval", pad="L")
    assert result["handle"].committed and result["handle"].callback_error is None
    assert chosen(engine) == frozenset({"power", "required_pad"})
    assert next(value for event, value in events if event == "profile") == frozenset({"power", "required_pad"})
    current = db.connect(engine.settings.db_path)
    try:
        assert repo.get_meta(current, profile.POWER_META_KEY) == "Aisling Duval"
        assert repo.get_meta(current, profile.PAD_META_KEY) == "L"
    finally:
        current.close()


def test_set_power_does_not_admit_the_database_cause_before_the_confirmed_after(make_engine, conn, monkeypatch):
    engine = make_engine()
    stages = []

    def write(_label, operation, after=None):
        stages.append(chosen(engine))
        conn.execute("BEGIN IMMEDIATE")
        operation(conn)
        conn.execute("COMMIT")
        stages.append(chosen(engine))
        after()
        stages.append(chosen(engine))
        return SimpleNamespace(committed=True)

    monkeypatch.setattr(engine, "_write", write)
    engine.set_power("Aisling Duval")
    assert stages == [frozenset(), frozenset(), frozenset({"power"})]
    assert repo.get_meta(conn, profile.POWER_META_KEY) == "Aisling Duval"


def test_failed_power_write_leaves_the_changed_ram_without_a_database_source(make_engine, monkeypatch):
    engine = make_engine()

    def rejected(*_a, **_k):
        raise RuntimeError("SYNTHETIC rejected write")

    monkeypatch.setattr(engine, "_write", rejected)
    with pytest.raises(RuntimeError, match="SYNTHETIC rejected"):
        engine.set_power("Aisling Duval")
    assert engine.settings.power == "Aisling Duval" and chosen(engine) == frozenset()


def test_late_successful_power_after_cannot_qualify_a_newer_settings_object(make_engine, conn, monkeypatch):
    engine = make_engine()

    def write(_label, operation, after=None):
        conn.execute("BEGIN IMMEDIATE")
        operation(conn)
        conn.execute("COMMIT")
        retired = engine.settings
        engine._apply_pad("L", window_choice=True)
        assert engine.settings is not retired
        after()
        return SimpleNamespace(committed=True)

    monkeypatch.setattr(engine, "_write", write)
    engine.set_power("Aisling Duval")
    assert engine.settings.power == "Aisling Duval"
    assert chosen(engine) == frozenset({"required_pad"})
    assert repo.get_meta(conn, profile.POWER_META_KEY) == "Aisling Duval"


def test_equal_public_power_intention_does_not_create_a_replace_or_cause(make_engine):
    engine = make_engine()
    before = engine.settings
    engine.set_power(before.power)
    assert engine.settings is before and chosen(engine) == frozenset()


@pytest.mark.parametrize("change", ["owner", "generation", "receipt-settings", "mutable-keys"])
def test_foreign_or_retired_source_receipt_cannot_be_carried_into_a_controlled_transition(make_engine, change):
    engine = make_engine(selection="exact")
    source = engine.configuration_sources(expected_settings=engine.settings)
    malformed = {
        "owner": replace(source, owner=object()),
        "generation": replace(source, generation=source.generation + 1),
        "receipt-settings": replace(source, settings=replace(source.settings)),
        "mutable-keys": replace(source, chosen_keys={"journal_dir"}),
    }[change]
    engine._configuration_source_receipt = malformed
    assert engine.configuration_sources(expected_settings=engine.settings) is None
    engine._apply_pad("L", window_choice=True)
    assert chosen(engine) == frozenset({"required_pad"})


@pytest.mark.parametrize("retired", ["equal-foreign", "replaced", "stopped"])
def test_private_late_admission_cannot_qualify_retired_settings(make_engine, retired):
    engine = make_engine()
    expected = engine.settings
    if retired == "equal-foreign":
        expected = replace(expected)
    elif retired == "replaced":
        engine._apply_pad("L")
    else:
        engine.stop_event.set()
    before = engine._configuration_source_receipt
    assert engine._receive_configuration_source(expected, frozenset({"power"})) is False
    assert engine._configuration_source_receipt is before


@pytest.mark.parametrize("change_power", [False, True])
def test_revisit_commit_receives_power_before_profile_event_but_not_the_future_folder(
    revisit_engine, tmp_path, monkeypatch, change_power
):
    engine = revisit_engine
    current = revisit_cases.observed(engine)
    active = engine.settings.journal_dir
    folder = tmp_path / "synthetic-next-launch-journals"
    folder.mkdir()
    power = "Denton Patreus" if change_power else engine.power
    events, actual_emit = [], engine._emit

    def emitted(event, payload):
        events.append((event, chosen(engine), engine.settings.journal_dir))
        actual_emit(event, payload)

    monkeypatch.setattr(engine, "_emit", emitted)
    candidate = revisit_cases.attempt(engine, current, power=power, journal_dir=str(folder))
    handle, result = revisit_cases.finish(engine, candidate)
    assert handle.committed and handle.callback_error is None and result.state == "saved"
    assert handle.receipt is result.receipt
    assert engine.settings.journal_dir == active and engine.journal_choice == str(folder)
    expected = frozenset({"power"}) if change_power else frozenset()
    assert chosen(engine) == expected
    assert next(keys for event, keys, _path in events if event == "profile") == expected
    assert all(path == active and "journal_dir" not in keys for _event, keys, path in events)
    persisted = revisit_cases.metadata(engine)
    assert persisted[profile.POWER_META_KEY] == power
    assert persisted[profile.JOURNAL_DIR_META_KEY] == str(folder)
