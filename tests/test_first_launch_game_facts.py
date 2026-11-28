# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional startup game observations stay local and tied to their owned context."""

from __future__ import annotations

import json
import threading
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import profile
from emerit.app import first_launch as flow
from emerit.journal import identity
from tests.test_first_launch_flow import NEVER, POWER, context, create, read_meta


@pytest.fixture
def game_cfg(settings):
    return replace(
        settings,
        power=POWER,
        offline_mode=True,
        jobs_enabled=False,
        update_check=False,
        eddn_enabled=False,
    )


def test_game_transport_is_frozen_optional_and_does_not_expand_the_sql_baseline(game_cfg):
    owner = context(game_cfg)
    snapshot = flow.read_choice_snapshot(game_cfg, owner, stopped=NEVER)
    assert flow.StartupFacts(snapshot, POWER, owner).game is None
    assert flow.CHOICE_KEYS == (
        "ui:welcomed",
        "ui:power",
        "squadron:faction",
        "ui:language",
        "ui:journal_dir",
        "ui:activities",
        "ui:mining_methods",
        "squadron:declared_absent_at",
        "squadron:membership_at",
        "squadron:previous_membership",
        "squadron:last_startup_at",
    )
    assert tuple(field.key for field in snapshot.fields) == flow.CHOICE_KEYS
    game = flow.StartupGameFacts("accepted", "SYNTHETIC Commander")
    assert not hasattr(game, "__dict__")
    with pytest.raises(FrozenInstanceError):
        game.commander_name = "changed"
    assert not game_cfg.db_path.exists()


@pytest.mark.parametrize("event", ["Commander", "LoadGame"])
def test_real_name_reader_normalizes_synthetic_names_without_writing_or_leaving_its_worker(
    game_cfg, monkeypatch, event
):
    raw_name = " \t SYNTHETIC <b>é Ω</b>  &\nCommander "
    expected = "SYNTHETIC <b>é Ω</b> & Commander"
    path = game_cfg.journal_dir / "Journal.2026-10-24T12.00.00.01.log"
    key = "Name" if event == "Commander" else "Commander"
    original_bytes = (json.dumps({"event": event, key: raw_name}, ensure_ascii=False) + "\n").encode("utf-8")
    path.write_bytes(original_bytes)
    actual_reader, ui_thread = identity.commander_name, threading.get_ident()
    calls, received = [], []

    def observed(folder):
        calls.append((folder, threading.get_ident()))
        return actual_reader(folder)

    monkeypatch.setattr(identity, "commander_name", observed)
    owner = context(game_cfg)
    worker = threading.Thread(target=lambda: received.append(flow.read_startup_facts(game_cfg, owner, stopped=NEVER)))
    worker.start()
    worker.join(10)
    assert not worker.is_alive() and len(received) == 1
    facts = received[0]
    assert facts.snapshot.state == "database_absent" and facts.context == owner and facts.power_candidate == POWER
    assert facts.game == flow.StartupGameFacts("accepted", expected)
    assert len(calls) == 1 and calls[0][0] == game_cfg.journal_dir and calls[0][1] != ui_thread
    assert path.read_bytes() == original_bytes and not game_cfg.db_path.exists()


@pytest.mark.parametrize("kind", ["missing", "data"])
def test_real_invalid_journal_folders_never_call_the_name_reader(game_cfg, monkeypatch, tmp_path, kind):
    if kind == "missing":
        configured = replace(game_cfg, journal_dir=tmp_path / "missing synthetic journals")
    else:
        game_cfg.data_dir.mkdir()
        configured = replace(game_cfg, journal_dir=tmp_path)
    monkeypatch.setattr(identity, "commander_name", lambda *_: pytest.fail("A refused folder was read"))
    facts = flow.read_startup_facts(configured, context(configured), stopped=NEVER)
    assert facts.snapshot.state == "database_absent" and facts.power_candidate == POWER
    assert facts.game == flow.StartupGameFacts(kind)
    assert not game_cfg.db_path.exists()


@pytest.mark.parametrize("result", ["unexpected", 7, True, RuntimeError("PRIVATE validation failure")])
def test_unknown_folder_observations_preserve_exact_baseline_without_reading_names(
    game_cfg, monkeypatch, result, caplog
):
    create(game_cfg, [("ui:power", POWER), ("squadron:faction", "SYNTHETIC faction"), ("ui:language", "auto")])
    before = read_meta(game_cfg)
    calls = []

    def validate(folder, data):
        calls.append((folder, data))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(profile, "journal_dir_refusal", validate)
    monkeypatch.setattr(identity, "commander_name", lambda *_: pytest.fail("An unknown folder was read"))
    facts = flow.read_startup_facts(game_cfg, context(game_cfg), stopped=NEVER)
    assert calls == [(game_cfg.journal_dir, game_cfg.data_dir)]
    assert facts.snapshot.state == "received" and facts.power_candidate == POWER
    assert [(f.key, f.present, f.sql_type, f.raw) for f in facts.snapshot.fields] == [
        ("ui:welcomed", False, None, None),
        ("ui:power", True, "text", POWER),
        ("squadron:faction", True, "text", "SYNTHETIC faction"),
        ("ui:language", True, "text", "auto"),
        ("ui:journal_dir", False, None, None),
        ("ui:activities", False, None, None),
        ("ui:mining_methods", False, None, None),
        ("squadron:declared_absent_at", False, None, None),
        ("squadron:membership_at", False, None, None),
        ("squadron:previous_membership", False, None, None),
        ("squadron:last_startup_at", False, None, None),
    ]
    assert facts.game == flow.StartupGameFacts("unknown")
    assert read_meta(game_cfg) == before and caplog.records == []


