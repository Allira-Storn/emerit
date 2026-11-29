"""A bounded periodic fallback does not replace ordinary table requests."""

import logging
import sqlite3
import threading
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from emerit import terms
from emerit.app import destinations_view, present, ranking_diagnostics
from emerit.app.jobs import Job
from emerit.app.qt import MainWindow
from emerit.journal.events import JournalContext, build_row
from tests.conftest import settings as settings
from tests.test_destinations_first_paint_20261112 import blocked_worker, native_window, wait_for
from tests.test_destinations_reader_receipt_20261111 import _foreign_commit
from tests.test_destinations_reader_receipt_20261111 import published as published
from tests.test_ship_roles_engine import NOW

pytest_plugins = ("tests.test_ship_roles_engine",)


def settle_current_page(main, engine):
    """Finish initial UI writes, then publish and receive a real fresh ranking."""
    main.tabs.setCurrentWidget(main.candidates_page)
    choices_applied = []
    original_choices = main._apply_choices

    def apply_choices(choices):
        original_choices(choices)
        choices_applied.append(True)

    main._apply_choices = apply_choices
    main.refresh_candidates()
    wait_for(lambda: bool(choices_applied))
    wait_for(lambda: main._page_table_inflight is None)
    assert engine.flush_writes()
    job = Job("candidates", "Synthetic current ranking", engine._job_candidates)
    assert engine.scheduler.run_job(job) == "ok"
    assert job.last_status == "ok"
    choices_applied.clear()
    main.refresh_candidates()
    wait_for(lambda: bool(choices_applied))
    wait_for(
        lambda: (
            getattr(main, "_periodic_candidates_receipt", None) is not None
            and main._page_table_inflight is None
            and (main._global_admission or {}).get("state") == "current"
        )
    )


