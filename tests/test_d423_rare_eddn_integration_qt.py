"""A committed synthetic EDDN batch revokes old rare actions and readings."""

import json
import threading
import zlib
from datetime import timedelta

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import qt
from emerit.eddn import listener as listener_module
from emerit.eddn.normalize import SCHEMA_JOURNAL
from emerit.powerplay import iso_utc
from emerit.storage import db
from emerit.storage.writer import Writer
from tests.test_d319_history_route_admission import _seed
from tests.test_d319_history_route_controller_qt import native as native
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import NOW, Frozen
from tests.test_ship_roles_engine import owner as owner


def packet():
    stamp = iso_utc(NOW)
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_JOURNAL,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": stamp},
                "message": {
                    "event": "FSDJump",
                    "timestamp": stamp,
                    "StarSystem": "Target",
                    "SystemAddress": 1,
                    "StarPos": [0.0, 0.0, 0.0],
                    "PowerplayState": "Unoccupied",
                    "Powers": ["Edmund Mahon"],
                },
            }
        ).encode("utf-8")
    )


@pytest.mark.parametrize("hidden", [False, True])
def test_real_eddn_commit_revokes_visible_and_hidden_old_packet(owner, monkeypatch, hidden):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    engine._job_role_context()
    writer = Writer(settings.db_path, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    copies = []
    release, entered = threading.Event(), threading.Event()
    main = None
    try:
        main = qt.MainWindow(engine, settings, background_views=False)
        main.timer.stop()
        monkeypatch.setattr(main, "_copy_name", lambda name: copies.append(name))
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        sheet, control = main.consulted, main.consulted.rare_circuit
        assert control._shown is not None and control._shown.packet["plan"]["proposals"]
        control.panel.fold.setChecked(True)
        app.processEvents()
        old_button = control.panel.buttons[1]
        old_button.click()
        assert len(copies) == 1
        copies.clear()
        before = engine.rare_circuit_context_stamp

        def block(_conn):
            entered.set()
            assert release.wait(10)

        blocker = writer.submit_receipt(block, timeout=1)
        assert blocker.accepted and entered.wait(5)
        if hidden:
            main.tabs.setCurrentWidget(main.strategy_page)
            app.processEvents()
            assert not control._visible()
        listener = listener_module.EddnListener(
            settings, writer, threading.Event(), rare_pp_begin=engine._rare_eddn_begin
        )
        producer = threading.Thread(target=listener.process_message, args=(packet(),))
        producer.start()
        producer.join(5)
        assert not producer.is_alive() and listener.kept == 1
        assert engine.rare_eddn_state == "pending" and engine.rare_circuit_semantic_key is None
        assert engine.rare_circuit_context_stamp != before
        if not hidden:
            # The signal has not been pumped; final admission is still fenced.
            old_button.click()
            assert copies == []
        else:
            main.tabs.setCurrentWidget(sheet)
        app.processEvents()
        control.sync()
        assert control._visible() and "Vérification des données" in control.panel.notice.text()
        assert "résultat conservé" in control.panel.notice.text()
        assert all(not button.isEnabled() for button in control.panel.buttons)
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        connection = db.connect_readonly(settings.db_path)
        try:
            row = connection.execute(
                "SELECT powerplay_state, powers, pp_source FROM systems WHERE system_address=1"
            ).fetchone()
            assert row["powerplay_state"] == "Unoccupied" and json.loads(row["powers"]) == ["Edmund Mahon"]
            assert row["pp_source"] == "eddn"
        finally:
            connection.close()
        assert engine.rare_eddn_state == "ready"
        control.sync()
        app.processEvents()
        assert control._shown is not None and control._shown.packet["plan"]["status"] == "ineligible"
        assert not control._shown.packet["plan"]["proposals"] and copies == []
        after_commit = engine.rare_circuit_context_stamp
        listener.process_message(packet())
        assert listener.kept == 1 and engine.rare_circuit_context_stamp == after_commit
        late = json.loads(zlib.decompress(packet()).decode("utf-8"))
        late["message"].update(
            timestamp=iso_utc(NOW - timedelta(seconds=1)),
            PowerplayState="Fortified",
            ControllingPower="Arissa Lavigny-Duval",
            Powers=["Arissa Lavigny-Duval"],
        )
        listener.process_message(zlib.compress(json.dumps(late).encode("utf-8")))
        assert listener.kept == 2 and writer.barrier(10) and writer.failures == 0
        assert engine.rare_circuit_context_stamp != after_commit
        connection = db.connect_readonly(settings.db_path)
        try:
            row = connection.execute("SELECT powerplay_state, powers FROM systems WHERE system_address=1").fetchone()
            assert row["powerplay_state"] == "Unoccupied" and json.loads(row["powers"]) == ["Edmund Mahon"]
        finally:
            connection.close()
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


def test_final_action_admission_is_ordered_after_previous_stamp_checks(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    engine._job_role_context()
    writer = Writer(settings.db_path, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    copies = []
    main = None
    finish = []
    actual = None
    try:
        main = qt.MainWindow(engine, settings, background_views=False)
        main.timer.stop()
        monkeypatch.setattr(main, "_copy_name", lambda name: copies.append(name))
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        control = main.consulted.rare_circuit
        control.panel.fold.setChecked(True)
        app.processEvents()
        button = control.panel.buttons[1]
        actual = engine.rare_eddn_action_admitted

        def begin_after_earlier_checks(stamp):
            terminal = engine._rare_eddn_begin(writer)
            assert terminal is not None
            finish.append(terminal)
            return actual(stamp)

        monkeypatch.setattr(engine, "rare_eddn_action_admitted", begin_after_earlier_checks)
        button.click()
        assert finish and copies == [] and engine.rare_eddn_state == "pending"
    finally:
        if actual is not None:
            monkeypatch.setattr(engine, "rare_eddn_action_admitted", actual)
        for terminal in finish:
            terminal(False)
        if main is not None:
            main.quitting = True
            main.stop_views()
            main.timer.stop()
            main.coalesce.stop()
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


def test_cached_packet_admission_rechecks_fence_after_source_capture(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    engine._job_role_context()
    writer = Writer(settings.db_path, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    app = QApplication.instance() or QApplication([])
    i18n.install("fr")
    main = None
    actual = None
    finish = []
    try:
        main = qt.MainWindow(engine, settings, background_views=False)
        main.timer.stop()
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        control = main.consulted.rare_circuit
        assert control._shown is not None
        renders = []
        actual = engine.rare_eddn_action_admitted

        def begin_after_source_capture(stamp):
            terminal = engine._rare_eddn_begin(writer)
            assert terminal is not None
            finish.append(terminal)
            return actual(stamp)

        monkeypatch.setattr(engine, "rare_eddn_action_admitted", begin_after_source_capture)
        monkeypatch.setattr(
            control.panel,
            "render",
            lambda packet, *, activation, state: renders.append((packet, state)),
        )
        control.sync()
        assert finish and renders == [(control._shown.packet, "checking")] and engine.rare_eddn_state == "pending"
    finally:
        if actual is not None:
            monkeypatch.setattr(engine, "rare_eddn_action_admitted", actual)
        for terminal in finish:
            terminal(False)
        if main is not None:
            main.quitting = True
            main.stop_views()
            main.timer.stop()
            main.coalesce.stop()
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()


def test_history_draft_and_actions_remain_fenced_during_eddn_batch(native, monkeypatch):
    sheet, control, engine, _calls = native
    control.prepare_history(_seed())
    sheet.main.finish()
    control.panel.fold.setChecked(True)
    QApplication.instance().processEvents()
    old = control._history_shown
    assert old is not None and control.panel.proposals
    proposal = control.panel.proposals[0]
    assert proposal.ports
    port = proposal.ports[0]
    token = control._history_activation
    copies = []
    monkeypatch.setattr(sheet.main, "_copy_name", lambda name: copies.append(name), raising=False)
    control.activate(token, proposal.identity, port, "copy")
    assert copies == [port.system_name]
    copies.clear()
    writer = Writer(engine.settings.db_path)  # Only the RAM admission race, no database write.
    engine.writer = writer
    finish = None
    try:
        finish = engine._rare_eddn_begin(writer)
        assert finish is not None
        control.activate(token, proposal.identity, port, "copy")
        assert copies == []
        control.sync()
        assert control._history_seed == _seed() and control._history_shown is old
        assert control.panel._history_mode and "Ancien résultat" in control.panel.notice.text()
        assert all(not button.isEnabled() for button in control.panel.buttons)
        finish(False)  # Rejection: same content can be admitted at a new epoch.
        control.sync()
        assert control._history_shown is old and control.panel._history_mode
    finally:
        if finish is not None:
            finish(False)
        engine.writer = None


def test_history_response_cannot_pass_final_admission_after_batch_begins(native, monkeypatch):
    sheet, control, engine, _calls = native
    control.prepare_history(_seed())
    assert len(sheet.main.pending) == 1
    _name, compute, receive = sheet.main.pending.pop()
    packet = compute()
    assert packet["history_draft"]["seed"] == _seed().packet()
    writer = Writer(engine.settings.db_path)  # The actual computation completed before this RAM race.
    engine.writer = writer
    actual = engine.rare_eddn_action_admitted
    finish = []

    def begin_after_prior_checks(stamp):
        terminal = engine._rare_eddn_begin(writer)
        assert terminal is not None
        finish.append(terminal)
        return actual(stamp)

    monkeypatch.setattr(engine, "rare_eddn_action_admitted", begin_after_prior_checks)
    try:
        receive(packet)
        assert len(finish) == 1 and control._history_shown is None
        assert engine.rare_eddn_state == "pending"
    finally:
        monkeypatch.setattr(engine, "rare_eddn_action_admitted", actual)
        for terminal in finish:
            terminal(False)
        engine.writer = None
