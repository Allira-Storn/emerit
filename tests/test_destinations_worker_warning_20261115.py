"""Synthetic clocks and callables for the bounded Destinations worker warning."""

import threading
from contextlib import contextmanager

import pytest

from emerit.app import qt


@pytest.fixture
def diagnostic(monkeypatch):
    now = [0.0]
    warnings = []
    budget = qt._ViewWarningBudget()
    monkeypatch.setattr(qt, "_view_warning_clock", lambda: now[0])
    monkeypatch.setattr(qt, "_view_warning_budget", budget)
    monkeypatch.setattr(qt.log, "isEnabledFor", lambda _level: True)
    monkeypatch.setattr(qt.log, "warning", lambda *args: warnings.append(args))
    return now, warnings, budget


def worker(deliver):
    """Exercise the production loop deterministically, without starting Qt."""
    result = object.__new__(qt.ViewWorker)
    result._lock = threading.Lock()
    result._wake = threading.Event()
    result._pending = {}
    result._stopping = False
    result._deliver = deliver
    return result


def finish_once(w, values):
    def deliver(name, result):
        values.append((name, result))
        w._stopping = True

    w._deliver = deliver


@pytest.mark.parametrize(("elapsed", "expected"), [(0.499, 0), (0.4999999, 0), (0.5, 1), (0.5000001, 1)])
def test_raw_threshold_and_same_object(diagnostic, elapsed, expected):
    now, warnings, _budget = diagnostic
    payload = {"error": "synthetic private content"}
    values = []
    w = worker(None)
    finish_once(w, values)

    def compute():
        now[0] = elapsed
        return payload

    w.request("table", compute)
    w._run_views()
    assert values == [("table", payload)] and values[0][1] is payload
    assert len(warnings) == expected
    if expected:
        assert warnings == [("Slow Destinations worker: queue_ms=%d compute_ms=%d suppressed=%d", 0, 500, 0)]


def test_coalescing_measures_only_replacement_and_delivery_precedes_log(diagnostic, monkeypatch):
    now, warnings, budget = diagnostic
    events = []
    closed = []
    w = worker(None)
    payload = object()

    @contextmanager
    def temporary_read():
        try:
            yield
        finally:
            closed.append(True)

    def discarded():
        raise AssertionError("Replaced callable must not run")

    def compute():
        events.append("compute")
        with temporary_read():
            now[0] = 1.5
        return payload

    def deliver(name, result):
        assert name == "table" and result is payload and closed == [True]
        events.append("signal")
        w._stopping = True

    def warning(*args):
        assert w._lock.acquire(False)
        w._lock.release()
        assert budget._lock.acquire(False)
        budget._lock.release()
        events.append("log")
        warnings.append(args)

    w._deliver = deliver
    monkeypatch.setattr(qt.log, "warning", warning)
    w.request("table", discarded)
    now[0] = 0.25
    w.request("table", compute)
    now[0] = 1.0
    w._run_views()
    assert events == ["compute", "signal", "log"]
    assert warnings == [("Slow Destinations worker: queue_ms=%d compute_ms=%d suppressed=%d", 750, 500, 0)]
    assert not w._pending


@pytest.mark.parametrize("name", ["guide", "strategy", "table"])
def test_other_views_and_disabled_warning_do_not_read_clock(diagnostic, monkeypatch, name):
    _now, warnings, _budget = diagnostic
    monkeypatch.setattr(qt.log, "isEnabledFor", lambda _level: name != "table")

    def forbidden():
        pytest.fail("Diagnostic clock must not be read")

    monkeypatch.setattr(qt, "_view_warning_clock", forbidden)
    result = object()
    values = []
    w = worker(None)
    finish_once(w, values)

    def compute():
        return result

    w.request(name, compute)
    assert w._pending[name] is compute
    w._run_views()
    assert values[0][1] is result and warnings == []


@pytest.mark.parametrize("failure_type", [RuntimeError, BaseException])
@pytest.mark.parametrize("fault_at", [1, 2, 3, 4])
def test_clock_failure_does_not_replace_delivery(diagnostic, monkeypatch, fault_at, failure_type):
    _now, warnings, _budget = diagnostic
    calls = []

    def clock():
        calls.append(True)
        if len(calls) == fault_at:
            raise failure_type("private diagnostic failure")
        return float(len(calls))

    monkeypatch.setattr(qt, "_view_warning_clock", clock)
    payload = object()
    values = []
    w = worker(None)
    finish_once(w, values)
    w.request("table_first_paint", lambda: payload)
    w._run_views()
    assert values[0][1] is payload and warnings == []


def test_exception_retains_existing_delivery_and_no_new_private_warning(diagnostic, monkeypatch):
    now, warnings, _budget = diagnostic
    original = ValueError("synthetic private error")
    existing = []
    monkeypatch.setattr(qt.log, "exception", lambda *args: existing.append(args))
    values = []
    w = worker(None)
    finish_once(w, values)

    def compute():
        now[0] = 2.0
        raise original

    w.request("table", compute)
    w._run_views()
    assert values[0][1] is original
    assert len(existing) == 1 and warnings == []


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError])
def test_signal_failure_keeps_existing_policy_without_warning(diagnostic, error_type):
    now, warnings, _budget = diagnostic
    failure = error_type("synthetic delivery failure")

    def deliver(*_args):
        raise failure

    def compute():
        now[0] = 1.0
        return object()

    w = worker(deliver)
    w.request("table", compute)
    if error_type is RuntimeError:
        w._run_views()
    else:
        with pytest.raises(ValueError) as caught:
            w._run_views()
        assert caught.value is failure
    assert warnings == []