@pytest.mark.parametrize("away", ["recap", "mineral_search", "hidden"])
def test_publications_while_away_read_choices_and_page_once_on_return(published, monkeypatch, away):
    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        if away == "recap":
            main.tabs.setCurrentWidget(main.squad_page)
        elif away == "mineral_search":
            main.open_mineral_search()
        else:
            main.hide()
        reads = []
        request = main._request_view

        def observe(name, compute, apply):
            if name in ("choices", "table"):
                reads.append(name)
            request(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", observe)
        for _ in range(2):
            main.on_engine_event("candidates", {})
            main.flush_pending()
        assert reads == []
        # Return before the final coalescing timer fires.
        main.on_engine_event("candidates", {})
        if away == "recap":
            main.tabs.setCurrentWidget(main.candidates_page)
        elif away == "mineral_search":
            main.return_to_destinations_ranking()
        else:
            main.showNormal()
        main.flush_pending()
        wait_for(lambda: "table" in reads and main._page_table_inflight is None)
        assert main.visible_rows and reads == ["choices", "table"]


def test_returned_ranking_reads_its_choices_while_context_is_busy_and_waits_for_its_page(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        main.tabs.setCurrentWidget(main.squad_page)
        main.on_engine_event("candidates", {})
        main.flush_pending()
        entered, release = threading.Event(), threading.Event()
        original = main._compute_table
        request = main._request_view
        reads = []

        def hold_page(*args, **kwargs):
            entered.set()
            assert release.wait(8)
            return original(*args, **kwargs)

        def record(name, compute, apply):
            if name in ("choices", "table"):
                reads.append(name)
            request(name, compute, apply)

        monkeypatch.setattr(main, "_compute_table", hold_page)
        monkeypatch.setattr(main, "_request_view", record)
        with blocked_worker(main.views):
            try:
                main.tabs.setCurrentWidget(main.candidates_page)
                wait_for(entered.is_set)
                main.refresh_periodic()
                assert reads == ["choices", "table"]
            finally:
                release.set()
            wait_for(lambda: main._page_table_inflight is None)
            assert main.visible_rows


def test_leaving_during_filter_read_waits_to_request_the_page(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        waiting, release = threading.Event(), threading.Event()
        original = engine.candidate_choices
        pages = []
        request = main._request_view

        def held():
            result = original()
            waiting.set()
            assert release.wait(8)
            return result

        def observe(name, compute, apply):
            if name == "table":
                pages.append(main.tabs.currentWidget())
            request(name, compute, apply)

        monkeypatch.setattr(engine, "candidate_choices", held)
        monkeypatch.setattr(main, "_request_view", observe)
        try:
            main.refresh_candidates()
            wait_for(waiting.is_set)
            main._invalidate_periodic_candidates()
            main.refresh_periodic()
            assert not pages
            main.tabs.setCurrentWidget(main.squad_page)
        finally:
            release.set()
        wait_for(lambda: not main._ranking_choices_pending)
        assert not pages
        main.tabs.setCurrentWidget(main.candidates_page)
        wait_for(lambda: pages and main._page_table_inflight is None)
        assert pages == [main.candidates_page] and main.visible_rows


def test_busy_filter_reader_yields_without_changing_the_page_and_retries(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        remembered = main._ui_filter(), main.sort_spec, main.page_index
        rows = main.visible_rows
        before = main._global_admission
        actions = main._local_action_ready()
        applied = []
        apply_choices = main._apply_choices

        def receive(choices):
            applied.append(choices)
            apply_choices(choices)

        monkeypatch.setattr(main, "_apply_choices", receive)
        with engine._job_lock:
            main.refresh_candidates()
            wait_for(lambda: not main._ranking_choices_pending, seconds=2)
            assert main._ranking_choices_due
            assert not applied and main.visible_rows is rows and main._global_admission is before
            assert main._local_action_ready() == actions and not main._table_error
        main.refresh_periodic()
        main.refresh_periodic()
        wait_for(lambda: len(applied) == 1 and main._page_table_inflight is None)
        assert not main._ranking_choices_due
        assert (main._ui_filter(), main.sort_spec, main.page_index) == remembered


@pytest.mark.parametrize("away", ["recap", "mineral_search", "hidden"])
def test_leaving_stops_the_active_filter_query_and_only_the_return_updates_the_menu(published, monkeypatch, away):
    from emerit.app import views

    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        started, resume, interrupted = threading.Event(), threading.Event(), threading.Event()
        original, apply_choices = views.candidate_choices, main._apply_choices
        applied = []
        queries = []

        def read(conn):
            queries.append(True)
            if len(queries) == 1:

                def first_row():
                    started.set()
                    resume.wait(3)
                    return 0

                conn.create_function("first_row", 0, first_row)
                try:
                    conn.execute(
                        "WITH RECURSIVE work(n) AS (VALUES(first_row()) UNION ALL SELECT n+1 FROM work"
                        " WHERE n < 10000) SELECT MAX(n) FROM work"
                    ).fetchone()
                except sqlite3.OperationalError as exc:
                    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                        interrupted.set()
                    raise
            return original(conn)

        def receive(choices):
            applied.append(choices)
            apply_choices(choices)

        monkeypatch.setattr(views, "candidate_choices", read)
        monkeypatch.setattr(main, "_apply_choices", receive)
        engine._choices_cache = None
        main.refresh_candidates()
        wait_for(started.is_set)
        if away == "recap":
            main.tabs.setCurrentWidget(main.squad_page)
            main.tabs.setCurrentWidget(main.candidates_page)
        elif away == "mineral_search":
            main.open_mineral_search()
            main.return_to_destinations_ranking()
        else:
            main.hide()
            main.showNormal()
        resume.set()
        wait_for(interrupted.is_set, seconds=2)
        wait_for(lambda: len(applied) == 1 and main._page_table_inflight is None)
        assert len(queries) == 2 and not main._ranking_choices_pending
        assert main.visible_rows and not main._table_error


def test_search_paints_its_empty_result_while_the_filter_medians_are_still_reading(published, caplog):
    caplog.set_level(logging.INFO, logger="emerit.navigation")
    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        with blocked_worker(main.filter_views):
            main.refresh_candidates()
            assert main._ranking_choices_pending
            caplog.clear()
            main.search_filter.setText("synthetic missing system")
            wait_for(lambda: main._page_table_inflight is None and main.destinations_empty.isVisible())
            wait_for(lambda: any("event=paint" in message and "state=empty_" in message for message in caplog.messages))
            assert main._ranking_choices_pending and not main.visible_rows
            assert any("event=ready" in message and "component=table" in message for message in caplog.messages)
        wait_for(lambda: not main._ranking_choices_pending and main._page_table_inflight is None)
        assert main._current_filter().search == "synthetic missing system" and not main.visible_rows


def test_epoch_change_keeps_previous_page_visible_but_blocks_old_actions(published, monkeypatch):
    messages = []
    original_log = ranking_diagnostics.info

    def record(message, *args):
        messages.append(message % args)
        original_log(message, *args)

    monkeypatch.setattr(ranking_diagnostics, "info", record)
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        assert main.visible_rows and main.candidates_table.rowCount()
        old_rows = main.visible_rows
        old_count = main.candidates_table.rowCount()
        opened = []
        monkeypatch.setattr(main, "open_system", lambda *args, **kwargs: opened.append((args, kwargs)))
        old_menu = main.candidate_menu(0)
        assert old_menu is not None
        held = []
        request = main._request_view

        def hold_table(name, compute, apply):
            if name == "table":
                held.append((name, compute, apply))
            else:
                request(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", hold_table)
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        assert held and main.visible_rows is old_rows and main.candidates_table.rowCount() == old_count
        assert not main.candidates_table.isEnabled() and not main.detail_panel.isEnabled()
        assert not main._local_action_ready() and "résultat précédent" in main.rows_label.text()
        assert not main.previous_page_button.isEnabled() and not main.next_page_button.isEnabled()
        old_menu.actions()[0].trigger()
        assert opened == []
        assert any("display_context_changed" in message and "epoch" in message for message in messages)
        assert any("display_retained" in message and "rows=" in message for message in messages)
        monkeypatch.setattr(main, "_request_view", request)
        request(*held[0])
        wait_for(lambda: main._page_table_inflight is None and main._local_action_ready())
        assert main.visible_rows and main.candidates_table.isEnabled() and main.detail_panel.isEnabled()
        old_menu.actions()[0].trigger()
        assert opened == []
        new_menu = main.candidate_menu(0)
        assert new_menu is not None
        new_menu.actions()[0].trigger()
        assert len(opened) == 1


def test_failed_read_ends_clear_timing_without_claiming_rows(monkeypatch):
    messages = []
    monkeypatch.setattr(ranking_diagnostics, "info", lambda message, *args: messages.append(message % args))
    state = SimpleNamespace(_diagnostic_page_cleared_at=0.0, visible_rows=[])
    MainWindow._record_page_clear_result(state, failed=True)
    assert len(messages) == 1 and "display_after_clear outcome=error rows=0" in messages[0]
    assert state._diagnostic_page_cleared_at is None


@pytest.mark.parametrize("failure", ["error", "unavailable"])
def test_epoch_page_stays_visible_and_inert_after_failure_then_recovers(published, monkeypatch, failure):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        old_rows, held = main.visible_rows, []
        request = main._request_view
        monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        assert held and not main._local_action_ready()
        _name, compute, apply = held.pop()
        payload = compute()
        if failure == "error":
            payload["error"] = "Synthetic read failure"
        else:
            payload["page"] = {**payload["page"], "ranking_state": "unavailable"}
            payload.pop("ranking_dated_owner", None)
            payload["page"].pop("ranking_dated_owner", None)
        apply(payload)
        assert main.visible_rows is old_rows and not main._local_action_ready()
        assert not main.candidates_table.isEnabled() and not main.next_page_button.isEnabled()
        assert "indisponible" in main.rows_label.text()
        assert main._periodic_candidates_due()
        monkeypatch.setattr(main, "_request_view", request)
        main.refresh_candidates_table(force=True)
        wait_for(lambda: main._page_table_inflight is None and main._local_action_ready())
        assert main.visible_rows and main.candidates_table.isEnabled()


def test_two_epochs_reject_the_old_page_before_readmitting_actions(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        old_rows, held = main.visible_rows, []
        monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        _name, compute_old, apply_old = held.pop()
        old_payload = compute_old()
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        _name, compute_new, apply_new = held.pop()
        new_payload = compute_new()
        apply_old(old_payload)
        assert main.visible_rows is old_rows and not main._local_action_ready()
        apply_new(new_payload)
        assert main.visible_rows and main._local_action_ready() and main.candidates_table.isEnabled()


def test_filter_change_during_epoch_wait_rejects_the_previous_result(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        held = []
        monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        _name, compute_old, apply_old = held.pop()
        old_payload = compute_old()
        assert main.visible_rows and not main._local_action_ready()
        main.search_filter.setText("Synthetic unmatched search")
        main.refresh_candidates_table(force=True)
        assert held and not main.visible_rows and main._local_action_ready()
        apply_old(old_payload)
        assert not main.visible_rows
        _name, compute_new, apply_new = held[-1]
        apply_new(compute_new())
        assert not main.visible_rows and main._local_action_ready()


def test_later_page_remains_visible_if_new_ranking_has_fewer_pages(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.row_limit = 2
        main._page_query_context = None
        main.page_index = 1
        main.refresh_candidates_table(force=True)
        wait_for(lambda: main._page_table_inflight is None and len(main.visible_rows) == 2)
        old_rows, held = main.visible_rows, []
        monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        assert main.page_index == 1 and main.visible_rows is old_rows
        assert "page 2" in main.rows_label.text() and not main._local_action_ready()
        _name, compute, apply = held.pop()
        payload = compute()
        payload["page"] = {**payload["page"], "filtered": 1}
        apply(payload)
        assert main.page_index == 0 and main.visible_rows is old_rows and not main._local_action_ready()
        main._show_rows_menu()
        assert "Page 2" in main.page_number_label.text() and not main.next_page_button.isEnabled()
        _name, compute_retry, apply_retry = held.pop()
        apply_retry(compute_retry())
        assert main.page_index == 0 and main.visible_rows and main._local_action_ready()


def test_pending_epoch_page_retries_without_competing_with_its_inflight_read():
    state = owner()
    state._page_context_pending = True
    assert MainWindow._periodic_candidates_due(state)
    state._page_table_inflight = 5
    assert not MainWindow._periodic_candidates_due(state)


def test_later_page_survives_projection_error_then_changed_ranking_state(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.row_limit = 2
        main._page_query_context = None
        main.page_index = 1
        main.refresh_candidates_table(force=True)
        wait_for(lambda: main._page_table_inflight is None and len(main.visible_rows) == 2)
        old_rows, held = main.visible_rows, []
        monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        engine._ranking_epoch = uuid4().hex
        main.refresh_candidates_table(force=True)
        _name, compute, apply = held.pop()
        payload = compute()
        assert payload.get("projection_pending")
        original = present.candidate_row

        def fail_projection(*_args, **_kwargs):
            raise ValueError("Synthetic projection failure")

        monkeypatch.setattr(present, "candidate_row", fail_projection)
        apply(payload)
        assert main.visible_rows is old_rows and not main._local_action_ready()
        monkeypatch.setattr(present, "candidate_row", original)
        main.refresh_candidates_table(force=True)
        _name, compute_changed, apply_changed = held.pop()
        changed = compute_changed()
        changed["page"] = {**changed["page"], "ranking_state": "historical"}
        apply_changed(changed)
        assert main.page_index == 0 and main.visible_rows is old_rows and not main._local_action_ready()
        _name, compute_retry, apply_retry = held.pop()
        apply_retry(compute_retry())
        assert main.visible_rows and main._local_action_ready()


def owner(*, age=None):
    state = SimpleNamespace(
        _periodic_candidates_receipt=(
            100.0,
            "Alpha",
            "commandant",
            (
                "{}",
                present.encode_sort(present.DEFAULT_SORT),
                25,
                0,
                destinations_view.shown_columns(destinations_view.ALL_COLUMNS, mining=False),
            ),
            "current",
            "synthetic-epoch",
            (("received", 1), "synthetic-prose", 1),
        ),
        _periodic_candidates_reference=("Alpha", "commandant"),
        _periodic_candidates_generation=0,
        _global_admission={"state": "current", "read_failed": False},
        _local_mode=False,
        _table_error=None,
        _table_force=False,
        _page_table_inflight=None,
        _page_first_paint_inflight=None,
        _page_pending_previous=None,
        pending=set(),
        _current_filter=lambda: SimpleNamespace(max_age_hours=age, as_dict=lambda: {}),
        sort_spec=present.DEFAULT_SORT,
        row_limit=25,
        page_index=0,
        candidate_columns=destinations_view.ALL_COLUMNS,
        _mining=lambda: False,
        _periodic_candidates_clock=lambda: 100.0,
        engine=SimpleNamespace(
            ranking_epoch_matches=lambda value: value == "synthetic-epoch",
            ranking_dated_owner_matches=lambda value: value == "synthetic-dated-owner",
            departure=lambda: ("Alpha", "commandant"),
            role_context_stamp=lambda: ("received", 1),
            ranking_prose=lambda: SimpleNamespace(key="synthetic-prose"),
            live=SimpleNamespace(departure_revision=lambda: 1),
        ),
    )
    state._invalidate_periodic_candidates = lambda: MainWindow._invalidate_periodic_candidates(state)
    state._periodic_candidates_dirty = lambda: MainWindow._periodic_candidates_dirty(state)
    return state


def test_recent_page_waits_until_monotonic_fallback():
    state = owner()
    assert not MainWindow._periodic_candidates_due(state)
    state._periodic_candidates_clock = lambda: 129.99
    assert not MainWindow._periodic_candidates_due(state)
    state._periodic_candidates_clock = lambda: 130.0
    assert MainWindow._periodic_candidates_due(state)


def test_age_error_local_and_pending_keep_the_original_polling():
    assert MainWindow._periodic_candidates_due(owner(age=1))
    for field, value in (
        ("_table_error", "failed"),
        ("_table_force", True),
        ("_local_mode", True),
        ("_page_pending_previous", 0),
        ("_global_admission", {"state": "historical", "read_failed": False}),
        ("pending", {"candidates"}),
    ):
        state = owner()
        setattr(state, field, value)
        assert MainWindow._periodic_candidates_due(state), field


def test_changed_admission_never_reuses_a_previous_periodic_receipt():
    state = owner()
    state._global_admission = {"state": "dated", "read_failed": False}
    assert MainWindow._periodic_candidates_due(state)


def test_revoked_dated_owner_and_current_epoch_require_an_immediate_read():
    state = owner()
    state.engine.ranking_epoch_matches = lambda _value: False
    assert MainWindow._periodic_candidates_due(state)
    state._global_admission = {"state": "dated", "read_failed": False}
    state._periodic_candidates_receipt = (
        *state._periodic_candidates_receipt[:4],
        "dated",
        "synthetic-dated-owner",
        None,
    )
    assert not MainWindow._periodic_candidates_due(state)
    state.engine.ranking_dated_owner_matches = lambda _value: False
    assert MainWindow._periodic_candidates_due(state)


@pytest.mark.parametrize("change", ("departure", "mode", "departure_aba", "roles", "terms"))
def test_current_receipt_rechecks_ram_context_without_waiting_for_signals(change):
    state = owner()
    if change == "departure":
        state.engine.departure = lambda: ("Beta", "commandant")
    elif change == "mode":
        state.engine.departure = lambda: ("Alpha", "profil")
    elif change == "departure_aba":
        state.engine.live.departure_revision = lambda: 2
    elif change == "roles":
        state.engine.role_context_stamp = lambda: ("pending", 2)
    else:
        state.engine.ranking_prose = lambda: SimpleNamespace(key="new-terms")
    assert MainWindow._periodic_candidates_due(state)


def test_chosen_departure_does_not_reread_for_irrelevant_player_movement():
    state = owner()
    receipt = state._periodic_candidates_receipt
    state._periodic_candidates_receipt = (*receipt[:2], "choisi", *receipt[3:6], (receipt[6][0], receipt[6][1], None))
    state.engine.departure = lambda: ("Alpha", "choisi")
    state.engine.live.departure_revision = lambda: 2
    assert not MainWindow._periodic_candidates_due(state)


def test_location_is_a_hint_and_manual_reference_ignores_movement():
    state = owner()
    MainWindow._periodic_live_hint(state, {"star_system": "Alpha"})
    assert not state.pending
    MainWindow._periodic_live_hint(state, {"star_system": "Beta"})
    assert state.pending == {"candidates"} and state._periodic_candidates_receipt is None

    state = owner()
    state._periodic_candidates_reference = ("Alpha", "choisi")
    MainWindow._periodic_live_hint(state, {"star_system": "Beta"})
    assert not state.pending


def test_hint_during_a_read_keeps_a_followup_even_if_it_matches_old_page():
    state = owner()
    state._page_table_inflight = 4
    MainWindow._periodic_live_hint(state, {"star_system": "Alpha"})
    assert state._periodic_candidates_followup
    assert state._periodic_candidates_generation == 1


def test_second_hint_after_revocation_is_not_lost():
    state = owner()
    MainWindow._periodic_live_hint(state, {"star_system": "Beta"})
    state.pending.clear()
    state._page_table_inflight = 7
    MainWindow._periodic_live_hint(state, {"star_system": "Alpha"})
    assert state._periodic_candidates_followup
    assert state._periodic_candidates_generation == 2


def test_inflight_read_coalesces_ticks_and_changed_query_bypasses_gate():
    state = owner()
    state._page_table_inflight = 7
    state._periodic_candidates_clock = lambda: 150.0
    assert not MainWindow._periodic_candidates_due(state)
    state.page_index = 1
    assert MainWindow._periodic_candidates_due(state)


def test_tick_after_dirty_inflight_does_not_replace_the_followup():
    state = owner()
    state._page_table_inflight = 7
    MainWindow._periodic_live_hint(state, {"star_system": "Beta"})
    assert state._periodic_candidates_followup and state._periodic_candidates_receipt is None
    for _ in range(4):
        assert not MainWindow._periodic_candidates_due(state)


def test_bad_location_hint_invalidates_profile_fallback():
    for hint in ({}, {"star_system": 0}, {"star_system": ""}):
        state = owner()
        state._periodic_candidates_reference = ("Alpha", "profil")
        MainWindow._periodic_live_hint(state, hint)
        assert state.pending == {"candidates"}
    state = owner()
    state._periodic_candidates_reference = ("Alpha", "profil")
    MainWindow._periodic_live_hint(state, {"star_system": None})
    assert not state.pending


@pytest.mark.parametrize("previous", ("chosen", "missing"))
def test_unconfirmed_departure_never_discards_live_hint(previous):
    state = owner()
    state._periodic_candidates_receipt = None
    state._periodic_candidates_reference = ("Alpha", "choisi") if previous == "chosen" else None
    state._page_table_inflight = 7
    MainWindow._periodic_live_hint(state, {"star_system": "Beta"})
    assert state._periodic_candidates_followup


def test_old_completion_cannot_rearm_after_a_change():
    state = owner()
    payload = {
        "periodic_generation": 0,
        "page": {"ranking_state": "current", "rows": [{}], "filtered": 1, "total": 1},
        "reference_info": {"name": "Alpha", "mode": "commandant"},
        "reference": "Alpha",
        "rows": [{}],
        "encoded_filter": "{}",
        "sort": present.DEFAULT_SORT,
        "limit": 25,
        "columns": destinations_view.shown_columns(destinations_view.ALL_COLUMNS, mining=False),
        "ranking_epoch": "synthetic-epoch",
        "ship_role_context_stamp": ("received", 1),
        "prose_context": SimpleNamespace(key="synthetic-prose"),
        "departure_mode_at_request": "commandant",
        "departure_revision_at_request": 1,
    }
    state._invalidate_periodic_candidates()
    MainWindow._periodic_candidates_received(state, payload)
    assert state._periodic_candidates_receipt is None
    payload["periodic_generation"] = 1
    MainWindow._periodic_candidates_received(state, payload)
    assert state._periodic_candidates_receipt[:3] == (100.0, "Alpha", "commandant")


def test_malformed_reference_cannot_arm_a_periodic_receipt():
    state = owner()
    for info in (None, {}, {"name": "Alpha", "mode": "unknown"}, {"name": 1, "mode": "profil"}):
        MainWindow._periodic_candidates_received(
            state,
            {
                "periodic_generation": 0,
                "page": {"ranking_state": "current"},
                "reference_info": info,
                "reference": "Alpha",
                "rows": [{}],
            },
        )
        assert state._periodic_candidates_receipt is None


@pytest.mark.parametrize(
    "rows,filtered,total",
    [
        (None, 0, 9),
        ([], None, 9),
        ([], 1, 9),
        ([], 0, None),
        ([], 0, -1),
        ([{}], None, 9),
        ([{}], 1, None),
        ([{}], 2, 9),
    ],
)
def test_incomplete_empty_result_cannot_arm_a_periodic_receipt(rows, filtered, total):
    state = owner()
    payload = {
        "periodic_generation": 0,
        "page": {"ranking_state": "current", "rows": rows, "filtered": filtered, "total": total},
        "reference_info": {"name": "Alpha", "mode": "commandant"},
        "reference": "Alpha",
        "rows": rows,
        "ranking_epoch": "synthetic-epoch",
        "ship_role_context_stamp": ("received", 1),
        "prose_context": SimpleNamespace(key="synthetic-prose"),
        "departure_mode_at_request": "commandant",
        "departure_revision_at_request": 1,
        "encoded_filter": "{}",
        "sort": present.DEFAULT_SORT,
        "limit": 25,
        "columns": destinations_view.shown_columns(destinations_view.ALL_COLUMNS, mining=False),
    }
    MainWindow._periodic_candidates_received(state, payload)
    assert state._periodic_candidates_receipt is None


@pytest.mark.parametrize("page_rows", ("missing", None, []))
def test_empty_receipt_requires_the_actual_page_rows(page_rows):
    state = owner()
    page = {"ranking_state": "current", "filtered": 0, "total": 9}
    if page_rows != "missing":
        page["rows"] = page_rows
    payload = {
        "periodic_generation": 0,
        "page": page,
        "reference_info": {"name": "Alpha", "mode": "commandant"},
        "reference": "Alpha",
        "rows": [],
        "ranking_epoch": "synthetic-epoch",
        "ship_role_context_stamp": ("received", 1),
        "prose_context": SimpleNamespace(key="synthetic-prose"),
        "departure_mode_at_request": "commandant",
        "departure_revision_at_request": 1,
        "encoded_filter": "{}",
        "sort": present.DEFAULT_SORT,
        "limit": 25,
        "columns": destinations_view.shown_columns(destinations_view.ALL_COLUMNS, mining=False),
    }
    MainWindow._periodic_candidates_received(state, payload)
    assert (state._periodic_candidates_receipt is not None) is (page_rows == [])


def test_truncated_second_page_cannot_arm_a_periodic_receipt():
    state = owner()
    rows = [{"synthetic": n} for n in range(4)]
    payload = {
        "periodic_generation": 0,
        "page": {"ranking_state": "current", "rows": rows, "filtered": 30, "total": 30},
        "reference_info": {"name": "Alpha", "mode": "commandant"},
        "reference": "Alpha",
        "rows": rows,
        "offset": 25,
        "limit": 25,
        "ranking_epoch": "synthetic-epoch",
        "ship_role_context_stamp": ("received", 1),
        "prose_context": SimpleNamespace(key="synthetic-prose"),
        "departure_mode_at_request": "commandant",
        "departure_revision_at_request": 1,
        "encoded_filter": "{}",
        "sort": present.DEFAULT_SORT,
        "columns": destinations_view.shown_columns(destinations_view.ALL_COLUMNS, mining=False),
    }
    MainWindow._periodic_candidates_received(state, payload)
    assert state._periodic_candidates_receipt is None


def test_real_window_periodic_ticks_and_explicit_refresh(published, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(MainWindow, "_periodic_candidates_clock", staticmethod(lambda: clock[0]))
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        requests = []
        original = main._request_view

        def counted(name, compute, apply):
            if name == "table":
                requests.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        for moment in (105.0, 110.0, 125.0):
            clock[0] = moment
            main.refresh_periodic()
        assert requests == []
        clock[0] = 130.0
        main.refresh_periodic()
        assert len(requests) == 1
        wait_for(lambda: main._page_table_inflight is None)
        before = len(requests)
        main.refresh_candidates_table(force=True)
        assert len(requests) == before + 1


@pytest.mark.parametrize("case", ("dated", "empty"))
def test_real_window_dated_or_empty_page_waits_without_delaying_explicit_refresh(published, monkeypatch, case):
    clock = [100.0]
    monkeypatch.setattr(MainWindow, "_periodic_candidates_clock", staticmethod(lambda: clock[0]))
    with native_window(published) as (main, engine, settings, _proof):
        settle_current_page(main, engine)
        main.show()
        if case == "dated":
            _foreign_commit(settings)
            main.refresh_candidates_table(force=True)
            wait_for(lambda: main._ranking_display_state == "dated" and main._page_table_inflight is None)
            assert main.visible_rows
        else:
            main.search_filter.setText("synthetic unmatched query")
            wait_for(lambda: main._empty_inputs["filtered"] == 0 and main._page_table_inflight is None)
            assert main._ranking_display_state == "current" and not main.visible_rows
        requests = []
        original = main._request_view

        def counted(name, compute, apply):
            if name == "table":
                requests.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        for moment in (105.0, 110.0, 125.0):
            clock[0] = moment
            main.refresh_periodic()
        assert not requests
        main.refresh_candidates_table(force=True)
        assert len(requests) == 1
        wait_for(lambda: main._page_table_inflight is None)
        clock[0] = 155.0
        main.refresh_periodic()
        assert len(requests) == 2


@pytest.mark.parametrize("previous", ("automatic", "chosen", "missing"))
def test_real_window_late_page_keeps_followup_after_aba(published, monkeypatch, previous):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        reference = main._periodic_candidates_reference
        if reference[1] == "choisi":
            raise AssertionError("Synthetic fixture must use an automatic departure")
        if previous != "automatic":
            main._periodic_candidates_reference = (reference[0], "choisi") if previous == "chosen" else None
            main._invalidate_periodic_candidates()
        entered, release = threading.Event(), threading.Event()
        original = main._compute_table
        calls = []

        def held(*args, **kwargs):
            result = original(*args, **kwargs)
            calls.append(result)
            if len(calls) == 1:
                entered.set()
                assert release.wait(10)
            return result

        monkeypatch.setattr(main, "_compute_table", held)
        try:
            main.refresh_candidates_table(force=True)
            wait_for(entered.is_set)
            main._periodic_live_hint({"star_system": "Synthetic-B"})
            assert main._periodic_candidates_receipt is None
            main._periodic_live_hint({"star_system": reference[0] if reference[1] == "commandant" else None})
            assert main._periodic_candidates_followup
            release.set()
            wait_for(lambda: len(calls) >= 2 and main._page_table_inflight is None)
            wait_for(lambda: getattr(main, "_periodic_candidates_receipt", None) is not None)
            assert main._periodic_candidates_reference == reference
        finally:
            release.set()


def test_real_window_returns_request_a_page(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        requests = []
        original = main._request_view

        def counted(name, compute, apply):
            if name == "table":
                requests.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        main.tabs.setCurrentWidget(main.rules_page)
        main.tabs.setCurrentWidget(main.candidates_page)
        assert requests
        before = len(requests)
        main.destinations_stack.setCurrentWidget(main.rare_nearby_panel)
        main.return_to_destinations_ranking()
        assert len(requests) > before


def test_cold_hidden_open_then_visible_timer_requests_normal_page(published, monkeypatch):
    with native_window(published) as (main, _engine, _settings, _proof):
        requests = []
        original = main._request_view

        def counted(name, compute, apply):
            if name in ("choices", "table"):
                requests.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        assert not main.isVisible()
        main.tabs.setCurrentWidget(main.candidates_page)
        assert requests == []
        before = main._table_normal_admissions
        main.show()
        main.refresh_periodic()
        assert requests == ["choices"]
        wait_for(lambda: main._page_table_inflight is None and main._table_normal_admissions > before)
        assert requests == ["choices", "table"]


def test_existing_window_hidden_tab_change_recovers_on_next_tick(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        main.hide()
        requests = []
        original = main._request_view

        def counted(name, compute, apply):
            if name == "table":
                requests.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        main.tabs.setCurrentWidget(main.rules_page)
        main.tabs.setCurrentWidget(main.candidates_page)
        assert requests == []
        before = main._table_normal_admissions
        main.show()
        main.refresh_periodic()
        assert requests == ["table"]
        wait_for(lambda: main._page_table_inflight is None and main._table_normal_admissions > before)


def test_hidden_window_live_events_do_not_dispatch_ranking(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        main.tabs.setCurrentWidget(main.rules_page)
        requests = []
        original = main._request_view

        def counted(name, compute, apply):
            if name in ("table", "choices"):
                requests.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        for name in ("Synthetic-A", "Synthetic-B", "Synthetic-C"):
            main.on_engine_event("live", {"star_system": name})
            main.flush_pending()
        assert requests == []
        main.tabs.setCurrentWidget(main.candidates_page)
        assert "table" in requests


def test_real_automatic_departure_aba_rejects_stale_page(published, monkeypatch):
    engine, _settings, _proof = published

    def jump(name, address, seconds):
        event = {
            "event": "FSDJump",
            "timestamp": (NOW + timedelta(seconds=seconds)).isoformat(),
            "StarSystem": name,
            "SystemAddress": address,
            "StarPos": [0.0, 0.0, 0.0],
        }
        engine.live.feed_rows([build_row(event, seconds, seconds * 100, JournalContext())])
        assert engine.reference_system == name

    jump("Alpha", 100, 1)
    with native_window(published) as (main, _engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        wait_for(lambda: getattr(main, "_periodic_candidates_reference", None) == ("Alpha", "commandant"))
        entered, release = threading.Event(), threading.Event()
        original = main._compute_table
        reads = []

        def held(*args, **kwargs):
            result = original(*args, **kwargs)
            reads.append(result.get("reference"))
            if len(reads) == 1:
                entered.set()
                assert release.wait(10)
            return result

        monkeypatch.setattr(main, "_compute_table", held)
        try:
            jump("Beta", 200, 2)
            main._periodic_live_hint({"star_system": "Beta"})
            main.flush_pending()
            wait_for(entered.is_set)
            assert reads == ["Beta"]
            jump("Alpha", 100, 3)
            main._periodic_live_hint({"star_system": "Alpha"})
            assert main._periodic_candidates_followup
            release.set()
            wait_for(lambda: len(reads) >= 2 and main._page_table_inflight is None)
            wait_for(lambda: getattr(main, "_periodic_candidates_reference", None) == ("Alpha", "commandant"))
            assert reads[-1] == "Alpha"
            assert main._table_admitted_destination[4] == "Alpha"
        finally:
            release.set()


def test_real_current_page_detects_changed_departure_before_its_signal(published, monkeypatch):
    engine, _settings, _proof = published

    def jump(name, address, seconds):
        event = {
            "event": "FSDJump",
            "timestamp": (NOW + timedelta(seconds=seconds)).isoformat(),
            "StarSystem": name,
            "SystemAddress": address,
            "StarPos": [0.0, 0.0, 0.0],
        }
        engine.live.feed_rows([build_row(event, seconds, seconds * 100, JournalContext())])

    jump("Alpha", 100, 1)
    with native_window(published) as (main, _engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        calls = []
        original = main._request_view

        def counted(name, compute, apply):
            if name == "table":
                calls.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        jump("Beta", 200, 2)  # No live signal has reached the window yet.
        main.refresh_periodic()
        assert calls == ["table"]


def test_departure_aba_during_read_does_not_admit_or_delay_a_page(published, monkeypatch):
    engine, _settings, _proof = published

    def jump(name, address, seconds):
        event = {
            "event": "FSDJump",
            "timestamp": (NOW + timedelta(seconds=seconds)).isoformat(),
            "StarSystem": name,
            "SystemAddress": address,
            "StarPos": [0.0, 0.0, 0.0],
        }
        engine.live.feed_rows([build_row(event, seconds, seconds * 100, JournalContext())])

    jump("Alpha", 100, 1)
    with native_window(published) as (main, _engine, _settings, _proof):
        settle_current_page(main, engine)
        old_order = main._table_admitted_order
        original_compute, original_apply = main._compute_table, main._apply_table
        received = []

        def crossing(*args, **kwargs):
            result = original_compute(*args, **kwargs)
            jump("Beta", 200, 2)
            jump("Alpha", 100, 3)
            return result

        def apply(payload):
            original_apply(payload)
            received.append(main._table_admitted_order)

        monkeypatch.setattr(main, "_compute_table", crossing)
        monkeypatch.setattr(main, "_apply_table", apply)
        main.refresh_candidates_table(force=True)
        wait_for(lambda: bool(received))
        assert received[0] == old_order
        assert "candidates" in main.pending
        assert MainWindow._periodic_candidates_due(main)


def test_real_current_page_detects_changed_terms_before_its_signal(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        calls = []
        original = main._request_view
        previous = terms.current()

        def counted(name, compute, apply):
            if name == "table":
                calls.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        try:
            terms.install("en" if previous == "fr" else "fr")
            main.refresh_periodic()
            assert calls == ["table"]
        finally:
            terms.install(previous)


def test_real_dated_page_refreshes_when_its_owner_is_revoked(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        main.tabs.setCurrentWidget(main.candidates_page)
        main.show()
        main.refresh_candidates()
        wait_for(lambda: getattr(main, "_periodic_candidates_receipt", None) is not None)
        # First display leaves the ranking current. Date it through a genuine write.
        engine.set_ui_state("strategy_tab", "plan")
        assert engine.flush_writes()
        main.refresh_candidates_table(force=True)
        wait_for(lambda: (main._global_admission or {}).get("state") == "dated" and main._page_table_inflight is None)
        calls = []
        original = main._request_view

        def counted(name, compute, apply):
            if name == "table":
                calls.append(name)
            return original(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", counted)
        main.refresh_periodic()
        assert calls == []
        engine._ranking_epoch = uuid4().hex  # An unrelated epoch change does not revoke this dated owner.
        main.refresh_periodic()
        assert calls == []
        engine._ranking_dated_barrier = object()  # A publication revokes the actual owner, even without a UI event.
        main.refresh_periodic()
        assert calls == ["table"]


@pytest.mark.parametrize("visibility", ["hide", "minimise"])
def test_background_window_pauses_periodic_destination_reads_and_restores_once(published, monkeypatch, visibility):
    with native_window(published) as (main, engine, _settings, _proof):
        main.show()
        settle_current_page(main, engine)
        if visibility == "hide":
            main.hide()
        else:
            main.showMinimized()
        before = main._table_normal_admissions
        requests = []
        request = main._request_view

        def record(name, compute, apply):
            if name == "table":
                requests.append(name)
            request(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", record)
        main._invalidate_periodic_candidates()
        for _ in range(3):
            main.refresh_periodic()
        assert requests == []
        main.showNormal()
        wait_for(lambda: main._table_normal_admissions > before and main._page_table_inflight is None)
        main.refresh_periodic()
        assert requests == ["table"]


def test_only_received_historical_context_fallback_waits_before_another_read(published, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(MainWindow, "_periodic_candidates_clock", staticmethod(lambda: clock[0]))
    with native_window(published) as (main, engine, _settings, _proof):
        settle_current_page(main, engine)
        main.show()
        calls = []
        reason = ["context_changed"]

        def changed(*_args, **_kwargs):
            calls.append(reason[0])
            return {"ranking_state": "unavailable", "ranking_reason": reason[0]}

        monkeypatch.setattr(engine, "candidates_page", changed)
        main.refresh_candidates_table(force=True)
        wait_for(lambda: main._ranking_display_state == "historical" and main._page_table_inflight is None)
        assert main.visible_rows and main._global_admission["read_failed"]
        assert main._periodic_candidates_receipt[4] == "historical"
        for now in (105, 110, 125):
            clock[0] = now
            main.refresh_periodic()
        assert calls == ["context_changed"]
        clock[0] = 130
        main.refresh_periodic()
        wait_for(lambda: main._page_table_inflight is None)
        assert calls == ["context_changed"] * 2
        engine._ranking_epoch = uuid4().hex
        reason[0] = "head_proof_changed"
        main.refresh_periodic()
        wait_for(lambda: main._page_table_inflight is None)
        assert calls[-1] == "head_proof_changed" and len(calls) == 3
        assert main._periodic_candidates_receipt is None and main._periodic_candidates_due()
