"""Native dated owners and isolated UI ordering across broad ranking epochs."""

import logging
from uuid import uuid4

import pytest

from emerit import i18n, terms
from emerit.app import present
from emerit.app.jobs import Job
from tests.test_destinations_first_paint_20261112 import native_window, wait_for
from tests.test_destinations_reader_receipt_20261111 import _foreign_commit
from tests.test_destinations_reader_receipt_20261111 import published as published
from tests.test_ship_roles_engine import owner as received_owner


@pytest.fixture
def interface_language(request):
    previous, client = i18n.capture_interface(), terms.current()
    language = getattr(request, "param", "fr")
    assert i18n.preview(language)
    terms.install(language)
    try:
        yield language
    finally:
        i18n.restore_interface(previous)
        terms.install(client)


@pytest.fixture
def owner(interface_language, settings, monkeypatch):
    # The received owner freezes all business clocks before Engine construction.
    # This dependency also installs the actual interface before Engine and Main.
    yield from received_owner.__wrapped__(settings, monkeypatch)


def capture_table(main, monkeypatch, *, force=False):
    """Receive the real normal ViewWorker result without admitting it yet."""
    received = []
    monkeypatch.setattr(main, "_apply_table", received.append)
    main.refresh_candidates_table(force=force)
    wait_for(lambda: bool(received))
    assert len(received) == 1 and isinstance(received[0], dict)
    assert received[0].get("prelude") is None
    return received[0]


def capture_dated(main, engine, settings, monkeypatch, *, force=False):
    _foreign_commit(settings, f"synthetic:dated-ui:{uuid4().hex}")
    payload = capture_table(main, monkeypatch, force=force)
    page = payload["page"]
    assert page["ranking_state"] == "dated" and page["rows"]
    owner = payload["ranking_dated_owner"]
    assert owner is page["ranking_dated_owner"]
    assert engine.ranking_dated_owner_matches(owner)
    return payload


def ui_state(main):
    """Only values whose mutation would show an erroneously admitted response."""
    return (
        list(main.visible_rows),
        main.table_signature,
        main._table_force,
        main._table_error,
        main._table_quick,
        main._last_run,
        main._global_admission,
        main._table_normal_admissions,
        dict(getattr(main, "_table_admissions", {})),
        getattr(main, "_table_admitted_order", None),
    )


def test_display_transition_diagnostics_report_empty_and_recovered_without_payload(published, caplog):
    from emerit.app import ranking_diagnostics

    with native_window(published) as (main, _engine, _settings, _proof):
        main._ranking_running = False
        main._empty_inputs = {
            "run": {"run_id": 17, "system_name": "private system"},
            "filtered": 3,
            "total": 20,
            "known_systems": 20,
            "ranking_state": "current",
        }
        with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name):
            main._show_empty()
            main._empty_inputs["filtered"] = 0
            main._show_empty()
            main._show_empty()
            main._empty_inputs["filtered"] = 3
            main._show_empty()
        events = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
        assert sum("view=no_result" in line and "filtered=0" in line for line in events) == 1
        assert sum("view=table" in line and "filtered=3" in line for line in events) == 2
        assert all("private system" not in line for line in events)


def test_display_request_logs_filter_kinds_without_search_text(published, monkeypatch, caplog):
    from emerit.app import ranking_diagnostics

    with native_window(published) as (main, _engine, _settings, _proof):
        main._restore_filter(present.CandidateFilter(search="private system", doing="sell_mined_resources"))
        with caplog.at_level(logging.INFO, logger=ranking_diagnostics.log.name):
            capture_table(main, monkeypatch, force=True)
        events = [record.getMessage() for record in caplog.records if record.name == ranking_diagnostics.log.name]
        request = next(line for line in events if line.startswith("display_request "))
        assert "search" in request and "doing" in request
        assert "private system" not in request


