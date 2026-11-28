"""Synthetic shutdown witnesses for the local ranking owner."""

import threading

from emerit.app import engine as engine_module
from emerit.app import qt
from emerit.app.qt import ViewWorker
from tests.test_fit import qapp  # noqa: F401
from tests.test_local_ranking_engine_20261110 import _observe, _ready

pytest_plugins = ("tests.test_ship_roles_engine",)


def test_local_revocation_does_not_wait_for_actual_busy_job_lock(owner):
    engine, _settings, coordinator, _limits = _ready(owner)
    scope = _observe(engine, coordinator, "Kamadhenu", 10)
    request = coordinator.request(scope)
    locked = threading.Event()
    release = threading.Event()

    def hold_job_lock():
        with engine._job_lock:
            locked.set()
            assert release.wait(5)

    thread = threading.Thread(target=hold_job_lock)
    thread.start()
    try:
        assert locked.wait(5)
        done = threading.Event()
        revoker = threading.Thread(target=lambda: (coordinator.begin_shutdown(), done.set()))
        revoker.start()
        assert done.wait(1), "local revocation waited on the busy engine lock"
        assert not coordinator._owner.is_current(request.generation)
        revoker.join(1)
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive()
    with engine._job_lock:
        coordinator.finish_shutdown_locked()
    assert coordinator._reserved is None


def test_worker_stop_does_not_wait_for_blocked_cleanup():
    entered, release = threading.Event(), threading.Event()

    def blocked_cleanup():
        entered.set()
        assert release.wait(5)

    worker = ViewWorker(lambda *_: None, finalizer=blocked_cleanup)
    try:
        worker.stop(timeout=0.1)
        assert entered.wait(1)
        assert worker._thread.is_alive()
    finally:
        release.set()
        worker._thread.join(5)
    assert not worker._thread.is_alive()


def test_engine_stop_revokes_and_finishes_with_real_busy_job_lock(owner, monkeypatch):
    engine, _settings, coordinator, _limits = _ready(owner)
    request = coordinator.request(_observe(engine, coordinator, "Kamadhenu", 10))
    monkeypatch.setattr(engine_module, "STOP_JOB_WAIT", 0.1)
    locked, release, stopped = threading.Event(), threading.Event(), threading.Event()
    errors = []

    def hold_job_lock():
        with engine._job_lock:
            locked.set()
            assert release.wait(5)

    def stop_engine():
        try:
            engine.stop()
        except Exception as exc:  # capture failures from the worker thread
            errors.append(exc)
        finally:
            stopped.set()

    holder = threading.Thread(target=hold_job_lock)
    stopper = threading.Thread(target=stop_engine)
    holder.start()
    try:
        assert locked.wait(5)
        stopper.start()
        assert engine.stop_event.wait(2)
        assert stopped.wait(3), "engine stop waited indefinitely for the engine lock"
        assert not errors
        assert holder.is_alive(), "the held lock was released before stop completed"
        assert not coordinator._owner.is_current(request.generation)
    finally:
        release.set()
        holder.join(5)
        if stopper.ident is not None:
            stopper.join(5)
    assert not holder.is_alive() and not stopper.is_alive()


def test_worker_runs_finalizer_if_window_delivery_fails():
    finalized = threading.Event()

    def delivery(*_args):
        raise RuntimeError("synthetic destroyed window")

    worker = ViewWorker(delivery, finalizer=finalized.set)
    worker.request("synthetic", lambda: None)
    assert finalized.wait(5)
    worker._thread.join(5)
    assert not worker._thread.is_alive()


def test_repeated_window_stop_then_engine_stop_with_blocked_cleanup(owner, qapp, monkeypatch):  # noqa: F811
    engine, settings, _coordinator, _limits = _ready(owner)
    entered, release = threading.Event(), threading.Event()

    def blocked_cleanup():
        entered.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr(engine._local_ranking, "cleanup_retired", blocked_cleanup)
    window = qt.MainWindow(engine, settings, background_views=True)
    window.timer.stop()
    worker = window.local_ranking_views
    real_stop = worker.stop
    monkeypatch.setattr(worker, "stop", lambda timeout=5: real_stop(timeout=0.1))
    try:
        window.stop_views()
        assert entered.wait(1)
        assert worker._thread.is_alive()
        window.stop_views()
        stopped = threading.Event()
        stop_thread = threading.Thread(target=lambda: (engine.stop(), stopped.set()))
        stop_thread.start()
        assert stopped.wait(3), "blocked cleanup prevented engine stop"
        stop_thread.join(1)
    finally:
        release.set()
        worker._thread.join(5)
        window.deleteLater()
    assert not worker._thread.is_alive()
