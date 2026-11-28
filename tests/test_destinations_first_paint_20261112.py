"""First-paint history stays independent of current admission and UI ownership."""

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from emerit import contribution, i18n, terms
from emerit.app import destinations_view, present, qt
from emerit.app import engine as engine_module
from emerit.app.jobs import Job
from emerit.storage import db, repo
from tests.test_destinations_reader_receipt_20261111 import published as published

pytest_plugins = ("tests.test_ship_roles_engine",)
_APP = None


def wait_for(predicate, seconds=8):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        QApplication.processEvents()
        if predicate():
            return
        time.sleep(0.002)
    assert predicate(), "Native worker did not reach the expected UI boundary"


@contextmanager
def native_window(published, spec=None):
    global _APP
    engine, settings, proof = published
    if spec is not None:
        engine.set_ui_state("candidates_filter", json.dumps(spec.as_dict()))
        # This scenario has an explicit column memory, not the unrelated legacy
        # first-opening notice which intentionally saves its old set of columns.
        engine.set_ui_state(
            destinations_view.COLUMNS_KEY, destinations_view.write_columns(destinations_view.DEFAULT_COLUMNS)
        )
        assert engine.flush_writes()
    _APP = QApplication.instance() or QApplication([])
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    drained = threading.Event()
    main.views.request("synthetic_drain", drained.set)
    wait_for(drained.is_set)
    assert main._global_admission is None
    try:
        yield main, engine, settings, proof
    finally:
        main.timer.stop()
        main.stop_views()
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


@contextmanager
def blocked_worker(worker):
    entered, release = threading.Event(), threading.Event()

    def pause():
        entered.set()
        assert release.wait(10)

    worker.request("synthetic_pause", pause)
    assert entered.wait(2)
    try:
        yield release
    finally:
        release.set()


def delay_prelude(main, monkeypatch):
    received = []
    apply = main._apply_table

    def receive(payload):
        if isinstance(payload, dict) and payload.get("prelude") is not None:
            received.append(payload)
        else:
            apply(payload)

    monkeypatch.setattr(main, "_apply_table", receive)
    return received, apply


def test_leaving_recap_interrupts_its_sql_and_keeps_destinations_and_writes_available(published, monkeypatch):
    with native_window(published) as (main, engine, settings, proof):
        squad = main.squad_page
        expected = engine.recap_for_ui(squad.period())["activity"]
        entered, release, interrupted = threading.Event(), threading.Event(), threading.Event()
        read = contribution.load_recap
        recap = engine.recap_for_ui
        interests = []

        def observe(*args, **kwargs):
            interests.append(kwargs["cancelled"])
            return recap(*args, **kwargs)

        def held_reader(conn, *args, **kwargs):
            if not entered.is_set():

                def hold_first_row():
                    entered.set()
                    return int(release.wait(10))

                conn.create_function("hold_recap", 0, hold_first_row)
                try:
                    conn.execute(
                        "WITH RECURSIVE n(x) AS (SELECT hold_recap() UNION ALL SELECT x+1 FROM n WHERE x<40000) "
                        "SELECT sum(x) FROM n"
                    ).fetchone()
                except sqlite3.OperationalError as exc:
                    if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                        interrupted.set()
                    raise
            return read(conn, *args, **kwargs)

        monkeypatch.setattr(contribution, "load_recap", held_reader)
        monkeypatch.setattr(engine, "recap_for_ui", observe)
        try:
            squad.stale = True
            main.tabs.setCurrentWidget(squad)
            wait_for(entered.is_set)
            squad.refresh(force=True)
            squad.refresh(force=True)
            assert not interests[0]()
            main.tabs.setCurrentWidget(main.candidates_page)
            main.refresh_candidates_table(force=True)
            wait_for(lambda: main._table_normal_admissions and main._ranking_display_state in ("current", "dated"))
            assert main._last_run["run_id"] == proof.run_id
            assert not release.is_set() and squad.stale
            engine._write("synthetic action", lambda conn: repo.set_meta(conn, "test:action", "saved")).result(3)
            with closing(db.connect_readonly(settings.db_path)) as reader:
                assert repo.get_meta(reader, "test:action") == "saved"
        finally:
            release.set()
        wait_for(interrupted.is_set)
        main.tabs.setCurrentWidget(squad)
        wait_for(lambda: squad.data == expected and bool(squad.personal_reports))
        assert set(squad.personal_reports) == {"powerplay", "bgs"}


