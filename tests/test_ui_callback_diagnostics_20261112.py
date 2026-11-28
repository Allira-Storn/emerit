# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Bounded GUI timings disclose only fixed categories and aggregate durations."""

from types import SimpleNamespace

import pytest

from emerit.app import qt


def test_short_callbacks_stay_silent_and_reset_the_window(caplog):
    state = qt._UIWork()
    state.record("frame", 0, 0.02)
    state.record("header", 5, 5.02)
    assert not caplog.records
    assert state.since == 5.02 and all(value == [0, 0.0, 0.0] for value in state.values.values())


@pytest.mark.parametrize("count,duration", [(1, 0.3), (6, 0.2)])
def test_slow_or_cumulative_work_is_reported_once_per_window(caplog, count, duration):
    state = qt._UIWork()
    for index in range(count):
        state.record("frame", index * 0.3, index * 0.3 + duration)
    assert not caplog.records
    state.record("header", 5, 5.01)
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert "Slow UI callbacks:" in message and f"frame={count}/" in message and "header=1/" in message
    state.record("frame", 6, 6.3)
    assert len(caplog.records) == 1


@pytest.mark.parametrize(
    "kind,category",
    [
        ("view:table", "view_table"),
        ("view:table_first_paint", "view_table"),
        ("view:private-system", "view_other"),
        ("private-kind", "engine_event"),
    ],
)
def test_event_kind_and_payload_never_enter_the_diagnostic(kind, category, caplog):
    clock = iter([0.0, 6.0])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    payload = object()

    @qt._observe_ui_work("engine_event")
    def callback(_owner, event, value):
        assert event == kind
        return value

    assert callback(owner, kind, payload) is payload
    message = caplog.records[0].getMessage()
    assert f"{category}=1/6000/6000" in message
    assert kind not in message and "object at" not in message


def test_nested_callbacks_are_counted_once_and_return_unchanged(caplog):
    clock = iter([0.0, 6.0])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    calls = []

    @qt._observe_ui_work("frame")
    def inner(_owner):
        calls.append("inner")
        return 19

    @qt._observe_ui_work("flush")
    def outer(current):
        calls.append("outer")
        return inner(current)

    assert outer(owner) == 19 and calls == ["outer", "inner"]
    message = caplog.records[0].getMessage()
    assert "flush=1/6000/6000" in message and "frame=0/0/0" in message
    assert not owner._ui_work.active


@pytest.mark.parametrize("callback_fails", [False, True])
def test_logging_failure_does_not_replace_callback_result_or_exception(monkeypatch, callback_fails):
    clock = iter([0.0, 6.0])
    owner = SimpleNamespace(_ui_work=qt._UIWork(lambda: next(clock)))
    failure = ValueError("synthetic callback failure")
    result = object()

    def broken_log(*_args):
        raise RuntimeError("synthetic log failure")

    monkeypatch.setattr(qt.log, "warning", broken_log)

    @qt._observe_ui_work("header")
    def callback(_owner):
        if callback_fails:
            raise failure
        return result

    if callback_fails:
        with pytest.raises(ValueError) as error:
            callback(owner)
        assert error.value is failure
    else:
        assert callback(owner) is result
    assert not owner._ui_work.active


def test_clock_failure_at_entry_still_calls_the_original_once():
    calls = []

    def broken_clock():
        raise RuntimeError("synthetic clock failure")

    owner = SimpleNamespace(_ui_work=qt._UIWork(broken_clock))

    @qt._observe_ui_work("header")
    def callback(_owner):
        calls.append(True)
        return 7

    assert callback(owner) == 7 and calls == [True]
    assert not owner._ui_work.active
