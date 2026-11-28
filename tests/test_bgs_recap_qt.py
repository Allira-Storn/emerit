# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Exercise the dedicated recap through the canonical synthetic journal path."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from emerit import contribution, i18n
from emerit.app import navigation
from emerit.config import Settings
from tests.test_contribution import NOW, VALE, _prepare

pytest.importorskip("PySide6")


@pytest.fixture
def window(settings: Settings):
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(VALE)
    main = MainWindow(engine, settings)
    main.timer.stop()
    try:
        yield main
    finally:
        if main.squad_page.share_dialog:
            main.squad_page.share_dialog.reject()
        engine.unsubscribe(main.listener)
        main.close()
        engine.stop()
        app.processEvents()
        i18n.install("fr")


def test_received_snapshot_switches_to_bgs_without_a_reader(window: Any, monkeypatch: pytest.MonkeyPatch):
    squad = window.squad_page
    window.show_recap()
    squad.refresh(force=True)
    received = squad.data
    assert received is not None
    report_lang = squad.personal_reports["bgs"]["report_lang"]
    with monkeypatch.context() as guard:
        guard.setattr(window.engine, "_read", lambda: pytest.fail("no SQL on a compatible tab switch"))
        guard.setattr(window.engine, "recap", lambda *_a, **_k: pytest.fail("reuse the received snapshot"))
        guard.setattr(window.engine, "channel_lang", lambda *_a: pytest.fail("use the received report language"))
        window.show_recap("bgs")
        assert squad.current_tab() == "bgs" and squad.bgs.snapshot is received
        assert squad.bgs.all_factions.table.columnCount() == 5
        assert squad.bgs.all_factions.table.rowCount() > 0
        squad.bgs.report_button.click()
        assert "BGS" in squad.bgs.all_factions.report.toPlainText()
        assert squad.bgs.report_lang is report_lang
        squad.show_tab("merits")
        squad.show_tab("bgs")
    assert squad.bgs.heading.text() == "Bilan BGS"
    assert squad.bgs.all_factions.faction_box.currentData() is None
    assert "effet sur l'influence" in squad.bgs.all_factions.limits.text()
    assert squad.bgs.all_factions._contexts  # The followed faction context remains available on demand.


def test_bgs_period_is_shared_and_only_one_business_read_is_requested(window: Any, monkeypatch: pytest.MonkeyPatch):
    squad = window.squad_page
    window.show_recap("bgs")
    count = []
    original = contribution.load_recap

    def counted(*args, **kwargs):
        count.append(kwargs["period"])
        return original(*args, **kwargs)

    monkeypatch.setattr(contribution, "load_recap", counted)
    squad.bgs.period_box.setCurrentIndex(squad.bgs.period_box.findData("yesterday"))
    assert count == ["yesterday"]
    assert squad.period() == squad.bgs.period_box.currentData() == "yesterday"
    assert window.engine.ui_state("squad_period") == "yesterday"
    assert squad.bgs.snapshot["period"] == "yesterday"
    assert squad.sessions.period == "all"
    assert squad.bgs.period_box.itemText(squad.bgs.period_box.findData("tick")) == "ce cycle Powerplay"


def test_bgs_report_opens_the_existing_manual_personal_preview(window: Any, monkeypatch: pytest.MonkeyPatch):
    from emerit.app.strategy_qt import ReportPreview

    window.show_recap("bgs")
    squad = window.squad_page
    monkeypatch.setattr(window.engine, "share_send", lambda *_a, **_k: pytest.fail("preview is not sending"))
    squad.bgs.share_button.click()
    dialog = squad.share_dialog
    assert isinstance(dialog, ReportPreview) and dialog.kind == "activity_bgs"
    assert dialog.choice() == (squad.period(), "all", "bgs")
    assert "BGS" in dialog.payload["embeds"][0]["title"]
    assert dialog.period_box.currentText() == "ce cycle Powerplay"
    dialog.period_box.setCurrentIndex(dialog.period_box.findData("24h"))
    assert dialog.choice() == ("24h", "all", "bgs") and squad.period() == "tick"
    assert squad.bgs.period_box.currentData() == "tick"
    dialog.part_box.setCurrentIndex(dialog.part_box.findData("powerplay"))
    assert dialog.period_box.itemText(dialog.period_box.findData("tick")) == "depuis le tick"


def test_bgs_navigation_restores_its_tab_row_and_scroll(window: Any):
    squad = window.squad_page
    window.show_recap("bgs")
    table = squad.bgs.all_factions.table
    assert table.rowCount() > 0
    known = next(row for row in range(table.rowCount()) if table.row_system(row) is not None)
    table.selectRow(known)
    saved = squad.location()
    assert saved.page == "bgs" and saved.address is not None
    squad.show_tab("merits")
    squad.restore(saved)
    assert squad.current_tab() == "bgs"
    assert table.row_system(table.currentRow())[0] == saved.address
    text, tip = navigation.back_text(saved, "Bilan")
    assert "Factions (BGS)" in text and "Factions (BGS)" in tip


def test_bgs_receives_pending_recap_updates_without_the_minute_timer(window: Any, monkeypatch: pytest.MonkeyPatch):
    window.show_recap("bgs")
    calls = []
    monkeypatch.setattr(window.squad_page, "refresh", lambda **kw: calls.append(kw))
    window.pending = {"recap"}
    window.flush_pending()
    assert calls == [{"force": True}]