def test_warm_page_reads_the_committed_table_during_publication_and_recovers(published, monkeypatch, caplog):
    from emerit.candidates import Candidate
    from tests.test_destinations import _publish_synthetic_ranking

    engine, settings, _ = published
    rows = [Candidate(80000 + n, f"Synthetic {n:03}", status="recommandable", distance_ly=10.0) for n in range(65)]
    _publish_synthetic_ranking(engine, monkeypatch, rows)
    with native_window((engine, settings, engine._ranking_publication.proof)) as (main, engine, settings, proof):
        main.set_row_limit(25)
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        main.tabs.setCurrentWidget(main.candidates_page)
        main.refresh_candidates_table(force=True)
        wait_for(lambda: main._table_normal_admissions and main._ranking_display_state in ("current", "dated"))
        main.set_candidate_page(1)
        wait_for(lambda: main.page_index == 1 and main._page_pending_previous is None)
        addresses = [row["system_address"] for row in main.visible_rows]
        assert len(addresses) == 25
        main.candidates_table.selectRow(2)
        selected = main._selected_candidate()["system_address"]
        held, release = threading.Event(), threading.Event()

        def hold_publication():
            with closing(db.connect(settings.db_path)) as writer, engine._job_lock:
                writer.execute("BEGIN IMMEDIATE")
                try:
                    held.set()
                    release.wait(12)
                finally:
                    writer.rollback()

        holder = threading.Thread(target=hold_publication)
        holder.start()
        try:
            assert held.wait(3)
            with caplog.at_level(logging.WARNING, logger=qt.__name__):
                main.refresh_candidates_table(force=True)
                wait_for(lambda: main._ranking_display_state == "historical")
            assert main._last_run["run_id"] == proof.run_id and main._ranking_snapshot_at == proof.snapshot_at
            assert [row["system_address"] for row in main.visible_rows] == addresses
            assert main.page_index == 1 and main._selected_candidate()["system_address"] == selected
            assert not release.is_set() and not main._global_admission["read_failed"]
            assert main._periodic_candidates_receipt is not None
            assert "Destinations read failed" not in caplog.text
            with monkeypatch.context() as broken_history:

                def failed(*_args, **_kwargs):
                    raise sqlite3.OperationalError("synthetic read error")

                broken_history.setattr(repo, "candidate_head_run", failed)
                main.refresh_candidates_table(force=True)
                wait_for(lambda: bool(main._table_error))
                assert main._global_admission["read_failed"] and main.page_index == 1
                assert [row["system_address"] for row in main.visible_rows] == addresses
                assert main._selected_candidate()["system_address"] == selected
        finally:
            release.set()
            holder.join(5)
        main.refresh_candidates_table(force=True)
        wait_for(lambda: main._ranking_display_state in ("current", "dated"))
        assert [row["system_address"] for row in main.visible_rows] == addresses
        assert main.page_index == 1 and main._selected_candidate()["system_address"] == selected


def test_busy_first_publication_distinguishes_an_empty_head_from_a_failed_read(owner, monkeypatch):
    engine, settings, _ = owner
    with native_window((engine, settings, None)) as (main, engine, _settings, _proof):
        with engine._job_lock:
            main.refresh_candidates_table(force=True)
            wait_for(lambda: main._table_normal_admissions == 1)
            assert main._empty_inputs["ranking_head_presence"] == "absent"
            assert not main._global_admission["read_failed"]

            def failed(*_args, **_kwargs):
                raise sqlite3.OperationalError("synthetic read error")

            monkeypatch.setattr(repo, "candidate_head_run", failed)
            main.refresh_candidates_table(force=True)
            wait_for(lambda: main._table_normal_admissions == 2)
            assert main._empty_inputs.get("ranking_head_presence") != "absent" and main._global_admission["read_failed"]
            assert main._table_error == qt.tr("Lecture impossible")


