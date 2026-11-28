# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Native rare result stays honest during a synthetic EDDN confirmation."""

import json
import threading
import zlib
from copy import deepcopy
from datetime import timedelta

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import engine as engine_module
from emerit.app import qt
from emerit.app.rare_circuit_qt import _stamp
from emerit.eddn import listener as listener_module
from emerit.eddn.normalize import SCHEMA_JOURNAL
from emerit.powerplay import iso_utc
from emerit.storage.writer import Writer
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_dedicated_lane_20261104 import pump_until
from tests.test_rare_dedicated_lane_20261104 import running as running
from tests.test_ship_roles_engine import NOW, Frozen
from tests.test_ship_roles_engine import owner as owner


def _packet(at, power, *, state="Fortified"):
    stamp = iso_utc(at)
    return zlib.compress(
        json.dumps(
            {
                "$schemaRef": SCHEMA_JOURNAL,
                "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                "message": {
                    "event": "FSDJump",
                    "timestamp": stamp,
                    "StarSystem": "Target",
                    "SystemAddress": 1,
                    "StarPos": [0.0, 0.0, 0.0],
                    "PowerplayState": state,
                    "ControllingPower": power,
                    "Powers": [power],
                },
            }
        ).encode("utf-8")
    )


@pytest.mark.parametrize("language", ["fr", "en"])
def test_real_confirmation_reuses_dated_result_then_useful_change_recalculates(owner, monkeypatch, language):
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    previous_language = i18n.current()
    i18n.install(language)
    writer = Writer(settings.db_path, batch_size=1, flush_interval=0.01)
    writer.start()
    assert writer.wait_ready(10) and writer.startup_error is None
    engine.writer = writer
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    releases = []
    main = None
    try:
        listener = listener_module.EddnListener(
            settings, writer, threading.Event(), rare_pp_begin=engine._rare_eddn_begin
        )
        listener.process_message(_packet(NOW - timedelta(seconds=2), settings.power))
        assert writer.barrier(10) and writer.failures == 0 and listener.kept == 1
        actual = engine.rare_circuit_plan
        calls = []
        outcomes = {}
        outcome_lock = threading.Lock()
        second_entered, second_release, arm_change = threading.Event(), threading.Event(), threading.Event()
        releases.append(second_release)

        def counted(*args, **kwargs):
            with outcome_lock:
                index = len(calls)
                calls.append((args, kwargs))
            if arm_change.is_set():
                second_entered.set()
                assert second_release.wait(20)
            try:
                result = actual(*args, **kwargs)
            except Exception as exc:
                with outcome_lock:
                    outcomes[index] = exc
                raise
            with outcome_lock:
                outcomes[index] = result
            return result

        monkeypatch.setattr(engine, "rare_circuit_plan", counted)
        main = qt.MainWindow(engine, settings, background_views=True)
        main.timer.stop()
        main.coalesce.stop()
        main.resize(944, 650)
        main.show()
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        control = main.consulted.rare_circuit
        control.sync()
        assert pump_until(lambda: control._automatic_received and control._shown is not None)
        assert calls and control._shown.packet["plan"]["proposals"]
        assert control._pending is None
        baseline_reads = len(calls)
        for _ in range(10):
            QTest.qWait(20)
            app.processEvents()
        assert control._automatic_received and control._pending is None and len(calls) == baseline_reads
        old = deepcopy(control._shown.packet)
        old_moment = old["computed_at"]
        panel = control.panel
        sheet = main.consulted
        assert not sheet.rare_tools_toggle.isChecked() and not panel.isVisible()
        sheet._guide_scroll.ensureWidgetVisible(sheet.rare_tools_toggle, 0, 8)
        QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
        panel.fold.setChecked(True)
        assert pump_until(lambda: bool(panel.buttons) and panel.details_scroll.verticalScrollBar().maximum() > 40)
        bar = panel.details_scroll.verticalScrollBar()
        bar.setValue(35)
        panel.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
        app.processEvents()
        assert panel.buttons[0].hasFocus() and bar.value() > 0
        scroll, identity = bar.value(), panel.proposals[panel._proposal_index].identity
        started, release = threading.Event(), threading.Event()
        releases.append(release)

        def block(_conn):
            started.set()
            assert release.wait(20)

        blocker = writer.submit_receipt(block, timeout=1)
        assert blocker.accepted and pump_until(started.is_set)
        listener.process_message(_packet(NOW - timedelta(seconds=1), settings.power))
        assert listener.kept == 2 and engine.rare_eddn_state == "pending"
        control.sync()
        app.processEvents()
        assert control._shown.packet == old and control._shown.packet["computed_at"] == old_moment
        notice = panel.notice.text()
        assert _stamp(old_moment) in notice
        assert ("Vérification des données" if language == "fr" else "Checking incoming data") in notice
        assert ("calcul en cours" if language == "fr" else "evaluation in progress") not in notice.lower()
        assert all(not button.isEnabled() for button in panel.buttons)
        assert panel.fold.isChecked() and panel.proposals[panel._proposal_index].identity == identity
        assert pump_until(lambda: panel.details_scroll.hasFocus() and bar.value() == scroll)
        assert len(calls) == baseline_reads
        release.set()
        assert writer.barrier(10) and writer.failures == 0
        assert pump_until(lambda: engine.rare_eddn_state == "ready")
        control.sync()
        assert pump_until(lambda: control._automatic_received and any(button.isEnabled() for button in panel.buttons))
        assert len(calls) == baseline_reads and control._shown.packet == old
        assert control._shown.packet["computed_at"] == old_moment and panel.reading() == (True, scroll)
        assert panel.proposals[panel._proposal_index].identity == identity
        assert "Vérification des données" not in panel.notice.text()
        assert "Checking incoming data" not in panel.notice.text()

        arm_change.set()
        listener.process_message(_packet(NOW, "Edmund Mahon", state="Unoccupied"))
        assert writer.barrier(10) and writer.failures == 0 and listener.kept == 3
        control.sync()
        assert pump_until(second_entered.is_set)
        assert len(calls) == baseline_reads + 1 and control._shown.packet == old
        assert all(not button.isEnabled() for button in panel.buttons)
        second_release.set()
        assert pump_until(lambda: control._automatic_received and control._shown.packet != old)
        assert control._shown.packet["plan"]["status"] == "ineligible"
        assert not control._shown.packet["plan"]["proposals"]
        for _ in range(10):
            QTest.qWait(20)
            app.processEvents()
        with outcome_lock:
            changed_calls = calls[baseline_reads:]
            changed_outcomes = [outcomes[index] for index in range(baseline_reads, len(calls))]
        assert len(changed_calls) in (1, 2) and len(changed_outcomes) == len(changed_calls)
        if len(changed_calls) == 2:
            assert isinstance(changed_outcomes[0], engine_module.RareReadVersionChanged)
            first_args, first_options = changed_calls[0]
            retry_args, retry_options = changed_calls[1]
            assert retry_args == first_args
            assert retry_options["context_stamp"] == first_options["context_stamp"]
            assert retry_options["request"][1:] == first_options["request"][1:]
            assert retry_options.get("include_remote", False) is first_options.get("include_remote", False)
            assert retry_options["expected_database_identity"] == changed_outcomes[0].database_identity
        assert isinstance(changed_outcomes[-1], dict)
        assert control._shown.packet == changed_outcomes[-1]
    finally:
        for release in releases:
            release.set()
        if main is not None:
            main.quitting = True
            main.timer.stop()
            main.coalesce.stop()
            main.stop_views()
            engine.unsubscribe(main.listener)
            main.close()
            main.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
        writer.stop(timeout=10)
        assert not writer.is_alive()
        engine.writer = None
        i18n.install(previous_language)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_checking_without_result_and_empty_or_error_are_distinct(running, language):
    main, _engine, _requests, _releases = running
    before = i18n.current()
    i18n.install(language)
    try:
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        control = main.consulted.rare_circuit
        control.sync()
        assert pump_until(lambda: control._automatic_received and control._shown is not None)
        panel = control.panel
        sheet = main.consulted
        app = QApplication.instance()
        assert not sheet.rare_tools_toggle.isChecked() and not panel.isVisible()
        sheet._guide_scroll.ensureWidgetVisible(sheet.rare_tools_toggle, 0, 8)
        QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
        packet = deepcopy(control._shown.packet)
        packet["plan"]["proposals"] = []
        panel.render(packet, activation=control._activation, state="received")
        empty = panel.groups[0].text()
        assert empty and not panel.proposals
        panel.render(packet, activation=control._activation, state="checking")
        assert panel.groups[0].text() == empty and _stamp(packet["computed_at"]) in panel.notice.text()
        assert ("Vérification des données" if language == "fr" else "Checking incoming data") in panel.notice.text()
        panel.render(packet, activation=control._activation, state="error")
        assert panel.groups[0].text() == empty
        assert ("impossible" if language == "fr" else "unable to update") in panel.notice.text().lower()
        assert ("Vérification des données" if language == "fr" else "Checking incoming data") not in panel.notice.text()
        panel.render(None, activation=control._activation, state="checking")
        assert ("Vérification des données" if language == "fr" else "Checking incoming data") in panel.notice.text()
        assert panel.groups[0].text() != empty or not panel.groups[0].isVisible()
        assert not panel.proposals
    finally:
        i18n.install(before)