@pytest.mark.parametrize("interface_language", ("fr", "en"), indirect=True)
def test_native_current_then_dated_choices_and_page_keep_the_same_visible_context(published, monkeypatch):
    with native_window(published) as (main, engine, settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        assert engine.flush_writes(5)
        job = Job("candidates", "Synthetic current UI baseline", engine._job_candidates)
        assert engine.scheduler.run_job(job) == "ok"
        proof = engine._ranking_publication.proof
        # Strategy checks the same new publication on its own worker. Establish a current baseline
        # after that check so this transition test cannot receive the valid busy-reader fallback.
        main.strategy_page.refresh(dashboard_only=True, join_pending=True)
        wait_for(lambda: (main.strategy_page.view or {}).get("candidate_run_id") == proof.run_id)
        apply_table = main._apply_table
        current = capture_table(main, monkeypatch)
        assert current["page"]["ranking_state"] == "current"
        assert "ranking_dated_owner" not in current
        apply_table(current)
        assert main._ranking_display_state == "current" and main.visible_rows
        main.candidates_table.selectRow(0)
        selected = main._selected_candidate()["system_address"]
        expected_filter, expected_sort = main._current_filter(), main.sort_spec
        expected_rows = [row["system_address"] for row in main.visible_rows]
        choices, pages = [], []
        apply_choices = main._apply_choices

        def receive_choices(value):
            choices.append(value)
            apply_choices(value)

        def receive_table(value):
            if isinstance(value, dict) and value.get("page", {}).get("ranking_state") == "dated":
                pages.append(value)
            apply_table(value)

        monkeypatch.setattr(main, "_apply_choices", receive_choices)
        monkeypatch.setattr(main, "_apply_table", receive_table)
        _foreign_commit(settings)
        main.tabs.setCurrentWidget(main.candidates_page)
        main.refresh_candidates()
        wait_for(lambda: bool(choices) and bool(pages) and main._ranking_display_state == "dated")
        dated_choices = [
            value for value in choices if isinstance(value, dict) and value.get("_ranking_state") == "dated"
        ]
        assert dated_choices
        assert engine.ranking_dated_owner_matches(dated_choices[-1]["ranking_dated_owner"])
        page = pages[-1]
        assert page["ranking_dated_owner"] is page["page"]["ranking_dated_owner"]
        assert engine.ranking_dated_owner_matches(page["ranking_dated_owner"])
        assert main._last_run["run_id"] == proof.run_id
        assert main._ranking_snapshot_at == proof.snapshot_at
        assert [row["system_address"] for row in main.visible_rows] == expected_rows
        assert main._selected_candidate()["system_address"] == selected
        assert main._current_filter() == expected_filter and main.sort_spec == expected_sort


def test_dated_choices_refuse_missing_or_contradictory_owner_before_filters(published, monkeypatch):
    with native_window(published) as (main, engine, settings, _proof):
        _foreign_commit(settings)
        received = []
        main._request_view("choices", engine.candidate_choices, received.append)
        wait_for(lambda: bool(received))
        assert len(received) == 1
        original = received[0]
        assert original["_ranking_state"] == "dated"
        assert engine.ranking_dated_owner_matches(original["ranking_dated_owner"])
        mutated = []
        monkeypatch.setattr(main, "_repopulate_filters", lambda *args: mutated.append("filters"))
        monkeypatch.setattr(main, "refresh_candidates_table", lambda *args, **kwargs: mutated.append("table"))
        for change in ("missing", "non_dated", "date", "expired"):
            choices = dict(original)
            assert engine.ranking_dated_owner_matches(choices["ranking_dated_owner"]), change
            if change == "expired":
                main._apply_choices(dict(original))
                assert mutated == ["filters", "table"]
                mutated.clear()
            if change == "missing":
                choices.pop("ranking_dated_owner")
            elif change == "non_dated":
                choices["_ranking_state"] = "current"
            elif change == "date":
                choices["_ranking_snapshot_at"] = None
            else:
                engine._ranking_origin.invalidate()
                assert not engine.ranking_dated_owner_matches(choices["ranking_dated_owner"])
            main._apply_choices(choices)
            assert not mutated, change
            if change != "expired":
                main._apply_choices(dict(original))
                assert mutated == ["filters", "table"], change
                mutated.clear()


def test_real_dated_owner_is_required_consistently_before_ui_projection(published, monkeypatch):
    with native_window(published) as (main, engine, settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        apply_table = main._apply_table
        projected = []
        original = present.candidate_row

        def project(*args, **kwargs):
            projected.append(True)
            return original(*args, **kwargs)

        for change in ("missing_envelope", "missing_page", "different_owner", "non_dated", "date", "expired"):
            payload = capture_dated(main, engine, settings, monkeypatch, force=True)
            assert payload.get("projection_pending") is True
            valid = {**payload, "page": dict(payload["page"])}
            if change == "expired":
                before_count = main._table_normal_admissions
                with monkeypatch.context() as scoped:
                    scoped.setattr(present, "candidate_row", project)
                    apply_table(valid)
                assert projected and main._table_normal_admissions == before_count + 1
                projected.clear()
                payload = capture_dated(main, engine, settings, monkeypatch, force=True)
                assert payload.get("projection_pending") is True
                assert payload["request_receipt"] > valid["request_receipt"]
            if change == "missing_envelope":
                payload.pop("ranking_dated_owner")
            elif change == "missing_page":
                payload["page"].pop("ranking_dated_owner")
            elif change == "different_owner":
                other = capture_dated(main, engine, settings, monkeypatch, force=True)
                assert payload["ranking_dated_owner"] is not other["ranking_dated_owner"]
                assert engine.ranking_dated_owner_matches(payload["ranking_dated_owner"])
                assert engine.ranking_dated_owner_matches(other["ranking_dated_owner"])
                payload["ranking_dated_owner"] = other["ranking_dated_owner"]
            elif change == "non_dated":
                payload["page"]["ranking_state"] = "current"
            elif change == "date":
                payload["page"]["ranking_snapshot_at"] = None
            else:
                engine._ranking_origin.invalidate()
                assert not engine.ranking_dated_owner_matches(payload["ranking_dated_owner"])
            before = ui_state(main)
            projected.clear()
            with monkeypatch.context() as scoped:
                scoped.setattr(present, "candidate_row", project)
                apply_table(payload)
            assert projected == [] and ui_state(main) == before, change
            if change != "expired":
                before_count = main._table_normal_admissions
                with monkeypatch.context() as scoped:
                    scoped.setattr(present, "candidate_row", project)
                    apply_table(valid)
                assert projected and main._table_normal_admissions == before_count + 1, change
                assert main._table_admitted_order == valid["request_receipt"], change
                projected.clear()


@pytest.mark.parametrize("outcome", ("current", "dated", "error", "unavailable", "unchanged"))
def test_unit_order_rejects_old_real_dated_owner_after_newer_global_outcome(published, monkeypatch, outcome):
    """Alter only the outcome envelope to isolate ordering, not core admission."""
    with native_window(published) as (main, engine, settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        apply_table = main._apply_table
        old = capture_dated(main, engine, settings, monkeypatch)
        newer = capture_dated(main, engine, settings, monkeypatch)
        assert old["ranking_dated_owner"] is not newer["ranking_dated_owner"]
        assert old["request_receipt"] < newer["request_receipt"]
        epoch = uuid4().hex
        monkeypatch.setattr(engine, "_ranking_epoch", epoch)
        assert engine.ranking_dated_owner_matches(old["ranking_dated_owner"])
        assert engine.ranking_dated_owner_matches(newer["ranking_dated_owner"])
        newer["ranking_epoch"] = newer["page"]["ranking_epoch"] = epoch
        if outcome != "dated":
            newer.pop("ranking_dated_owner")
            newer["page"].pop("ranking_dated_owner")
        if outcome in ("current", "unchanged"):
            newer["page"]["ranking_state"] = "current"
            if outcome == "unchanged":
                newer["unchanged"] = True
        elif outcome == "unavailable":
            newer["page"].update(
                ranking_state="unavailable", ranking_snapshot_at=None, run=None, rows=[], filtered=0, total=0
            )
            newer["rows"] = []
        elif outcome == "error":
            newer.pop("page")
            newer["error"] = "Synthetic owned table failure"
        apply_table(newer)
        assert main._table_admitted_order == newer["request_receipt"]
        assert main._table_normal_admissions == 1
        before = ui_state(main)
        apply_table(old)
        assert ui_state(main) == before


def test_distinct_real_dated_owners_keep_identical_signature_and_advance_only_admitted_order(published, monkeypatch):
    with native_window(published) as (main, engine, settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        apply_table = main._apply_table
        first = capture_dated(main, engine, settings, monkeypatch)
        apply_table(first)
        signature, rows = main.table_signature, list(main.visible_rows)
        assert engine.flush_writes(5)
        second = capture_dated(main, engine, settings, monkeypatch)
        assert first["ranking_dated_owner"] is not second["ranking_dated_owner"]
        assert not second["forced"]
        apply_table(second)
        assert main.table_signature == signature and main.visible_rows == rows
        assert main._table_admitted_order == second["request_receipt"]
        assert main._table_normal_admissions == 2


def test_refused_owner_does_not_disqualify_an_older_useful_dated_reply(published, monkeypatch):
    with native_window(published) as (main, engine, settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        apply_table = main._apply_table
        old = capture_dated(main, engine, settings, monkeypatch)
        refused = capture_dated(main, engine, settings, monkeypatch)
        refused["ranking_dated_owner"] = old["ranking_dated_owner"]
        before = ui_state(main)
        apply_table(refused)
        assert ui_state(main) == before
        apply_table(old)
        assert main._table_normal_admissions == 1
        assert main._table_admitted_order == old["request_receipt"]
        assert main._ranking_display_state == "dated"