def test_late_period_and_error_do_not_replace_the_current_bgs_snapshot(window: Any):
    squad = window.squad_page
    window.show_recap("bgs")
    received = squad.bgs.snapshot
    squad.apply({"period": "7d", "activity": {"start": "invalid"}})
    assert squad.bgs.snapshot is received
    squad.bgs.begin_refresh()
    squad.apply(RuntimeError("synthetic unavailable"))
    assert "synthetic unavailable" in squad.bgs.status.text()
    assert not squad.bgs.share_button.isEnabled() and not squad.bgs.report_button.isEnabled()
    assert squad.bgs.all_factions.report.toPlainText() == ""
    squad.apply(window.engine.recap_for_ui(squad.period()))
    assert squad.bgs.share_button.isEnabled()


def test_changed_period_erases_previous_content_until_its_result_is_received(
    window: Any, monkeypatch: pytest.MonkeyPatch
):
    squad = window.squad_page
    window.show_recap("bgs")
    assert squad.bgs.all_factions.table.rowCount() > 0
    squad.bgs.report_button.click()
    assert squad.bgs.all_factions.report.toPlainText()
    pending = []
    original = window._request_view

    def defer(name, compute, apply):
        if name == "squad":
            pending.append((compute, apply))
        else:
            original(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", defer)
    squad.set_period("yesterday")
    assert len(pending) == 1 and squad.bgs.all_factions.table.rowCount() == 0
    assert squad.data is None and squad.table.rowCount() == 0 and squad.card_merits.isHidden()
    assert not squad.personal_reports and not squad.report.toPlainText()
    assert all(label.text() == "" for label in squad.bgs.all_factions.summary)
    assert "hier" in squad.bgs.heading.text() and squad.bgs.all_factions.report.toPlainText() == ""
    assert not squad.bgs.share_button.isEnabled()

    def unavailable_b(*_args, **_kwargs):
        raise RuntimeError("synthetic B unavailable")

    with monkeypatch.context() as failure:
        failure.setattr(window.engine, "recap_for_ui", unavailable_b)
        pending[0][1](pending[0][0]())
    assert "hier" in squad.bgs.status.text() and squad.bgs.all_factions.table.rowCount() == 0
    assert squad.bgs.snapshot is None
    assert squad.card_merits.isHidden() and not squad.personal_reports and squad.data is None
    pending[0][1](pending[0][0]())
    assert squad.bgs.snapshot["period"] == "yesterday" and squad.bgs.share_button.isEnabled()
    assert squad.data["period"] == "yesterday" and not squad.card_merits.isHidden()


@pytest.mark.parametrize("return_to_initial_period", (False, True))
def test_old_successes_and_failures_cannot_replace_a_newer_period_request(
    window: Any, monkeypatch: pytest.MonkeyPatch, return_to_initial_period: bool
):
    squad = window.squad_page
    window.show_recap("bgs")
    pending = []
    original = window._request_view

    def defer(name, compute, apply):
        if name == "squad":
            pending.append((compute, apply))
        else:
            original(name, compute, apply)

    monkeypatch.setattr(window, "_request_view", defer)
    squad.refresh(force=True)
    squad.set_period("yesterday")
    if return_to_initial_period:
        squad.set_period("tick")
    assert squad.bgs.snapshot is None
    pending[0][1](pending[0][0]())
    assert squad.bgs.snapshot is None
    current = pending[-1][0]()
    pending[-1][1](current)
    admitted = squad.bgs.snapshot
    assert current[2] == window.engine.recap_generation()
    assert admitted is current[3]["activity"] and admitted["period"] == squad.period()

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("obsolete A failure")

    with monkeypatch.context() as failure:
        failure.setattr(window.engine, "recap_for_ui", unavailable)
        pending[0][1](pending[0][0]())
    assert squad.bgs.snapshot is admitted and "obsolete" not in squad.bgs.status.text()


def test_no_followed_faction_and_no_recorded_work_have_distinct_states(window: Any):
    squad = window.squad_page
    window.show_recap("bgs")
    empty = deepcopy(squad.data)
    for group in empty["groups"]:
        group["systems"] = []
    for key in empty["totals"]["faction"]:
        empty["totals"]["faction"][key] = 0
    squad.bgs.receive(empty, squad.report_at, squad.report_lang)
    squad.bgs.show_received()
    assert "Aucune action relevée" in squad.bgs.status.text()
    assert squad.bgs.share_button.isEnabled() and squad.bgs.settings_button.isHidden()
    empty["faction"] = None
    squad.bgs.receive(empty, squad.report_at, squad.report_lang)
    squad.bgs.show_received()
    assert "Aucune faction suivie" in squad.bgs.status.text()
    assert not squad.bgs.share_button.isEnabled() and not squad.bgs.settings_button.isHidden()


def test_a_period_changed_while_sessions_is_visible_is_received_when_bgs_opens(window: Any):
    squad = window.squad_page
    window.show_recap("merits")
    squad.refresh(force=True)
    assert squad.data["period"] == "tick"
    window.show_recap("sessions")
    sessions_period = squad.sessions.period
    sessions_ticket = squad.sessions._ticket
    squad.set_period("yesterday")
    assert squad.stale and squad.sessions.period == sessions_period
    assert squad.data is None and not squad.personal_reports and squad.sessions._ticket == sessions_ticket
    window.show_recap("bgs")
    assert squad.bgs.snapshot["period"] == "yesterday"
    assert squad.bgs.period_box.currentData() == squad.period() == "yesterday"
    assert squad.sessions.period == sessions_period
