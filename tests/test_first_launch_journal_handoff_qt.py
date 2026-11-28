# SPDX-License-Identifier: GPL-3.0-or-later
"""A received saved folder reaches both launch consumers without an early lease gap."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from emerit.app import first_launch, qt  # noqa: E402


def launch(settings, monkeypatch, outcome, *, allowed=True, smoke=None, failure=None):
    app = QApplication.instance() or QApplication([])
    seen = {"events": [], "messages": [], "preference_reads": 0}

    class Session:
        def __init__(self, value, *, journal_choice_allowed):
            assert value is settings
            self.closed = False
            seen["policy"] = journal_choice_allowed
            seen["session"] = self
            seen["events"].append("session")

        def close(self):
            assert not self.closed
            self.closed = True
            seen["events"].append("handoff")
            if failure == "handoff" and "engine_settings" in seen:
                raise RuntimeError("SYNTHETIC handoff failure")

    class Engine:
        def __init__(self, value, **kwargs):
            seen["engine_settings"] = value
            seen["clock"] = kwargs["clock"]
            seen["events"].append("engine")

        def start(self):
            if "session" in seen:
                assert not seen["session"].closed
            seen["events"].append("start")
            if failure == "start":
                raise RuntimeError("SYNTHETIC engine start failure")

        def stop(self):
            seen["events"].append("stop")

        def unsubscribe(self, _listener):
            pass

    class Window:
        def __init__(self, _engine, value, **_kwargs):
            if "session" in seen:
                assert seen["session"].closed
            seen["window_settings"] = value
            seen["window_policy"] = _kwargs.get("journal_choice_allowed")
            seen["events"].append("window")
            self.here = SimpleNamespace(refresh_guide=lambda: None)
            self.timer = SimpleNamespace(stop=lambda: None)
            self.pending_installer = None
            self.listener = object()

        def restore_window_state(self):
            pass

        def show(self):
            pass

        def start_opening(self, *, first_launch, opening=None):
            seen["opening"] = first_launch
            seen["opening_action"] = opening

        def save_before_quit(self):
            pass

        def refresh_candidates(self):
            pass

        def refresh_activity(self):
            pass

        def refresh_context(self, **_kwargs):
            QTimer.singleShot(0, app.quit)

        def quit(self):
            seen["smoke_quit_requested"] = True

        def welcome(self):
            pytest.fail("No second welcome belongs to the received flow")

        def _detach_back_filter(self):
            pass

        def stop_views(self):
            pass

    class Messages:
        @staticmethod
        def critical(*args):
            seen["messages"].append(args)

    def stored(value, *, received=None):
        seen["preference_reads"] += 1
        return value

    monkeypatch.setattr(qt, "QMessageBox", Messages)
    monkeypatch.setattr(qt, "_stored_language", lambda _value: "fr")
    monkeypatch.setattr(qt, "_with_chosen_journal_dir", stored)
    monkeypatch.setattr(qt.lock, "other_app", lambda _value: None)
    monkeypatch.setattr(qt.welcome_qt, "FirstLaunchSession", Session)
    monkeypatch.setattr(qt.welcome_qt, "run_first_launch", lambda *_a, **_kw: outcome)
    monkeypatch.setattr(qt.welcome_qt, "should_welcome", lambda _engine: False)
    monkeypatch.setattr(qt, "AppEngine", Engine)
    monkeypatch.setattr(qt, "MainWindow", Window)
    seen["exit_code"] = qt.run_ui(
        settings, enable_eddn=False, enable_journal=False, chosen_journal_dir=allowed, smoke=smoke
    )
    assert seen["preference_reads"] == int(allowed)
    return seen


def test_explicit_saved_folder_is_the_same_received_object_in_both_consumers(settings, tmp_path, monkeypatch):
    selected = tmp_path / "selected &é"
    selected.mkdir()
    effective = replace(settings, journal_dir=selected)
    outcome = first_launch.FlowOutcome("saved", effective_settings=effective)
    seen = launch(settings, monkeypatch, outcome)
    assert seen["exit_code"] == 0 and not seen["messages"]
    assert seen["engine_settings"] is seen["window_settings"] is effective
    assert settings.journal_dir != selected
    assert seen["policy"] is True
    assert seen["events"] == ["session", "engine", "start", "handoff", "window", "stop"]
    assert seen["opening"] is True


@pytest.mark.parametrize("kind", ["saved", "later", "not_presented"])
@pytest.mark.parametrize("allowed", [True, False])
def test_no_folder_intention_keeps_the_exact_launch_entry(settings, monkeypatch, kind, allowed):
    outcome = first_launch.FlowOutcome(kind, effective_settings=settings if kind == "saved" else None)
    seen = launch(settings, monkeypatch, outcome, allowed=allowed)
    assert seen["exit_code"] == 0 and not seen["messages"]
    assert seen["engine_settings"] is seen["window_settings"] is settings
    assert seen["policy"] is allowed
    assert seen["window_policy"] is allowed


@pytest.mark.parametrize("kind", ["later", "not_presented"])
def test_an_effective_value_from_an_unsaved_outcome_is_not_admitted(settings, tmp_path, monkeypatch, kind):
    foreign = replace(settings, journal_dir=tmp_path / "unconfirmed")
    seen = launch(settings, monkeypatch, first_launch.FlowOutcome(kind, effective_settings=foreign))
    assert seen["exit_code"] == 0
    assert seen["engine_settings"] is seen["window_settings"] is settings


@pytest.mark.parametrize("invalid", ["missing", "type", "data", "power", "cli"])
def test_invalid_saved_settings_never_construct_an_engine(settings, tmp_path, monkeypatch, invalid):
    effective = {
        "missing": None,
        "type": SimpleNamespace(journal_dir=settings.journal_dir),
        "data": replace(settings, data_dir=tmp_path / "another data"),
        "power": replace(settings, power="Zemina Torval"),
        "cli": replace(settings, journal_dir=tmp_path / "other journals"),
    }[invalid]
    seen = launch(
        settings,
        monkeypatch,
        first_launch.FlowOutcome("saved", effective_settings=effective),
        allowed=invalid != "cli",
    )
    assert seen["exit_code"] == 1 and len(seen["messages"]) == 1
    assert seen["events"] == ["session", "handoff"]
    assert "engine_settings" not in seen and "window_settings" not in seen


def test_close_outcome_never_constructs_an_engine(settings, monkeypatch):
    seen = launch(settings, monkeypatch, first_launch.FlowOutcome("close"))
    assert seen["exit_code"] == 1 and seen["events"] == ["session", "handoff"]
    assert not seen["messages"]


def test_smoke_keeps_its_fixed_clock_and_never_enters_the_welcome(settings, tmp_path, monkeypatch):
    foreign = replace(settings, journal_dir=tmp_path / "not admitted")
    seen = launch(settings, monkeypatch, first_launch.FlowOutcome("saved", effective_settings=foreign), smoke=0.001)
    assert seen["exit_code"] == 0 and "session" not in seen
    assert seen["engine_settings"] is seen["window_settings"] is settings
    assert seen["clock"]() == datetime(2026, 9, 14, 20, tzinfo=UTC)
    assert seen["opening"] is False
