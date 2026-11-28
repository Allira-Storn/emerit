"""Local snapshot admission and Writer receipts, using synthetic files only."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from emerit.journal import market_snapshot
from emerit.storage import db
from tests.conftest import market_json
from tests.test_market_snapshot import _writer
from tests.test_ship_roles_engine import owner as owner


def _sample(journal_dir):
    (journal_dir / "Market.json").write_text(json.dumps(market_json()), encoding="utf-8")


def test_commit_fences_before_enqueue_and_receives_the_duplicate(settings):
    _sample(settings.journal_dir)
    writer = _writer(settings)
    entered, release = threading.Event(), threading.Event()
    terminals = []
    reservations = []

    def block(_conn):
        entered.set()
        assert release.wait(5)

    def reserve(received_writer):
        assert received_writer is writer
        reservations.append("fenced")
        return terminals.append

    try:
        assert writer.submit_receipt(block, timeout=1).accepted and entered.wait(5)
        snapshotter = market_snapshot.MarketSnapshotter(settings.journal_dir, writer, reserve_snapshot=reserve)
        assert snapshotter.capture("startup")
        assert snapshotter.capture("startup")  # Duplicate payload still carries other writes.
        assert reservations == ["fenced", "fenced"]
        assert snapshotter.captured == 2 and not terminals
        release.set()
        assert writer.barrier(10)
        assert terminals == [True, True]
        conn = db.connect_readonly(settings.db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM market_observations").fetchone()[0] > 0
        finally:
            conn.close()
    finally:
        release.set()
        writer.stop()


def test_accepted_then_rolled_back_notifies_failure(settings, monkeypatch):
    _sample(settings.journal_dir)
    writer = _writer(settings)
    outcomes = []

    def fail(_conn):
        raise ValueError("synthetic operation failure")

    monkeypatch.setattr(market_snapshot, "snapshot_ops", lambda *_args: [(fail, ())])
    try:
        snapshotter = market_snapshot.MarketSnapshotter(
            settings.journal_dir, writer, reserve_snapshot=lambda _writer: outcomes.append
        )
        assert snapshotter.capture("startup")  # Return value means accepted, as before.
        assert snapshotter.captured == 1
        assert writer.barrier(10)
        assert outcomes == [False]
    finally:
        writer.stop()


@pytest.mark.parametrize("refusal", [None, "raise", "non_callable"])
def test_refused_reservation_never_submits_or_counts(settings, refusal):
    _sample(settings.journal_dir)

    class WriterThatMustNotRun:
        def submit_many(self, *_args, **_kwargs):
            pytest.fail("unexpected submission")

        def submit_many_receipt(self, *_args, **_kwargs):
            pytest.fail("unexpected submission")

    def reserve(_writer):
        if refusal == "raise":
            raise ValueError("synthetic admission failure")
        if refusal == "non_callable":
            return True
        return None

    snapshotter = market_snapshot.MarketSnapshotter(
        settings.journal_dir, WriterThatMustNotRun(), reserve_snapshot=reserve
    )
    assert not snapshotter.capture("startup") and snapshotter.captured == 0


def test_rejected_receipt_is_not_repeated(settings):
    _sample(settings.journal_dir)
    outcomes = []

    class RejectWriter:
        def submit_many_receipt(self, _ops, *, timeout, on_terminal):
            assert timeout == 30
            on_terminal(False)  # Real Writer finishes a rejected receipt itself.
            return SimpleNamespace(accepted=False)

    snapshotter = market_snapshot.MarketSnapshotter(
        settings.journal_dir, RejectWriter(), reserve_snapshot=lambda _writer: outcomes.append
    )
    assert not snapshotter.capture("startup") and snapshotter.captured == 0
    assert outcomes == [False]


def test_submission_exception_uses_unknown_terminal(settings):
    _sample(settings.journal_dir)
    outcomes = []

    class BrokenWriter:
        def submit_many_receipt(self, _ops, *, timeout, on_terminal):
            assert timeout == 30 and callable(on_terminal)
            raise RuntimeError("synthetic uncertain enqueue")

    snapshotter = market_snapshot.MarketSnapshotter(
        settings.journal_dir, BrokenWriter(), reserve_snapshot=lambda _writer: outcomes.append
    )
    with pytest.raises(RuntimeError, match="synthetic uncertain enqueue"):
        snapshotter.capture("startup")
    assert snapshotter.captured == 0 and outcomes == [None]


def test_without_reservation_uses_existing_submission_api(settings):
    _sample(settings.journal_dir)

    class LegacyWriter:
        calls = 0

        def submit_many(self, ops, *, timeout):
            assert timeout == 30 and len(ops) == 3
            self.calls += 1
            return True

    writer = LegacyWriter()
    snapshotter = market_snapshot.MarketSnapshotter(settings.journal_dir, writer)
    assert snapshotter.capture("startup") and snapshotter.captured == 1 and writer.calls == 1


def test_local_commit_overlaps_powerplay_and_late_terminals_are_idempotent(owner):
    engine, settings, _requests = owner
    _sample(settings.journal_dir)
    writer = _writer(settings)
    engine.writer = writer
    entered, release = threading.Event(), threading.Event()
    snapshot_terminals = []

    def hold_writer(_conn):
        entered.set()
        assert release.wait(10)

    def reserve(received_writer):
        terminal = engine._rare_local_snapshot_begin(received_writer)
        assert terminal is not None
        snapshot_terminals.append(terminal)
        return terminal

    try:
        assert writer.submit_receipt(hold_writer, timeout=1).accepted and entered.wait(5)
        powerplay_done = engine._rare_eddn_begin(writer)
        assert powerplay_done is not None
        snapshotter = market_snapshot.MarketSnapshotter(settings.journal_dir, writer, reserve_snapshot=reserve)
        assert snapshotter.capture("startup")
        assert engine._rare_eddn_pending == 2 and engine.rare_eddn_state == "pending"
        powerplay_done(False)
        assert engine._rare_eddn_pending == 1 and engine.rare_eddn_state == "pending"
        revision = engine._rare_source_revision
        release.set()
        assert writer.barrier(10) and engine.rare_eddn_state == "ready"
        assert engine._rare_source_revision == revision + 1 and engine._rare_eddn_pending == 0
        snapshot_terminals[0](True)
        powerplay_done(None)
        assert engine._rare_source_revision == revision + 1 and engine.rare_eddn_state == "ready"
    finally:
        release.set()
        writer.stop()


def test_market_event_then_late_snapshot_revokes_admitted_packet(owner, monkeypatch):
    """A later foreign-market snapshot must fence an already received plan."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app import qt
    from emerit.records import EventRow
    from tests.test_rare_circuit_reader import _prepare
    from tests.test_ship_roles_engine import NOW, Frozen

    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    engine._job_role_context()
    writer = _writer(settings)
    engine.writer = writer
    entered, release = threading.Event(), threading.Event()
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    copies = []
    main = None

    def hold_writer(_conn):
        entered.set()
        assert release.wait(10)

    try:
        main = qt.MainWindow(engine, settings, background_views=False)
        main.timer.stop()
        monkeypatch.setattr(main, "_copy_name", lambda name: copies.append(name))
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        control = main.consulted.rare_circuit

        row = EventRow(1, 0, NOW.isoformat(), "Market", 1, "Target", 555, None, "{}")
        engine._on_rows([row])
        control.sync()  # The journal-triggered packet is received before capture.
        app.processEvents()
        old_reading = control._shown
        assert old_reading is not None and old_reading.packet["plan"]["proposals"]
        control.panel.fold.setChecked(True)
        app.processEvents()
        old_button = control.panel.buttons[1]
        old_button.click()
        assert copies
        copies.clear()
        revision = engine._rare_source_revision

        assert writer.submit_receipt(hold_writer, timeout=1).accepted and entered.wait(5)
        _sample(settings.journal_dir)  # Market 555 belongs to another synthetic system.
        snapshotter = market_snapshot.MarketSnapshotter(
            settings.journal_dir, writer, reserve_snapshot=engine._rare_local_snapshot_begin
        )
        assert snapshotter.capture("journal:Market")
        assert engine.rare_eddn_state == "pending"
        old_button.click()  # Even before the Qt signal is pumped.
        assert not copies
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        assert engine.rare_eddn_state == "ready" and engine._rare_source_revision > revision
        control.sync()
        app.processEvents()
        assert control._shown is not old_reading
        old_button.click()
        assert not copies
    finally:
        release.set()
        if main is not None:
            main.quitting = True
            main.stop_views()
            main.timer.stop()
            main.coalesce.stop()
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