@pytest.mark.parametrize("failure_type", [RuntimeError, BaseException])
def test_two_worker_views_share_budget_and_failed_handler_consumes_reservation(diagnostic, monkeypatch, failure_type):
    now, warnings, budget = diagnostic
    delivered = []

    def warning(*args):
        warnings.append(args)
        raise failure_type("synthetic logging failure")

    monkeypatch.setattr(qt.log, "warning", warning)
    for name, start in [("table", 0.0), ("table_first_paint", 1.0), ("table", 5.0)]:
        now[0] = start
        w = worker(None)
        finish_once(w, delivered)

        def compute():
            now[0] += 0.5
            return object()

        w.request(name, compute)
        w._run_views()
    assert len(delivered) == 3 and len(warnings) == 2
    assert warnings[0][-1] == 0 and warnings[1][-1] == 1
    assert budget._suppressed == 0


def test_budget_saturates_and_uses_actual_reservation_time(diagnostic):
    now, _warnings, budget = diagnostic
    assert budget.reserve() == 0
    budget._suppressed = 65534
    now[0] = 4.999999
    assert budget.reserve() is None and budget.reserve() is None
    assert budget._suppressed == 65535
    now[0] = 5.0
    assert budget.reserve() == 65535
    assert budget._last == 5.0 and budget._suppressed == 0


def test_interleaving_allows_reversed_writes_without_holding_budget_lock(diagnostic, monkeypatch):
    now, warnings, budget = diagnostic
    a = qt._TimedDestinationView(lambda: None, 0.0)
    a._started, a._finished = 0.0, 0.5
    b = qt._TimedDestinationView(lambda: None, 5.0)
    b._started, b._finished = 5.0, 5.75
    reservations = []
    original = budget.reserve

    def reserve():
        value = original()
        reservations.append(budget._last)
        if len(reservations) == 1:
            now[0] = 5.5
            b.report()
        return value

    monkeypatch.setattr(budget, "reserve", reserve)

    def warning(*args):
        assert budget._lock.acquire(False)
        budget._lock.release()
        warnings.append(args)

    monkeypatch.setattr(qt.log, "warning", warning)
    now[0] = 0.5
    a.report()
    assert reservations == [0.5, 5.5]
    assert [x[2] for x in warnings] == [750, 500]


def test_simultaneous_reservations_are_process_shared(diagnostic):
    now, _warnings, budget = diagnostic
    now[0] = 10.0
    barrier = threading.Barrier(3)
    results = []

    def reserve():
        barrier.wait(timeout=2)
        results.append(budget.reserve())

    threads = [threading.Thread(target=reserve) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        barrier.wait(timeout=2)
    finally:
        for thread in threads:
            thread.join(timeout=2)
    assert all(not thread.is_alive() for thread in threads)
    assert len(results) == 2 and results.count(0) == 1 and results.count(None) == 1
    assert budget._suppressed == 1


def test_warning_runs_on_actual_worker_after_delivery(diagnostic, monkeypatch):
    now, warnings, _budget = diagnostic
    owner_thread = threading.get_ident()
    finished = threading.Event()
    events = []
    payload = object()

    def deliver(name, result):
        events.append(("signal", threading.get_ident()))
        assert name == "table" and result is payload

    def warning(*args):
        events.append(("warning", threading.get_ident()))
        warnings.append(args)
        finished.set()

    def compute():
        events.append(("compute", threading.get_ident()))
        now[0] = 1.0
        return payload

    monkeypatch.setattr(qt.log, "warning", warning)
    w = qt.ViewWorker(deliver, thread_name="synthetic-destination-warning")
    try:
        w.request("table", compute)
        assert finished.wait(timeout=2)
    finally:
        w.stop(timeout=2)
    assert not w._thread.is_alive()
    assert [name for name, _thread in events] == ["compute", "signal", "warning"]
    assert len({thread for _name, thread in events}) == 1
    assert events[0][1] != owner_thread and len(warnings) == 1


def test_submission_clock_precedes_worker_lock(diagnostic):
    now, warnings, _budget = diagnostic
    values = []
    w = worker(None)
    finish_once(w, values)
    lock = w._lock

    class SubmissionDelay:
        def __enter__(self):
            now[0] = 0.75
            return lock.__enter__()

        def __exit__(self, *args):
            return lock.__exit__(*args)

    w._lock = SubmissionDelay()
    w.request("table", lambda: object())
    w._lock = lock
    w._run_views()
    assert len(values) == 1
    assert warnings == [("Slow Destinations worker: queue_ms=%d compute_ms=%d suppressed=%d", 750, 0, 0)]


@pytest.mark.parametrize("failure_type", [RuntimeError, BaseException])
def test_enabled_check_failure_enqueues_unchanged_callable(diagnostic, monkeypatch, failure_type):
    _now, warnings, _budget = diagnostic

    def broken_enabled(_level):
        raise failure_type("synthetic diagnostic failure")

    monkeypatch.setattr(qt.log, "isEnabledFor", broken_enabled)
    payload = object()

    def compute():
        return payload

    values = []
    w = worker(None)
    finish_once(w, values)
    w.request("table", compute)
    assert w._pending["table"] is compute
    w._run_views()
    assert values[0][1] is payload and warnings == []


def test_business_baseexception_remains_unhandled(diagnostic):
    _now, warnings, _budget = diagnostic
    failure = BaseException("synthetic business failure")

    def compute():
        raise failure

    values = []
    w = worker(None)
    finish_once(w, values)
    w.request("table", compute)
    with pytest.raises(BaseException) as caught:
        w._run_views()
    assert caught.value is failure
    assert values == [] and warnings == []
