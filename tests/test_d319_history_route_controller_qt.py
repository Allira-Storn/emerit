# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Deferred real engine packets cannot cross historical draft admissions."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from emerit import i18n, rare_circuits
from emerit.app.rare_circuit_qt import RareCircuitController
from tests.test_d319_history_route_admission import _seed
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import owner as owner

_APP = None


class _DelayedViews:
    """Defer only delivery; every compute still runs the real synthetic engine."""

    def __init__(self):
        self.pending = []

    def _request_view(self, name, compute, receive):
        self.pending.append((name, compute, receive))

    def finish(self, index=0):
        _name, compute, receive = self.pending.pop(index)
        packet = compute()
        receive(packet)
        return packet


class _Sheet(QWidget):
    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.main = _DelayedViews()
        self.follow_current = False
        self.followed = (1, "Target")
        self._document_navigation = 1
        self._facet = "todo"
        self.fleet_selector = SimpleNamespace(receive=lambda *_args, **_kwargs: None)
        self.controller = RareCircuitController(self)
        layout = QVBoxLayout(self)
        layout.addWidget(self.controller.panel)

    def facet(self):
        return self._facet

    def _physical_target(self):
        return self.followed

    def _view(self, name):
        return "history-controller:" + name


@pytest.fixture
def native(owner, monkeypatch):
    global _APP
    engine, _settings, _requests = _prepare(owner)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    _APP = QApplication.instance() or QApplication([])
    assert _APP.platformName() == "offscreen"
    _APP.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    sheet = _Sheet(engine)
    sheet.resize(944, 800)
    sheet.show()
    _APP.processEvents()
    calls = []
    original = engine.rare_circuit_plan

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", counted)
    sheet.controller.sync()
    assert len(sheet.main.pending) == 1
    automatic = sheet.main.finish()
    assert automatic["plan"]["proposals"] and sheet.controller._shown is not None
    yield sheet, sheet.controller, engine, calls
    sheet.close()
    _APP.processEvents()
    sheet.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()
    assert not shiboken6.isValid(sheet)


def test_preparing_is_idempotent_and_discard_restores_the_automatic_reading(native):
    sheet, controller, engine, calls = native
    automatic = controller._shown
    original_packet = rare_circuits._typed_fact_key(automatic.packet)
    original_cache = tuple((key, id(value)) for key, value in controller._cache.items())
    source = engine.rare_circuit_context_stamp
    controller.panel.fold.setChecked(True)
    _APP.processEvents()
    reading = controller.panel.reading()
    assert reading[0]
    seed = _seed()
    controller.prepare_history(seed)
    revision = controller._history_revision
    assert len(sheet.main.pending) == 1 and controller._history_seed == seed
    controller.prepare_history(seed)
    assert len(sheet.main.pending) == 1 and controller._history_revision == revision
    result = sheet.main.finish()
    assert result["history_revision"] == revision and controller._history_shown is not None
    assert controller.panel._history_mode and controller._shown is automatic
    assert rare_circuits._typed_fact_key(automatic.packet) == original_packet
    assert tuple((key, id(value)) for key, value in controller._cache.items()) == original_cache
    before = len(calls)
    controller.prepare_history(seed)
    controller.discard_history(revision - 1)
    assert controller._history_seed == seed and controller._history_revision == revision
    assert len(calls) == before and sheet.main.pending == []
    controller.discard_history(revision)
    _APP.processEvents()
    assert controller._history_seed is None and controller._shown is automatic
    assert not controller.panel._history_mode and controller.panel.reading() == reading
    assert len(calls) == before and sheet.main.pending == []
    assert engine.rare_circuit_context_stamp == source
    assert rare_circuits._typed_fact_key(automatic.packet) == original_packet


def test_a_b_a_replacement_refuses_the_first_a_and_late_b_packets(native):
    sheet, controller, _engine, _calls = native
    first = _seed()
    second = replace(first, basket_id="another-source-basket", purchase_event_ids=(1003,), sale_event_ids=(1004,))
    controller.prepare_history(first)
    old_revision = controller._history_revision
    _name, compute_old, receive_old = sheet.main.pending.pop()
    old_packet = compute_old()
    assert old_packet["history_revision"] == old_revision
    controller.prepare_history(second)
    controller.prepare_history(first)
    current_revision = controller._history_revision
    assert current_revision > old_revision and len(sheet.main.pending) == 2
    receive_old(old_packet)
    assert controller._history_seed == first and controller._history_shown is None
    fresh_packet = sheet.main.finish(-1)
    admitted = controller._history_shown
    assert admitted is not None and fresh_packet["history_revision"] == current_revision
    assert admitted.packet["history_draft"]["seed"] == first.packet()
    sheet.main.finish()
    assert controller._history_shown is admitted and controller._history_revision == current_revision
    controller.discard_history(old_revision)
    assert controller._history_seed == first and controller._history_shown is admitted


