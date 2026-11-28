# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Task selection and explicit banner arrival consume only their own received facts."""

from __future__ import annotations

import copy

import pytest

from tests import test_collection_job_detail as cases
from tests import test_collection_jobs_qt as table_cases

jobs_ui = table_cases.jobs_ui
ui = table_cases.ui


@pytest.fixture
def detail_ui(jobs_ui, monkeypatch):
    from emerit.app import collection_jobs_qt

    host, app = jobs_ui
    host.selected[0] = cases.language("fr")
    host.feed()
    host.navigation.clear()

    def navigate():
        host.navigation.append("collection")
        host._request_collection_activity()

    monkeypatch.setattr(host, "show_collection", navigate, raising=False)
    return host, collection_jobs_qt, app


def apply_jobs(host, values, *, failed=False):
    from emerit.app.collection_health_qt import CollectionResult

    result = CollectionResult(
        host._collection_context(),
        host._collection_view_token,
        cases.NOW,
        {
            "jobs": values,
            "at": "2026-10-27T12:00:00Z",
            "status": {"journal_events": 0, "systems_with_powerplay": 0, "mined_sales_with_merits": 0},
        },
        "RAW_LOG",
        failed,
    )
    host._apply_activity(result)
    return result


def choose(host, key):
    host.jobs_table.selectRow(table_cases.key_row(host.jobs_table, key))


def labels(host):
    panel = host.collection_job_detail
    return {
        "name": panel.name.text(),
        "description": panel.description.text(),
        "fields": [[label.text(), value.text()] for label, value in panel.facts],
        "summary_label": panel.summary_label.text(),
        "summary": panel.summary.text(),
        "note": panel.note.text(),
        "empty": panel.empty.text(),
    }


def expected_labels(code, name):
    document = cases.expected(code, name)
    document.pop("title")
    return document


def feed_route(host, name="rescan"):
    stamp = host._capture_collection_health()
    health = {
        "jobs": [cases.job("candidates"), cases.job("rescan")],
        "jobs_enabled": True,
        "writer_stopped": False,
    }
    host._receive_collection_health(health, stamp)
    return host._collection_job_routes(stamp)[name]


@pytest.mark.parametrize("code", ["fr", "en"])
def test_selected_detail_is_the_complete_captured_document_and_plain_text(detail_ui, code):
    from PySide6.QtCore import Qt

    host, _, app = detail_ui
    host.selected[0] = cases.language(code)
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    choose(host, "rescan")
    app.processEvents()
    assert labels(host) == expected_labels(code, "rescan")
    assert host.collection_job_detail.summary.textFormat() == Qt.TextFormat.PlainText
    assert host.collection_job_detail.summary.wordWrap()
    assert host.forbidden_calls == []


def test_selection_uses_detached_raw_jobs_and_not_mutated_input_or_displayed_cells(detail_ui):
    host, _, _ = detail_ui
    values = [cases.job(), cases.job("rescan")]
    apply_jobs(host, values)
    values[1]["last_summary"] = "LATE_MUTATION"
    row = table_cases.key_row(host.jobs_table, "rescan")
    host.jobs_table.item(row, 4).setText("CELL_IS_NOT_THE_FACT")
    choose(host, "rescan")
    assert labels(host) == expected_labels("fr", "rescan")


@pytest.mark.parametrize("change", ["permutation", "missing", "duplicate"])
def test_apply_reconciles_the_detail_after_blocked_selection_signals(detail_ui, change):
    host, _, _ = detail_ui
    values = [cases.job(), cases.job("rescan")]
    apply_jobs(host, values)
    choose(host, "rescan")
    if change == "permutation":
        values.reverse()
        values[0]["last_summary"] = "UPDATED_RAW_RESCAN"
    elif change == "missing":
        values.pop()
    else:
        values.append(copy.deepcopy(values[1]))
    apply_jobs(host, values)
    if change == "permutation":
        document = expected_labels("fr", "rescan")
        document["summary"] = "UPDATED_RAW_RESCAN"
        assert labels(host) == document
        assert table_cases.selected(host.jobs_table) == ["rescan"]
    else:
        assert table_cases.selected(host.jobs_table) == []
        assert host.collection_job_detail.name.text() == ""
        assert host.collection_job_detail.empty.text() == "Sélectionne une tâche pour voir son détail."


@pytest.mark.parametrize("failure", [False, True])
def test_own_painted_document_remains_usable_while_a_new_worker_is_pending_or_fails(detail_ui, failure):
    host, _, _ = detail_ui
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    host._request_collection_activity()
    if failure:
        apply_jobs(host, [], failed=True)
    choose(host, "rescan")
    assert labels(host) == expected_labels("fr", "rescan")