class _Name(str):
    pass


@pytest.mark.parametrize(
    "result",
    [
        None,
        "",
        " \t\n",
        7,
        True,
        b"PRIVATE name",
        ["PRIVATE name"],
        _Name("PRIVATE name"),
        RuntimeError("PRIVATE name"),
    ],
)
def test_unreceived_name_is_unknown_and_never_stored_or_logged(game_cfg, monkeypatch, result, caplog):
    create(game_cfg, [("ui:power", POWER), ("squadron:faction", "SYNTHETIC faction"), ("ui:language", "en")])
    before, calls = read_meta(game_cfg), []

    def reader(folder):
        calls.append(folder)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(identity, "commander_name", reader)
    facts = flow.read_startup_facts(game_cfg, context(game_cfg), stopped=NEVER)
    assert calls == [game_cfg.journal_dir]
    assert facts.snapshot.state == "received" and len(facts.snapshot.fields) == len(flow.CHOICE_KEYS)
    assert facts.game == flow.StartupGameFacts("accepted") and facts.power_candidate == POWER
    assert read_meta(game_cfg) == before and caplog.records == []


@pytest.mark.parametrize("phase", ["validation", "commander"])
@pytest.mark.parametrize("change", ["stop", "database"])
@pytest.mark.parametrize("raises", [False, True])
def test_every_local_reader_exit_rejects_stopped_or_changed_context_even_after_an_exception(
    game_cfg, monkeypatch, phase, change, raises, caplog
):
    stopped, calls = threading.Event(), []
    owner = context(game_cfg)
    original_validator = profile.journal_dir_refusal

    def alter():
        if change == "stop":
            stopped.set()
        else:
            create(game_cfg, [("external:change", "SYNTHETIC")])
        if raises:
            raise RuntimeError("PRIVATE reader failure")

    def validate(folder, data):
        calls.append("validation")
        assert folder == game_cfg.journal_dir and data == game_cfg.data_dir
        if phase == "validation":
            alter()
        return original_validator(folder, data)

    def reader(folder):
        calls.append("commander")
        assert phase == "commander" and folder == game_cfg.journal_dir
        alter()
        return "PRIVATE unadmitted Commander"

    monkeypatch.setattr(profile, "journal_dir_refusal", validate)
    monkeypatch.setattr(identity, "commander_name", reader)
    facts = flow.read_startup_facts(game_cfg, owner, stopped=stopped.is_set)
    assert calls == (["validation"] if phase == "validation" else ["validation", "commander"])
    assert facts.snapshot.state == "unknown" and facts.snapshot.fields == ()
    assert facts.power_candidate is None and facts.game is None and facts.context == owner
    assert caplog.records == []
    if change == "database":
        assert read_meta(game_cfg) == {"external:change": "SYNTHETIC"}
    else:
        assert not game_cfg.db_path.exists()


@pytest.mark.parametrize("kind", ["welcomed", "unknown", "stopped"])
def test_early_returns_do_not_add_folder_validation_or_name_acquisition(game_cfg, monkeypatch, kind):
    if kind == "welcomed":
        create(game_cfg, [("ui:welcomed", "SYNTHETIC previous version")])
    elif kind == "unknown":
        game_cfg.data_dir.mkdir()
        game_cfg.db_path.write_bytes(b"SYNTHETIC not a sqlite database")
    monkeypatch.setattr(profile, "journal_dir_refusal", lambda *_: pytest.fail("Unexpected folder validation"))
    monkeypatch.setattr(identity, "commander_name", lambda *_: pytest.fail("Unexpected name acquisition"))
    facts = flow.read_startup_facts(game_cfg, context(game_cfg), stopped=lambda: kind == "stopped")
    assert facts.game is None and facts.power_candidate is None
    assert facts.snapshot.state == ("received" if kind == "welcomed" else "unknown")


def test_accepted_empty_directory_is_not_a_negative_commander_or_collection_fact(game_cfg):
    facts = flow.read_startup_facts(game_cfg, context(game_cfg), stopped=NEVER)
    assert facts.snapshot.state == "database_absent" and facts.power_candidate == POWER
    assert facts.game == flow.StartupGameFacts("accepted", None)
    assert set(facts.game.__slots__) == {"directory_state", "commander_name"}
    assert not game_cfg.db_path.exists()