@pytest.mark.parametrize("change", ["navigation", "ship_source"])
def test_owner_change_before_sync_rejects_an_already_computed_history_callback(native, change):
    sheet, controller, engine, _calls = native
    seed = _seed()
    controller.prepare_history(seed)
    _name, compute, receive = sheet.main.pending.pop()
    packet = compute()
    assert packet["history_draft"]["seed"] == seed.packet()
    if change == "navigation":
        sheet._document_navigation += 1
    else:
        current = packet["fleet"]["selected"]["selection_key"]
        engine.select_estimate_ship(tuple(current))
    receive(packet)
    assert controller._history_seed == seed and controller._history_shown is None
    controller.sync()
    assert sheet.main.pending
    while sheet.main.pending:
        sheet.main.finish()
    admitted = controller._history_shown
    assert admitted is not None and admitted.packet["history_draft"]["seed"] == seed.packet()
    assert admitted.packet["context_stamp"] == engine.rare_circuit_context_stamp
    assert controller._history_capture[1] == sheet._document_navigation


@pytest.mark.parametrize("field", ["history_revision", "semantic_key", "source_mode", "seed"])
def test_real_packet_with_mismatching_result_identity_cannot_claim_the_draft(native, field):
    sheet, controller, _engine, _calls = native
    seed = _seed()
    controller.prepare_history(seed)
    _name, compute, receive = sheet.main.pending.pop()
    packet = compute()
    conflicting = deepcopy(packet)
    if field == "history_revision":
        conflicting[field] += 1
    elif field == "semantic_key":
        conflicting[field] = ("different-source-content",)
    elif field == "source_mode":
        conflicting[field] = "role"
    else:
        conflicting["history_draft"]["seed"]["origin_key"] = (3, 12)
    receive(conflicting)
    assert controller._history_shown is None and controller._history_pending is not None
    receive(packet)
    assert controller._history_shown is not None and controller._history_pending is None
    assert controller._history_shown.packet["history_draft"]["seed"] == seed.packet()


def test_compatible_return_keeps_the_history_reading_without_a_new_calculation(native):
    sheet, controller, _engine, calls = native
    controller.prepare_history(_seed())
    sheet.main.finish()
    controller.panel.fold.setChecked(True)
    _APP.processEvents()
    bar = controller.panel.details_scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    reading = controller.panel.reading()
    assert reading[0]
    retained = controller._history_shown
    before = rare_circuits._typed_fact_key(retained.packet)
    sheet.followed = (2, "Origin")
    sheet._document_navigation += 1
    controller.sync()
    while sheet.main.pending:
        sheet.main.finish()
    assert not controller.panel._history_mode
    count = len(calls)
    sheet.followed = (1, "Target")
    sheet._document_navigation += 1
    controller.sync()
    _APP.processEvents()
    assert controller.panel._history_mode and controller._history_shown is retained
    assert controller.panel.reading() == reading
    assert sheet.main.pending == [] and len(calls) == count
    assert rare_circuits._typed_fact_key(retained.packet) == before


def test_replaced_automatic_details_are_hidden_before_deferred_destruction(native):
    sheet, controller, _engine, _calls = native
    controller.panel.fold.setChecked(True)
    _APP.processEvents()
    column = controller.panel.details_column
    retired = [column.itemAt(index).widget() for index in range(column.count())]
    assert retired and all(widget is not None and widget.isVisible() for widget in retired)
    controller.prepare_history(_seed())
    sheet.main.finish()
    controller.panel.fold.setChecked(True)
    assert controller.panel.details_scroll.isVisible()
    # No processEvents/DeferredDelete can hide or destroy the retired holders for us.
    assert all(shiboken6.isValid(widget) and not widget.isVisible() for widget in retired)
    assert any(column.itemAt(index).widget().isVisible() for index in range(column.count()))