@pytest.mark.parametrize("language", ("fr", "en"))
def test_history_is_painted_before_writer_lock_release_on_existing_worker(published, monkeypatch, caplog, language):
    before, client = i18n.capture_interface(), terms.current()
    assert i18n.preview(language)
    terms.install(language)
    try:
        engine, settings, _proof = published
        engine.apply_game_terms()
        job = Job("candidates", "Synthetic first-paint language", engine._job_candidates)
        assert engine.scheduler.run_job(job) == "ok"
        published = engine, settings, engine._ranking_publication.proof
        with native_window(published) as (main, engine, _settings, proof):
            main._restore_filter(present.CandidateFilter(hide_excluded=False))
            writes, projected = [], []
            persist = main._persist
            project = present.historical_candidate_row
            ui_thread = threading.get_ident()

            def record_write(key, value):
                writes.append(key)
                persist(key, value)

            def project_on_ui(*args, **kwargs):
                projected.append(threading.get_ident())
                assert threading.get_ident() == ui_thread
                return project(*args, **kwargs)

            monkeypatch.setattr(main, "_persist", record_write)
            monkeypatch.setattr(present, "historical_candidate_row", project_on_ui)
            held, release = threading.Event(), threading.Event()

            def hold_writer():
                with engine._job_lock:
                    held.set()
                    assert release.wait(10)

            holder = threading.Thread(target=hold_writer)
            holder.start()
            assert held.wait(2)
            try:
                with caplog.at_level(logging.WARNING, logger=qt.__name__):
                    main.refresh_candidates()
                    main.tabs.setCurrentWidget(main.candidates_page)
                    wait_for(lambda: getattr(main, "_ranking_display_state", None) == "historical")
                assert holder.is_alive() and not release.is_set()
                assert len(main.visible_rows) == 9
                assert main._last_run["run_id"] == proof.run_id
                assert main._ranking_snapshot_at == proof.snapshot_at
                assert main._table_normal_admissions == 0
                assert main._columns_unsaved
                assert "candidates_filter" not in writes and destinations_view.COLUMNS_KEY not in writes
                assert projected and set(projected) == {ui_thread}
                assert "Destinations read failed" not in caplog.text
                assert main.freshness.text() == qt.tr("Résultat précédent · réglages non vérifiés")
                main.candidates_table.selectRow(0)
                selected = main._selected_candidate()["system_address"]
            finally:
                release.set()
                holder.join(3)
            wait_for(lambda: getattr(main, "_ranking_display_state", None) in ("current", "dated"))
            assert main._table_normal_admissions > 0
            assert main._selected_candidate()["system_address"] == selected
    finally:
        i18n.restore_interface(before)
        terms.install(client)


@pytest.mark.parametrize("radius", (100.6, 200000.7))
def test_first_sql_uses_native_restored_visible_filters_without_saving(published, monkeypatch, radius):
    spec = present.CandidateFilter(
        hide_excluded=False,
        power_not="Former power",
        state="Stronghold",
        method="laser",
        doing="sell_mined_resources",
        max_distance=radius,
        price_min=-4,
        pad_min="not-a-pad",
        search="a search must not survive reopening",
    )
    with native_window(published, spec) as (main, engine, _settings, _proof):
        assert main.pending_filter is not None
        effective = main._current_filter()
        assert effective.power_not == engine.power
        assert effective.max_distance == (101 if radius < 100000 else 100000)
        assert effective.search == "" and effective.pad_min is None
        assert main.state_filter.currentText() == terms.term("pp_state", "Stronghold")
        assert main.method_filter.currentText() == present.method_name("laser")
        assert main.doing_filter.text() == present.activity_short(spec.doing) + " ▾"
        assert main.doing_filter._items == []
        calls, writes = [], []
        read = engine_module.views.candidates_page

        def observe(connection, actual, sort, limit, **kwargs):
            calls.append(actual)
            return read(connection, actual, sort, limit, **kwargs)

        monkeypatch.setattr(engine_module.views, "candidates_page", observe)
        monkeypatch.setattr(main, "_persist", lambda key, _value: writes.append(key))
        with blocked_worker(main.views):
            main.tabs.setCurrentWidget(main.candidates_page)
            wait_for(lambda: main._global_admission is not None)
            assert calls == [effective]
            assert main.pending_filter is not None
            assert "candidates_filter" not in writes and destinations_view.COLUMNS_KEY not in writes


