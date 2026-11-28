# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional squadron facts retain startup ownership, baseline and exact game facts."""

from __future__ import annotations

import json
import threading
from dataclasses import replace

import pytest

from emerit import profile
from emerit.app import first_launch as flow
from emerit.journal import identity
from tests.test_first_launch_flow import NEVER, POWER, context, create, read_meta


@pytest.fixture
def squad_cfg(settings):
    return replace(settings, power=POWER, offline_mode=True, jobs_enabled=False, update_check=False, eddn_enabled=False)


@pytest.mark.parametrize("selected", [False, True])
def test_real_squadron_reader_is_in_the_existing_worker_after_validation_and_name(squad_cfg, monkeypatch, selected):
    events = [
        {"event": "LoadGame", "Commander": "  SYNTHETIC\t Commander ", "FID": "F-SYNTHETIC"},
        {"event": "SquadronStartup", "SquadronName": "SYNTHETIC <&> é Ω", "timestamp": "2026-10-24T16:00:00Z"},
    ]
    path = squad_cfg.journal_dir / "Journal.2026-10-24T160000.01.log"
    path.write_text("".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events), encoding="utf-8")
    before = path.read_bytes()
    calls, results, ui_thread = [], [], threading.get_ident()
    validate, name, squadron = profile.journal_dir_refusal, identity.commander_name, identity.squadron_observation

    def validation(*args):
        calls.append(("validation", threading.get_ident()))
        return validate(*args)

    def commander(*args):
        calls.append(("commander", threading.get_ident()))
        return name(*args)

    def observation(folder, **kwargs):
        calls.append(("squadron", threading.get_ident()))
        assert folder == squad_cfg.journal_dir and kwargs["commander_name"] == "SYNTHETIC Commander"
        return squadron(folder, **kwargs)

    monkeypatch.setattr(profile, "journal_dir_refusal", validation)
    monkeypatch.setattr(identity, "commander_name", commander)
    monkeypatch.setattr(identity, "squadron_observation", observation)
    owner = context(squad_cfg)
    reader = flow.read_selected_journal_facts if selected else flow.read_startup_facts
    worker = threading.Thread(target=lambda: results.append(reader(squad_cfg, owner, stopped=NEVER)))
    worker.start()
    worker.join(10)
    assert not worker.is_alive() and len(results) == 1
    facts = results[0]
    assert [kind for kind, _ in calls] == ["validation", "commander", "squadron"]
    assert len({thread for _, thread in calls}) == 1 and calls[0][1] != ui_thread
    assert facts.game == flow.StartupGameFacts("accepted", "SYNTHETIC Commander")
    assert facts.squadron == identity.SquadronObservation("observed", "SYNTHETIC <&> é Ω", "2026-10-24T16:00:00Z")
    assert flow.StartupFacts(facts.snapshot, POWER, owner).squadron is None
    assert len(facts.snapshot.fields) == len(flow.CHOICE_KEYS) and set(facts.game.__slots__) == {
        "directory_state",
        "commander_name",
    }
    assert path.read_bytes() == before and not squad_cfg.db_path.exists()


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("kind", ["missing", "data", "name_unknown", "welcomed", "database_unknown", "stopped"])
def test_early_or_unreceived_game_facts_never_add_a_squadron_acquisition(
    squad_cfg, monkeypatch, tmp_path, selected, kind
):
    if kind == "missing":
        squad_cfg = replace(squad_cfg, journal_dir=tmp_path / "missing synthetic")
    elif kind == "data":
        squad_cfg.data_dir.mkdir()
        squad_cfg = replace(squad_cfg, journal_dir=tmp_path)
    elif kind == "welcomed":
        create(squad_cfg, [("ui:welcomed", "SYNTHETIC")])
    elif kind == "database_unknown":
        squad_cfg.data_dir.mkdir()
        squad_cfg.db_path.write_bytes(b"SYNTHETIC invalid database")
    monkeypatch.setattr(
        identity, "squadron_observation", lambda *_a, **_k: pytest.fail("No squadron acquisition admitted")
    )
    reader = flow.read_selected_journal_facts if selected else flow.read_startup_facts
    facts = reader(squad_cfg, context(squad_cfg), stopped=lambda: kind == "stopped")
    if facts.game is None:
        assert facts.squadron is None
    else:
        assert facts.squadron == identity.SquadronObservation("unknown")


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("change", ["stop", "database"])
@pytest.mark.parametrize("raises", [False, True])
def test_last_guard_rejects_changed_or_stopped_context_after_squadron_reader_even_on_exception(
    squad_cfg, monkeypatch, selected, change, raises, caplog
):
    stopped, owner, calls = threading.Event(), context(squad_cfg), []
    monkeypatch.setattr(identity, "commander_name", lambda *_: "SYNTHETIC Commander")

    def observation(folder, **kwargs):
        calls.append((folder, kwargs["commander_name"]))
        if change == "stop":
            stopped.set()
        else:
            create(squad_cfg, [("external:change", "SYNTHETIC")])
        if raises:
            raise RuntimeError("PRIVATE unadmitted observation")
        return identity.SquadronObservation("observed", "PRIVATE unadmitted", "2026-10-24T16:00:00Z")

    monkeypatch.setattr(identity, "squadron_observation", observation)
    reader = flow.read_selected_journal_facts if selected else flow.read_startup_facts
    facts = reader(squad_cfg, owner, stopped=stopped.is_set)
    assert calls == [(squad_cfg.journal_dir, "SYNTHETIC Commander")]
    assert facts.snapshot.state == "unknown" and facts.snapshot.fields == ()
    assert facts.game is None and facts.squadron is None and facts.power_candidate is None
    assert caplog.records == []
    if change == "database":
        assert read_meta(squad_cfg) == {"external:change": "SYNTHETIC"}


@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("result", [None, {}, "PRIVATE", RuntimeError("PRIVATE")])
def test_failed_optional_squadron_reader_keeps_existing_facts_and_baseline(
    squad_cfg, monkeypatch, selected, result, caplog
):
    create(squad_cfg, [("squadron:faction", "SYNTHETIC faction"), ("ui:language", "auto")])
    before = read_meta(squad_cfg)
    monkeypatch.setattr(identity, "commander_name", lambda *_: "SYNTHETIC Commander")

    def observation(*_args, **_kwargs):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(identity, "squadron_observation", observation)
    reader = flow.read_selected_journal_facts if selected else flow.read_startup_facts
    facts = reader(squad_cfg, context(squad_cfg), stopped=NEVER)
    assert facts.game == flow.StartupGameFacts("accepted", "SYNTHETIC Commander")
    assert facts.squadron == identity.SquadronObservation("unknown") and facts.power_candidate == POWER
    assert (
        len(facts.snapshot.fields) == len(flow.CHOICE_KEYS) and read_meta(squad_cfg) == before and caplog.records == []
    )
