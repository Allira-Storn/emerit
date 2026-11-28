# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Exercise global BGS discovery and scope-safe sharing through real Qt controls."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from emerit import bgs_factions, i18n
from tests.test_bgs_missions_qt import window as mission_window


@pytest.fixture(params=("fr", "en"))
def language(request):
    i18n.install(request.param)
    yield request.param
    i18n.install("fr")


@pytest.fixture
def window(settings, conn, language):
    yield from mission_window.__wrapped__(settings, conn, language)


def _view(window: Any):
    window.show_recap("bgs")
    return window.squad_page.bgs.all_factions


def _text(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def test_bgs_is_discoverable_without_merits_squadron_or_a_followed_faction(window: Any) -> None:
    window.engine.set_strategy_faction("")
    window.engine.flush_writes()
    window.show_recap("merits")
    squad = window.squad_page
    squad.refresh(force=True)
    assert squad.data["faction"] is None
    assert squad.data["totals"]["total_merits"] == 0
    assert not squad.card_faction.isHidden() and squad.card_faction.isEnabled()
    assert "3" in squad.card_faction.value.text()
    assert "BGS" in squad.card_faction.title.text()
    assert squad.mission_discovery.isHidden()  # The global card replaces the redundant callout.
    assert all(name in _text(squad.report_data) for name in ("A Corp", "B Corp", "Followed Guild"))
    assert "BGS" in squad.report.toPlainText()
    squad.card_faction.clicked.emit("faction")
    assert squad.current_tab() == "bgs" and squad.bgs.mode_box.currentData() == "all"
    assert squad.bgs.all_factions.snapshot is squad.bgs_data
    assert len(squad.bgs.all_factions._rows) > 0
    assert squad.bgs.all_factions.faction_box.currentData() is None


def test_local_faction_filter_and_frozen_report_use_only_received_data(window: Any, monkeypatch) -> None:
    from emerit.app.strategy_qt import SharePreview

    view = _view(window)
    squad = window.squad_page
    original_report = copy.deepcopy(squad.report_data)
    original_faction = squad.data["faction"]
    with monkeypatch.context() as guard:
        for name in ("_read", "webhooks", "channel_lang", "commander_name", "activity", "activity_payload", "recap"):
            guard.setattr(
                window.engine, name, lambda *_a, **_k: pytest.fail("received local gestures must not acquire")
            )
        view.faction_box.setCurrentIndex(view.faction_box.findData("acorp"))
        assert view.selected_faction == "acorp"
        assert {row["faction_key"] for row in view._rows.values()} == {"acorp"}
        assert view._scope_count == 2
        view.details_button.click()
        assert view.detail_table.rowCount() == 2
        assert len({view.detail_table.row_key(r) for r in range(2)}) == 2
        view.back_button.click()
        assert view.pages.currentWidget() is view.splitter
        view.share_faction_button.click()
        preview = squad.share_dialog
        assert type(preview) is SharePreview and preview.kind == "activity_bgs"
        assert "A Corp" in preview.scope.text()
        assert "A Corp" in _text(preview.payload) and "B Corp" not in _text(preview.payload)
        received = copy.deepcopy(preview.payload)
        view.faction_box.setCurrentIndex(view.faction_box.findData("bcorp"))
        assert preview.payload == received
        assert squad.report_data == original_report and squad.data["faction"] == original_faction
        window.engine.forget_recap()
        squad.check_generation()
        assert view.snapshot is None
        view.share_faction()
        assert squad.share_dialog is preview and preview.payload == received
        preview.copy()
        assert preview.payload is None and not preview.copy_button.isEnabled()
        preview.reject()


def test_action_details_count_events_in_the_filter_not_selected_system_rows(window: Any) -> None:
    view = _view(window)
    snapshot = view.snapshot
    assert view._scope_count == bgs_factions.action_count(snapshot) == 3
    paired = [r for r in range(view.table.rowCount()) if view.table.row_system(r) and view.table.row_system(r)[0] == 11]
    assert len(paired) >= 2
    first_count = view.details_button.text()
    view.table.selectRow(paired[0])
    first_key = view.table.row_key(view.table.currentRow())
    view.table.selectRow(paired[1])
    second_key = view.table.row_key(view.table.currentRow())
    assert first_key != second_key and view.details_button.text() == first_count
    view.details_button.click()
    assert view.detail_table.rowCount() == 3
    assert all(view.detail_table.row_system(r) is None for r in range(view.detail_table.rowCount()))
    view.back_button.click()
    assert view.table.row_key(view.table.currentRow()) == second_key
    view.unattributed_button.click()
    assert view.detail_table.rowCount() == bgs_factions.action_count(snapshot, unattributed=True) == 2
    view.back_button.click()
    assert view.table.row_key(view.table.currentRow()) == second_key


def test_selecting_a_faction_system_pair_does_not_navigate_and_restores_its_key(window: Any, monkeypatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    view = _view(window)
    rows = [r for r in range(view.table.rowCount()) if view.table.row_system(r) and view.table.row_system(r)[0] == 11]
    assert len(rows) >= 2
    calls = []
    monkeypatch.setattr(window, "open_system", lambda *a, **k: calls.append((a, k)))
    point = view.table.visualItemRect(view.table.item(rows[-1], 0)).center()
    QTest.mouseClick(view.table.viewport(), Qt.MouseButton.LeftButton, pos=point)
    assert calls == [] and view.table.currentRow() == rows[-1]
    saved = window.squad_page.location()
    assert saved.address == 11 and saved.row == view.table.row_key(rows[-1])
    view.open_system_button.click()
    assert calls and calls[0][0][0] == 11
    view.table.selectRow(rows[0])
    view.restore(saved)
    assert view.table.row_key(view.table.currentRow()) == saved.row


def test_followed_context_is_explicit_and_cleared_when_selection_changes(window: Any) -> None:
    view = _view(window)
    row = next(
        r for r in range(view.table.rowCount()) if view._rows[view.table.row_key(r)]["faction_key"] == "followedguild"
    )
    view.table.selectRow(row)
    assert not view.context_button.isHidden()
    view.context_button.click()
    assert not view.context.isHidden() and "Followed Guild" in view.context.text()
    other = next(
        r for r in range(view.table.rowCount()) if view._rows[view.table.row_key(r)]["faction_key"] != "followedguild"
    )
    view.table.selectRow(other)
    assert view.context_button.isHidden() and view.context.isHidden() and view.context.text() == ""


@pytest.mark.parametrize("configured", [None, 0, "yes"])
def test_ambiguous_received_report_configuration_cannot_open_a_new_faction_report(window: Any, configured) -> None:
    squad = window.squad_page
    window.show_recap("merits")
    received = copy.deepcopy(window.engine.recap_for_ui(squad.period()))
    received["personal_reports"]["bgs"]["configured"] = configured
    squad.apply(received)
    assert squad.bgs_data is None
    assert squad.bgs.all_factions.snapshot is None
    assert not squad.card_faction.isEnabled()
    assert squad.report.toPlainText() == ""


def test_global_report_receives_its_language_date_and_generation_together(window: Any, monkeypatch) -> None:
    window.show_recap("merits")
    squad = window.squad_page
    squad.share("bgs")
    preview = squad.share_dialog
    assert preview.payload is not None and "BGS" in _text(preview.payload)
    window.engine.set_webhook("activity_bgs", "https://discord.com/api/webhooks/1004/Synthetic_BGS")
    window.engine.flush_writes()
    window.engine.set_webhook_language("activity_bgs", "en")
    window.engine.flush_writes()
    preview.recompute()
    assert preview.payload is not None and preview.lang.code == "en"
    assert "A Corp" in preview.preview.toPlainText()
    current = copy.deepcopy(preview.payload)
    period, scope, part = preview.choice()
    envelope = window.engine.recap_part_report(period, part, scope)
    preview.apply_report(
        (preview.ticket - 1, period, scope, part, window.engine.recap_generation(), RuntimeError("obsolete"))
    )
    assert preview.payload == current
    generation = window.engine.recap_generation()
    window.engine.forget_recap()
    preview.apply_report((preview.ticket, period, scope, part, generation, envelope))
    assert preview.payload is None and not preview.copy_button.isEnabled() and not preview.send_button.isEnabled()
    preview.reject()


@pytest.mark.parametrize("mismatch", ("date", "language", "mission_language", "snapshot", "start", "end"))
def test_current_recap_refuses_incompatible_companions(window: Any, mismatch: str) -> None:
    window.show_recap("merits")
    squad = window.squad_page
    received = copy.deepcopy(window.engine.recap_for_ui(squad.period()))
    companion = received["bgs_factions"]
    if mismatch == "date":
        companion["computed_at"] = "2026-10-25T11:59:00+00:00"
    elif mismatch == "language":
        companion["report_lang"] = i18n.lang(
            "en" if received["personal_reports"]["bgs"]["report_lang"].code == "fr" else "fr"
        )
    elif mismatch == "mission_language":
        received["mission_factions"]["report_lang"] = None
    elif mismatch == "snapshot":
        companion["identity"]["snapshot_id"] += 1
    else:
        companion["facts"][mismatch] = "2026-10-25T11:59:00+00:00"
    squad.apply(received)
    assert squad.bgs_data is None and squad.bgs.all_factions.snapshot is None
    assert squad.report.toPlainText() == "" and not squad.card_faction.isEnabled()