def test_detail_selection_does_not_acquire_health_dashboard_clock_files_or_sql(detail_ui, monkeypatch):
    import builtins
    import io
    import sqlite3

    host, _, _ = detail_ui
    apply_jobs(host, [cases.job(), cases.job("rescan")])

    def forbidden(*args, **kwargs):
        raise AssertionError("The detail selection is a RAM-only projection")

    for name in ("health", "dashboard", "clock"):
        monkeypatch.setattr(host.engine, name, forbidden)
    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(io, "open", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    choose(host, "rescan")
    assert labels(host) == expected_labels("fr", "rescan")


def test_reentrant_new_selection_is_not_overwritten_by_an_older_projection(detail_ui, monkeypatch):
    host, _, _ = detail_ui
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    setter = host.collection_job_detail.name.setText
    switched = []

    def reenter(value):
        setter(value)
        if not switched:
            switched.append(True)
            choose(host, "rescan")

    monkeypatch.setattr(host.collection_job_detail.name, "setText", reenter)
    choose(host, "candidates")
    assert labels(host) == expected_labels("fr", "rescan")


@pytest.mark.parametrize("target", ["candidates", "rescan"])
def test_explicit_route_selects_its_exact_task_instead_of_the_first_error(detail_ui, target):
    host, _, _ = detail_ui
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    route = feed_route(host, target)
    host.on_collection_job_route(route)
    assert host.navigation == ["collection"]
    assert table_cases.selected(host.jobs_table) == [target]
    assert labels(host) == expected_labels("fr", target)


@pytest.mark.parametrize(
    "change", ["owner", "window_settings", "engine_settings", "language", "stop", "health_token", "health_receipt"]
)
def test_retired_route_cannot_borrow_a_new_owner_or_new_health_proof(detail_ui, change):
    host, _, _ = detail_ui
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    route = feed_route(host)
    if change == "owner":
        host.engine = host.owner_factory()
    elif change == "window_settings":
        host.settings = copy.copy(host.settings)
    elif change == "engine_settings":
        host.engine.settings = copy.copy(host.engine.settings)
    elif change == "language":
        host.selected[0] = cases.language("en")
    elif change == "stop":
        host.engine.stop_event.set()
    elif change == "health_token":
        host._capture_collection_health()
    else:
        host._collection_health = tuple(list(host._collection_health))
    before = table_cases.snapshot(host.jobs_table), labels(host)
    host.on_collection_job_route(route)
    assert host.navigation == [] and host.queued == []
    assert (table_cases.snapshot(host.jobs_table), labels(host)) == before


@pytest.mark.parametrize("change", ["missing", "duplicate"])
def test_current_context_without_a_unique_table_target_only_opens_the_general_screen(detail_ui, change):
    host, _, _ = detail_ui
    values = [cases.job()] if change == "missing" else [cases.job(), cases.job("rescan"), cases.job("rescan")]
    apply_jobs(host, values)
    route = feed_route(host)
    host.on_collection_job_route(route)
    assert host.navigation == ["collection"]
    assert table_cases.selected(host.jobs_table) == []
    assert host.collection_job_detail.name.text() == ""


def test_waiting_click_is_replaced_once_and_health_ticks_do_not_revoke_an_admitted_wish(detail_ui):
    host, _, _ = detail_ui
    host.on_collection_job_route(feed_route(host, "candidates"))
    host.on_collection_job_route(feed_route(host, "rescan"))
    assert host.navigation == ["collection", "collection"]
    host._capture_collection_health()
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    assert table_cases.selected(host.jobs_table) == ["rescan"]
    assert host._collection_job_wish is None
    choose(host, "candidates")
    apply_jobs(host, [cases.job("rescan"), cases.job()])
    assert table_cases.selected(host.jobs_table) == ["candidates"]


def test_banner_countdown_retains_button_focus_but_old_callback_retains_old_proof(detail_ui):
    from PySide6.QtWidgets import QApplication

    from emerit.app import frame_qt, frame_view

    host, _, app = detail_ui
    apply_jobs(host, [cases.job(), cases.job("rescan")])
    stack = frame_qt.BannerStack(host)
    host.layout().addWidget(stack)
    routed, historical = [], []
    stack.job_action.connect(routed.append)
    stack.action.connect(historical.append)
    route = feed_route(host)
    banner = {
        "key": "job:rescan",
        "tone": "danger",
        "text": "RAW first countdown",
        "action": frame_view.ACTION_COLLECT,
        "action_label": "Voir la collecte",
        "job_name": "rescan",
    }
    stack.show_banners([banner], job_routes={"rescan": route})
    button = stack.button("job:rescan")
    button.setFocus()
    app.processEvents()
    old_callback = button._banner_callback
    new_route = feed_route(host)
    stack.show_banners([{**banner, "text": "RAW second countdown"}], job_routes={"rescan": new_route})
    assert stack.button("job:rescan") is button and QApplication.focusWidget() is button
    old_callback()
    assert routed == [] and historical == []
    button.click()
    assert len(routed) == 1 and routed[0] is new_route and historical == []
    host.on_collection_job_route(route)
    assert host.navigation == []
    host.on_collection_job_route(routed[0])
    assert host.navigation == ["collection"]


def test_only_positive_job_banners_are_enriched_and_the_legacy_document_stays_exact(detail_ui):
    from emerit.app import frame_view

    host, _, _ = detail_ui
    health = {"jobs": [cases.job(), cases.job("rescan", network=True)], "writer_stopped": True}
    legacy = frame_view.banners(health)
    enriched = frame_view.banners(health, job_targets=True)
    assert all("job_name" not in banner for banner in legacy)
    assert [{key: value for key, value in banner.items() if key != "job_name"} for banner in enriched] == legacy
    assert [banner["job_name"] for banner in enriched if "job_name" in banner] == ["candidates"]
    assert host.engine.calls.count("health") == 0