def test_real_tailer_late_capture_fences_already_admitted_packet(owner, monkeypatch):
    """Exercise Tailer -> Writer -> Snapshotter -> Engine on synthetic data."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit import i18n
    from emerit.app import qt
    from emerit.journal.tailer import JournalTailer
    from tests.test_rare_circuit_reader import _prepare
    from tests.test_ship_roles_engine import NOW, Frozen

    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    engine._job_role_context()
    writer = _writer(settings)
    engine.writer = writer
    reached_capture, allow_capture, capture_submitted = (threading.Event() for _ in range(3))
    writer_entered, writer_release = threading.Event(), threading.Event()
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    copies, failures, consumed = [], [], []
    main = None
    tailer_thread = None

    def hold_writer(_conn):
        writer_entered.set()
        assert writer_release.wait(10)

    class DelayedSnapshotter:
        def __init__(self):
            self.real = market_snapshot.MarketSnapshotter(
                settings.journal_dir, writer, reserve_snapshot=engine._rare_local_snapshot_begin
            )

        def capture(self, *args, **kwargs):
            reached_capture.set()
            assert allow_capture.wait(10)
            result = self.real.capture(*args, **kwargs)
            capture_submitted.set()
            return result

    try:
        main = qt.MainWindow(engine, settings, background_views=False)
        main.timer.stop()
        monkeypatch.setattr(main, "_copy_name", lambda name: copies.append(name))
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        control = main.consulted.rare_circuit
        timestamp = NOW.isoformat()
        payload = market_json(market_id=555, timestamp=timestamp)
        (settings.journal_dir / "Market.json").write_text(json.dumps(payload), encoding="utf-8")
        event = {"event": "Market", "timestamp": timestamp, "MarketID": 555}
        (settings.journal_dir / "Journal.20260914220000.01.log").write_text(json.dumps(event) + "\n", encoding="utf-8")
        tailer = JournalTailer(
            settings, writer, snapshotter=DelayedSnapshotter(), clock=lambda: NOW, on_rows=engine._on_rows
        )

        def run_tailer():
            try:
                consumed.append(tailer.run_once())
            except BaseException as exc:  # Do not lose a test-thread failure.
                failures.append(type(exc).__name__)

        tailer_thread = threading.Thread(target=run_tailer)
        tailer_thread.start()
        assert reached_capture.wait(5)
        assert writer.barrier(10)
        conn = db.connect_readonly(settings.db_path)
        try:
            assert (
                conn.execute("SELECT COUNT(*) FROM journal_events WHERE event='Market' AND market_id=555").fetchone()[0]
                == 1
            )
            assert conn.execute("SELECT COUNT(*) FROM market_snapshots WHERE market_id=555").fetchone()[0] == 0
        finally:
            conn.close()
        control.sync()
        app.processEvents()
        old_reading = control._shown
        assert old_reading is not None and old_reading.packet["plan"]["proposals"]
        control.panel.fold.setChecked(True)
        app.processEvents()
        old_button = control.panel.buttons[1]
        old_button.click()
        assert copies
        copies.clear()
        revision = engine._rare_source_revision

        assert writer.submit_receipt(hold_writer, timeout=1).accepted and writer_entered.wait(5)
        allow_capture.set()
        assert capture_submitted.wait(5)
        assert engine.rare_eddn_state == "pending"
        old_button.click()  # Do not pump the UI before testing the synchronous fence.
        assert not copies
        writer_release.set()
        assert writer.barrier(10) and writer.failures == 0
        tailer_thread.join(timeout=5)
        assert not tailer_thread.is_alive() and not failures and consumed == [1]
        assert engine._rare_source_revision > revision and engine.rare_eddn_state == "ready"
        control.sync()
        app.processEvents()
        assert control._shown is not old_reading
        old_button.click()
        assert not copies
    finally:
        allow_capture.set()
        writer_release.set()
        if tailer_thread is not None:
            tailer_thread.join(timeout=5)
            assert not tailer_thread.is_alive()
        if main is not None:
            main.quitting = True
            main.stop_views()
            main.timer.stop()
            main.coalesce.stop()
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


def test_snapshot_kept_when_reservation_registry_is_saturated(owner):
    from emerit import rare_eddn_watch

    engine, settings, _requests = owner
    _sample(settings.journal_dir)
    writer = _writer(settings)
    engine.writer = writer
    registry = rare_eddn_watch.Registry(max_reservations=1, max_overflow_reservations=1)
    registry.reserve(rare_eddn_watch.Scope.receive(systems=(12,)))
    registry.reserve(rare_eddn_watch.Scope.receive(systems=(13,)))
    engine._rare_eddn_watch = registry
    try:
        snapshotter = market_snapshot.MarketSnapshotter(
            settings.journal_dir, writer, reserve_snapshot=engine._rare_local_snapshot_begin
        )
        assert snapshotter.capture("startup") and writer.barrier(10)
        assert engine.rare_eddn_state == "error"
        assert not engine.rare_eddn_action_admitted(((engine._rare_eddn_epoch, 0, False),))
        conn = db.connect_readonly(settings.db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        writer.stop()


def test_snapshot_kept_when_notifier_cannot_start(owner, monkeypatch):
    engine, settings, _requests = owner
    _sample(settings.journal_dir)
    writer = _writer(settings)
    engine.writer = writer
    original_start = threading.Thread.start

    def refuse_notifier(thread):
        if thread.name == "emerit-rare-eddn":
            raise RuntimeError("synthetic notifier startup failure")
        return original_start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse_notifier)
    try:
        snapshotter = market_snapshot.MarketSnapshotter(
            settings.journal_dir, writer, reserve_snapshot=engine._rare_local_snapshot_begin
        )
        assert snapshotter.capture("startup") and writer.barrier(10)
        assert engine.rare_eddn_state == "error"
        assert not engine.rare_eddn_action_admitted(((engine._rare_eddn_epoch, 0, False),))
        conn = db.connect_readonly(settings.db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        writer.stop()
