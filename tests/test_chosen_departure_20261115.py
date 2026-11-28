"""Acceptance cases for the explicit-departure fast path.

These cases neither instantiate Engine nor open SQLite.
"""

from datetime import UTC, datetime
from threading import Lock
from types import SimpleNamespace

import pytest

from emerit import profile
from emerit.app.engine import AppEngine
from emerit.config import Settings
from emerit.rules import load_rules


@pytest.mark.parametrize("chosen", [None, "", " ", "\t\n", "Synthetic Chosen", "  Synthetic Chosen  "])
@pytest.mark.parametrize("current", [None, "", "  Synthetic Current  "])
def test_departure_matches_profile_and_only_reads_live_when_needed(chosen, current, tmp_path):
    engine = object.__new__(AppEngine)
    engine.settings = Settings(
        journal_dir=tmp_path / "journals", data_dir=tmp_path / "data", reference_system="Synthetic Profile"
    )
    engine._rules_owner = SimpleNamespace(rules=load_rules())
    engine._reference_override = chosen
    moment = datetime(2030, 1, 2, tzinfo=UTC)
    calls = []

    def clock():
        calls.append("clock")
        return moment

    def snapshot(received):
        assert received is moment
        calls.append("snapshot")
        return {"star_system": current}

    engine.clock = clock
    engine.live = SimpleNamespace(snapshot=snapshot)
    assert engine.departure() == profile.departure(chosen, current, engine.settings, engine.rules)
    assert calls == ([] if (chosen or "").strip() else ["clock", "snapshot"])


def test_chosen_departure_does_not_enter_an_already_held_live_lock(tmp_path):
    engine = object.__new__(AppEngine)
    engine.settings = Settings(
        journal_dir=tmp_path / "journals", data_dir=tmp_path / "data", reference_system="Synthetic Profile"
    )
    engine._rules_owner = SimpleNamespace(rules=load_rules())
    engine._reference_override = "  Synthetic Chosen  "
    lock = Lock()
    calls = []

    def clock():
        calls.append("clock")
        return datetime(2030, 1, 2, tzinfo=UTC)

    def snapshot(_moment):
        calls.append("snapshot")
        # Refuse immediately if invoked: a regression never hangs this test.
        acquired = lock.acquire(blocking=False)
        if acquired:
            lock.release()
        raise AssertionError("The explicit departure must not consult live state")

    engine.clock = clock
    engine.live = SimpleNamespace(snapshot=snapshot)
    with lock:
        assert engine.departure() == ("Synthetic Chosen", profile.DEPARTURE_CHOSEN)
    assert calls == []


def test_fallback_preserves_a_choice_received_during_the_snapshot(tmp_path):
    engine = object.__new__(AppEngine)
    engine.settings = Settings(
        journal_dir=tmp_path / "journals", data_dir=tmp_path / "data", reference_system="Synthetic Profile"
    )
    engine._rules_owner = SimpleNamespace(rules=load_rules())
    engine._reference_override = None
    moment = datetime(2030, 1, 2, tzinfo=UTC)
    engine.clock = lambda: moment

    def snapshot(received):
        assert received is moment
        engine._reference_override = "  Synthetic Later Choice  "
        return {"star_system": "Synthetic Current"}

    engine.live = SimpleNamespace(snapshot=snapshot)
    assert engine.departure() == ("Synthetic Later Choice", profile.DEPARTURE_CHOSEN)


def test_automatic_departure_preserves_snapshot_failure():
    engine = object.__new__(AppEngine)
    engine._reference_override = " "
    engine.clock = lambda: datetime(2030, 1, 2, tzinfo=UTC)
    failure = RuntimeError("synthetic live failure")

    def snapshot(_moment):
        raise failure

    engine.live = SimpleNamespace(snapshot=snapshot)
    with pytest.raises(RuntimeError) as caught:
        engine.departure()
    assert caught.value is failure


@pytest.mark.parametrize("later", [None, "Synthetic Other"])
def test_chosen_departure_uses_its_captured_choice(monkeypatch, later, tmp_path):
    engine = object.__new__(AppEngine)
    engine.settings = Settings(
        journal_dir=tmp_path / "journals", data_dir=tmp_path / "data", reference_system="Synthetic Profile"
    )
    engine._rules_owner = SimpleNamespace(rules=load_rules())
    engine._reference_override = "Synthetic Chosen"
    original = profile.departure

    def receive(chosen, current, settings, rules):
        assert chosen == "Synthetic Chosen" and current is None
        assert settings is engine.settings and rules is engine.rules
        engine._reference_override = later
        return original(chosen, current, settings, rules)

    monkeypatch.setattr(profile, "departure", receive)
    assert engine.departure() == ("Synthetic Chosen", profile.DEPARTURE_CHOSEN)
    assert engine._reference_override == later
