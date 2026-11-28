"""Synthetic rare admission noise cannot move the page or repeat failed work."""

from copy import deepcopy

import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import rare_circuit_qt
from tests.test_d319_history_route_controller_qt import native as native
from tests.test_rare_read_retry_controller_qt_20261104 import automatic, pump
from tests.test_ship_roles_engine import owner as owner


def admission(engine, control, pending):
    # These are synthetic owner transitions, without a writer or external input.
    with engine._rare_source_lock:
        engine._rare_eddn_epoch += 1
        engine._rare_eddn_pending = int(pending)
    control.sync()
    pump()


def test_unchanged_admission_epochs_preserve_result_and_avoid_reads(native):
    sheet, control, engine, calls = native
    packet = deepcopy(control._shown.packet)
    before = len(calls)
    for _ in range(100):
        admission(engine, control, True)
        assert not control._automatic_received
        admission(engine, control, False)
        assert control._automatic_received and control._shown.packet == packet
    assert len(calls) == before and sheet.main.pending == []


def test_failed_semantic_inputs_do_not_retry_for_unchanged_admission_epochs(native, monkeypatch):
    sheet, control, engine, _calls = native
    attempts = []

    def fail(*args, **kwargs):
        attempts.append((args, kwargs))
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(engine, "rare_circuit_plan", fail)
    sheet.main.finish(automatic(sheet, control))
    text = control.panel.notice.text()
    for _ in range(100):
        admission(engine, control, True)
        assert control.panel.notice.text() == text
        admission(engine, control, False)
        assert control.panel.notice.text() == text
    assert len(attempts) == 1 and sheet.main.pending == []


def test_real_source_change_retries_after_bounded_failure_delay(native, monkeypatch):
    sheet, control, engine, _calls = native
    now = [100.0]
    monkeypatch.setattr(rare_circuit_qt, "monotonic", lambda: now[0])
    real = engine.rare_circuit_plan
    monkeypatch.setattr(engine, "rare_circuit_plan", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("synthetic")))
    sheet.main.finish(automatic(sheet, control))
    monkeypatch.setattr(engine, "rare_circuit_plan", real)
    with engine._rare_source_lock:
        engine._rare_source_revision += 1
    control.sync()
    assert sheet.main.pending == []
    now[0] += rare_circuit_qt.FAILURE_RETRY_SECONDS
    control.sync()
    assert len(sheet.main.pending) == 1
    result = sheet.main.finish()
    assert control._shown.packet == result and control._automatic_received
    assert control._failed_key is None


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("width", [944, 1520, 1920])
@pytest.mark.parametrize("font_size", [9, 12])
def test_notice_geometry_is_stable_across_guard_states(native, language, width, font_size):
    sheet, control, _engine, _calls = native
    previous = i18n.current()
    try:
        i18n.install(language)
        sheet.setFont(QFont("Segoe UI", font_size))
        sheet.resize(width, 800)
        packet = control._shown.packet
        positions = []
        for state in ("received", "pending", "checking", "checking_delayed", "delayed", "error", "received"):
            control.panel.render(packet, activation=control._activation, state=state)
            pump()
            positions.append((control.panel.groups[0].y(), control.panel.notice.parentWidget().height()))
            notice = control.panel.notice
            assert notice.height() >= notice.heightForWidth(notice.width())
        assert len(set(positions)) == 1
        assert sheet.width() == width
    finally:
        i18n.install(previous)
        QApplication.instance().setFont(QFont("Segoe UI", 9))
