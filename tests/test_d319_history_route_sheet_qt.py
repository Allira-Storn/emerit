# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A readable historical basket does not by itself admit creating a new route."""

from copy import deepcopy

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from tests.test_rare_basket_history_native_qt import forbid_reads, settle
from tests.test_rare_basket_history_native_qt import native as native


def capture(panel):
    return (
        panel._local_basket_scope,
        panel._local_basket_epoch,
        panel._document_navigation,
        panel._local_basket_combo,
        panel._local_basket_toggle,
        id(panel._local_activity_data),
    )


def test_current_creation_extracts_only_the_selected_historical_seed_in_ram(native, monkeypatch):
    _app, engine, main, panel, _packets, _requests = native
    before = deepcopy(panel._local_activity_data)
    admission = panel._history_route_seed()
    assert admission.admitted and panel._history_route_action_current(capture(panel))
    calls = []
    monkeypatch.setattr(panel.rare_circuit, "prepare_history", calls.append)
    with forbid_reads(monkeypatch, engine):
        QTest.mouseClick(panel._local_basket_prepare, Qt.MouseButton.LeftButton)
        settle()
    assert calls == [admission.seed]
    assert panel._local_activity_data == before
    assert calls[0].basket_id == panel._local_basket_id
    assert main.tabs.currentWidget() is panel


@pytest.mark.parametrize("change", ["revision", "commands", "stale", "cache_absent"])
def test_readable_history_cannot_create_a_route_without_current_creation_evidence(native, monkeypatch, change):
    _app, engine, main, panel, _packets, _requests = native
    captured = capture(panel)
    assert panel._local_basket_actions_current(captured)
    assert panel._history_route_action_current(captured)
    calls = []
    monkeypatch.setattr(panel.rare_circuit, "prepare_history", calls.append)
    if change == "revision":
        main.sheet_cache.invalidate(panel.guide_address, sections=("guide",))
        assert panel._cache_guide_source_revision != main.sheet_cache.source_revision(panel.guide_address, "guide")
    elif change == "commands":
        monkeypatch.setattr(panel, "_cache_commands_current", False)
    elif change == "stale":
        monkeypatch.setattr(panel, "_guide_stale", True)
    else:
        monkeypatch.setattr(main, "sheet_cache", None)
    assert panel._local_basket_actions_current(captured)
    with forbid_reads(monkeypatch, engine):
        assert not panel._history_route_action_current(captured)
        QTest.mouseClick(panel._local_basket_prepare, Qt.MouseButton.LeftButton)
        settle()
    assert calls == []
    assert panel._local_basket_combo is captured[3] and panel._local_basket_toggle is captured[4]


def test_a_retired_creation_button_cannot_reuse_the_new_selected_basket(native, monkeypatch):
    _app, engine, _main, panel, _packets, _requests = native
    old = panel._local_basket_prepare
    calls = []
    monkeypatch.setattr(panel.rare_circuit, "prepare_history", calls.append)
    old_id = panel._local_basket_id
    combo = panel._local_basket_combo
    other = next(index for index in range(combo.count()) if combo.itemData(index) != old_id)
    combo.activated.emit(other)
    assert panel._local_basket_id != old_id and panel._local_basket_prepare is not old
    assert not old.isEnabled()
    with forbid_reads(monkeypatch, engine):
        old.clicked.emit()
        settle()
    assert calls == []
