"""Pagination and a pending system-sheet preload keep independent owners."""

from __future__ import annotations

import pytest

from emerit.candidates import Candidate
from tests.test_destinations import _publish_synthetic_ranking
from tests.test_sheet_powerplay_preload import _click_powerplay, _stabilize_bgs, _start_and_wait
from tests.test_sheet_powerplay_preload import cold_sheet as cold_sheet
from tests.test_sheet_powerplay_preload import tracking_seed as tracking_seed
from tests.test_strategy_document_context_qt import frozen_business_clocks as frozen_business_clocks
from tests.test_tracking import LHS


@pytest.mark.parametrize("order", ("sheet-first", "page-first", "close-before-replies"))
def test_page_and_preload_responses_remain_independent(cold_sheet, monkeypatch, order):
    app, engine, main, owner, held, _events = cold_sheet
    rows = [
        Candidate(
            system_address=40000 + index,
            system_name=f"Synthetic interaction {index:03d}",
            status="recommandable",
            distance_ly=10.0,
            merits_per_hour_est=float(index),
        )
        for index in range(60)
    ]
    assert engine.flush_writes(10)
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    main.refresh_candidates()
    main.refresh_candidates_table(force=True)
    first = [row["system_address"] for row in main.visible_rows]
    assert len(first) == 25 and main.page_index == 0
    main.candidates_table.selectRow(0)
    copies = []
    monkeypatch.setattr(main, "_copy_name", lambda name: copies.append(name))

    _stabilize_bgs(owner)
    _start_and_wait(cold_sheet)
    power_name = owner._view("here_powerplay")
    assert held.names() == [power_name]
    _click_powerplay(owner)
    assert held.names() == [power_name]
    main.tabs.setCurrentWidget(main.candidates_page)
    main.refresh_candidates_table(force=True)
    first = [row["system_address"] for row in main.visible_rows]
    assert len(first) == 25 and main.page_index == 0
    main.candidates_table.selectRow(0)
    assert main._selected_candidate()["system_address"] == first[0]

    requests = []
    original_request = main._request_view

    def capture_table(name, compute, apply):
        if name == "table":
            requests.append((compute, apply))
        else:
            original_request(name, compute, apply)

    monkeypatch.setattr(main, "_request_view", capture_table)
    main.set_candidate_page(1)
    assert len(requests) == 1 and main._page_pending_previous == 0
    main.copy_selected_candidate()
    assert copies == []
    assert owner._powerplay_pending == LHS
    _, power_compute, power_receive = held.waiting.pop(0)
    page_compute, page_receive = requests.pop(0)
    page_result = page_compute()
    power_result = power_compute()

    if order == "close-before-replies":
        main.stop_views()
        main.quitting = True
        assert main.close()
        assert owner._powerplay_stopping and owner._powerplay_pending is None
        old_details = dict(owner._powerplay_details)
        page_receive(page_result)
        power_receive(power_result)
        assert owner._powerplay_details == old_details and owner._powerplay_pending is None
        assert [row["system_address"] for row in main.visible_rows] == first
        assert main.page_index == 1 and not main.isVisible()
        return
    elif order == "sheet-first":
        power_receive(power_result)
        assert main._page_pending_previous == 0 and main.visible_rows
        page_receive(page_result)
    else:
        page_receive(page_result)
        power_receive(power_result)

    second = [row["system_address"] for row in main.visible_rows]
    assert main.page_index == 1 and len(second) == 25 and not (set(first) & set(second))
    assert main._page_pending_previous is None and main.candidates_table.isEnabled()
    main.candidates_table.selectRow(0)
    main.copy_selected_candidate()
    assert copies == [main.visible_rows[0]["system_name"]]
    assert owner.guide_address == LHS
    assert owner._powerplay_pending is None and LHS in owner._powerplay_details
    assert owner.facet() == "powerplay"
    app.processEvents()