def test_unknown_saved_choices_keep_their_keys_without_inventing_statistics(published):
    spec = present.CandidateFilter(
        state="synthetic_legacy_state", method="synthetic_legacy_method", doing="synthetic_legacy_activity"
    )
    with native_window(published, spec) as (main, _engine, _settings, _proof):
        restored = main._ui_filter()
        assert (restored.state, restored.method, restored.doing) == (spec.state, spec.method, spec.doing)
        assert main.method_filter.currentText() == present.method_name(spec.method)
        assert main.doing_filter.text() == present.activity_short(spec.doing) + " ▾"
        assert main.doing_filter._items == []


@pytest.mark.parametrize("outcome", ("current", "error", "unavailable", "fallback"))
def test_any_admitted_normal_result_defeats_a_later_prelude_receipt(published, monkeypatch, outcome):
    with native_window(published) as (main, engine, _settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        delayed, apply = delay_prelude(main, monkeypatch)
        with blocked_worker(main._view_worker("table")) as release:
            # The normal receipt is older than the prelude receipt. Its actual
            # admission, not request order, must win after dispatch of history.
            main.refresh_candidates_table(force=True)
            normal_receipt = main._table_request_seq
            main.tabs.setCurrentWidget(main.candidates_page)
            wait_for(lambda: bool(delayed))
            old = delayed[0]
            assert old["request_receipt"] > normal_receipt
            assert "cells" not in old and old["projection_pending"]
            assert engine.ranking_epoch_matches(old["ranking_epoch"])
            if outcome in ("error", "fallback"):

                def fail(*_args, **_kwargs):
                    raise RuntimeError("synthetic normal read failure")

                monkeypatch.setattr(engine, "candidates_page", fail)
                if outcome == "error":
                    monkeypatch.setattr(engine, "historical_candidates_page", fail)
            elif outcome == "unavailable":
                engine._write(
                    "synthetic proof refusal", lambda conn: conn.execute("UPDATE candidate_runs SET parameters = '{}'")
                ).result(5)
            release.set()
            wait_for(lambda: main._table_normal_admissions == 1)
            received = dict(main._global_admission)
            rows, error, signature = list(main.visible_rows), main._table_error, main.table_signature
            if outcome in ("error", "fallback"):
                assert received["read_failed"]
                if outcome == "fallback":
                    assert received["state"] == "historical"
                    assert main.freshness.text() == qt.tr("Résultat précédent · vérification indisponible")
            else:
                assert received["state"] in (("unavailable",) if outcome == "unavailable" else ("current", "dated"))
            apply(old)
            assert main._global_admission == received
            assert main.visible_rows == rows and main._table_error == error and main.table_signature == signature
            assert main._table_normal_admissions == 1


def test_prelude_does_not_disqualify_an_older_useful_normal_poll(published):
    with native_window(published) as (main, _engine, _settings, _proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        with blocked_worker(main._view_worker("table")) as release:
            main.refresh_candidates_table(force=True)
            normal_receipt = main._table_request_seq
            main.tabs.setCurrentWidget(main.candidates_page)
            wait_for(lambda: main._global_admission is not None)
            assert main._ranking_display_state == "historical"
            assert main._table_admitted_order > normal_receipt
            release.set()
            wait_for(lambda: main._table_normal_admissions == 1)
            assert main._ranking_display_state in ("current", "dated")
            assert main._table_admitted_order == normal_receipt


@pytest.mark.parametrize(
    "change", ("filter_aba", "terms_aba", "interface_aba", "screen_aba", "base", "epoch", "local", "close")
)
def test_obsolete_prelude_is_refused_before_projection(published, monkeypatch, change):
    with native_window(published) as (main, engine, settings, _proof):
        delayed, apply = delay_prelude(main, monkeypatch)
        with blocked_worker(main.views):
            main.tabs.setCurrentWidget(main.candidates_page)
            wait_for(lambda: bool(delayed))
            old = delayed[0]
            if change == "filter_aba":
                previous = main.distance_filter.value()
                main.distance_filter.setValue(previous + 1)
                main.distance_filter.setValue(previous)
            elif change == "terms_aba":
                previous = terms.current()
                terms.install("en" if previous == "fr" else "fr")
                main.on_terms_changed()
                terms.install(previous)
                main.on_terms_changed()
            elif change == "screen_aba":
                main.tabs.setCurrentWidget(main.rules_page)
                main.tabs.setCurrentWidget(main.candidates_page)
            elif change == "interface_aba":
                # Interface language is not a live MainWindow setting. Exercise
                # captured-context invalidation at the existing refresh boundary.
                interface = i18n.capture_interface()
                client = terms.current()
                try:
                    assert i18n.preview("en" if interface.code == "fr" else "fr")
                    main._request_first_paint()
                finally:
                    i18n.restore_interface(interface)
                main._request_first_paint()
                assert terms.current() == client
                assert engine.ranking_prose().key == old["prose_context"].key
                assert main._first_paint_token != old["prelude"].opening_token
            elif change == "base":
                # A different captured database owner is enough to refuse; this
                # test never opens or creates that second synthetic path.
                engine.settings = replace(settings, data_dir=settings.data_dir / "synthetic_other_database")
                assert engine.settings.db_path != old["prelude"].database
            elif change == "epoch":
                previous = engine._reference_override
                engine.set_reference_system("Alpha")
                engine.set_reference_system(previous)
                assert engine.reference_system == old["reference"]
                assert not engine.ranking_epoch_matches(old["ranking_epoch"])
            elif change == "local":
                main._local_running = True
            else:
                main.quitting = True
            monkeypatch.setattr(
                present, "historical_candidate_row", lambda *_a, **_k: pytest.fail("Rejected history was projected")
            )
            try:
                apply(old)
            finally:
                engine.settings = settings
            assert main._global_admission is None and not main.visible_rows
            assert main._table_normal_admissions == 0
            main._local_running = main.quitting = False


def test_choices_error_before_opening_survives_until_a_valid_normal_response(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, _proof):
        choices, history = engine.candidate_choices, engine.historical_candidates_page
        entered, release = threading.Event(), threading.Event()
        reads = []

        def failed_choices():
            raise RuntimeError("synthetic choices failure")

        def failed_history(*_args, **_kwargs):
            reads.append(threading.current_thread())
            entered.set()
            assert release.wait(10)
            raise RuntimeError("synthetic fallback failure")

        monkeypatch.setattr(engine, "candidate_choices", failed_choices)
        monkeypatch.setattr(engine, "historical_candidates_page", failed_history)
        try:
            main.refresh_candidates()
            wait_for(lambda: entered.is_set() and main._table_error == "synthetic choices failure")
            assert main._global_admission is None and main._table_normal_admissions == 0
            main.tabs.setCurrentWidget(main.candidates_page)
            main._request_first_paint()
            drained = threading.Event()
            main.local_ranking_views.request("synthetic_error_drain", drained.set)
            wait_for(drained.is_set)
            assert len(reads) == 1 and reads[0] is not threading.current_thread()
            assert main._table_error == "synthetic choices failure"
            assert main._global_admission is None and main._table_normal_admissions == 0
        finally:
            release.set()
        wait_for(lambda: main._table_normal_admissions == 1)
        assert main._table_error == "synthetic fallback failure"
        assert main._global_admission["read_failed"]
        monkeypatch.setattr(engine, "candidate_choices", choices)
        monkeypatch.setattr(engine, "historical_candidates_page", history)
        main.refresh_candidates()
        wait_for(lambda: main._table_normal_admissions == 2)
        assert main._ranking_display_state in ("current", "dated")
        assert main._table_error is None and not main._global_admission["read_failed"]


def test_choices_failure_after_prelude_is_visible_while_fallback_is_pending(published, monkeypatch):
    with native_window(published) as (main, engine, _settings, proof):
        main._restore_filter(present.CandidateFilter(hide_excluded=False))
        main.tabs.setCurrentWidget(main.candidates_page)
        wait_for(lambda: main._global_admission is not None)
        assert main._ranking_display_state == "historical"
        assert main.freshness.text() == qt.tr("Résultat précédent · réglages non vérifiés")
        assert main._table_normal_admissions == 0
        received, rows = dict(main._global_admission), list(main.visible_rows)
        assert not received["read_failed"] and rows
        choices, history = engine.candidate_choices, engine.historical_candidates_page
        entered, release = threading.Event(), threading.Event()

        def failed_choices():
            raise RuntimeError("synthetic choices failure after first paint")

        def delayed_history(*args, **kwargs):
            entered.set()
            assert release.wait(10)
            return history(*args, **kwargs)

        monkeypatch.setattr(engine, "candidate_choices", failed_choices)
        monkeypatch.setattr(engine, "historical_candidates_page", delayed_history)
        try:
            main.refresh_candidates()
            wait_for(lambda: entered.is_set() and bool(main._table_error))
            assert main._table_error == "synthetic choices failure after first paint"
            assert main._ranking_display_state == "historical" and main.visible_rows == rows
            assert main._ranking_snapshot_at == proof.snapshot_at
            assert main.freshness.text() == qt.tr("Résultat précédent · vérification indisponible")
            assert main._freshness_style == qt.theme.chip_style(qt.theme.color("warn"))
            assert main._global_admission == received and main._table_normal_admissions == 0
        finally:
            release.set()
        wait_for(lambda: main._table_normal_admissions == 1)
        assert main._ranking_display_state == "historical" and main._global_admission["read_failed"]
        assert main.freshness.text() == qt.tr("Résultat précédent · vérification indisponible")
        monkeypatch.setattr(engine, "candidate_choices", choices)
        monkeypatch.setattr(engine, "historical_candidates_page", history)
        main.refresh_candidates()
        wait_for(lambda: main._table_normal_admissions == 2)
        assert main._ranking_display_state in ("current", "dated")
        assert main._table_error is None and not main._global_admission["read_failed"]


@pytest.mark.parametrize("invalid", ("proof", "date", "read_error"))
def test_unavailable_first_history_is_silent_and_not_polled_again(published, monkeypatch, caplog, invalid):
    with native_window(published) as (main, engine, _settings, _proof):
        if invalid == "proof":
            engine._write(
                "synthetic missing proof", lambda conn: conn.execute("UPDATE candidate_runs SET parameters = '{}'")
            ).result(5)
        elif invalid == "date":
            engine._write(
                "synthetic missing capture date",
                lambda conn: conn.execute(
                    "UPDATE candidate_runs SET parameters = json_set(parameters, ?, '')",
                    (f"$.{repo.CANDIDATE_PROOF_PARAMETER}.snapshot_at",),
                ),
            ).result(5)
        history = engine.historical_candidates_page
        calls = []

        def read(*args, **kwargs):
            calls.append(True)
            if invalid == "read_error":
                raise RuntimeError("synthetic history read error")
            return history(*args, **kwargs)

        monkeypatch.setattr(engine, "historical_candidates_page", read)
        delayed, apply = delay_prelude(main, monkeypatch)
        with blocked_worker(main.views), caplog.at_level(logging.WARNING, logger=qt.__name__):
            main.tabs.setCurrentWidget(main.candidates_page)
            wait_for(lambda: bool(delayed))
            if invalid in ("proof", "date"):
                assert delayed[0]["page"]["ranking_state"] == "unavailable"
            apply(delayed[0])
            main._request_first_paint()
            main._request_first_paint()
            assert calls == [True]
            assert main._global_admission is None and not main.visible_rows
            assert not getattr(main, "_table_error", None)
            assert "Destinations read failed" not in caplog.text


def test_empty_base_waits_for_native_first_use_explanation(owner, monkeypatch):
    engine, settings, _requests = owner
    with native_window((engine, settings, None)) as (main, _engine, _settings, _proof):
        delayed, apply = delay_prelude(main, monkeypatch)
        with blocked_worker(main.views) as release:
            main.refresh_candidates()
            main.tabs.setCurrentWidget(main.candidates_page)
            wait_for(lambda: bool(delayed))
            assert delayed[0]["page"]["ranking_state"] == "unavailable"
            apply(delayed[0])
            assert main._global_admission is None
            release.set()
            wait_for(lambda: main._table_normal_admissions > 0)
            assert not main.visible_rows
            assert main._empty_inputs["ranking_head_presence"] == "absent"
            assert main._empty_inputs["known_systems"] == 0
