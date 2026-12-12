"""Historical facts survive read failures without becoming current advice."""

import logging
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from emerit import i18n, ranking_admission, ship_role_reader, terms
from emerit.app import present, qt
from emerit.app.jobs import Job
from tests.test_destinations_reader_receipt_20261111 import published  # noqa: F401

pytest_plugins = ("tests.test_ship_roles_engine",)
_APP = None


@pytest.fixture
def window(published):  # noqa: F811
    global _APP
    engine, settings, proof = published
    _APP = QApplication.instance() or QApplication([])
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    main._restore_filter(present.CandidateFilter(hide_excluded=False))
    main.refresh_candidates_table(force=True)
    try:
        yield main, engine, proof
    finally:
        main.timer.stop()
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()


def test_historical_cells_use_saved_facts_without_current_score_or_rules(monkeypatch):
    monkeypatch.setattr(present, "fmt_score", lambda *_a, **_k: pytest.fail("Current score formatter called"))
    row = {
        "rank": 3,
        "system_name": "Synthetic archived system",
        "merits_per_hour_est": 1234,
        "distance_ly": 15.5,
        "best_activity": "sell_mined_resources",
        "best_commodity": "platinum",
        "status": "possible",
        "reasons": ["Stored explanation"],
    }
    cells = dict(zip(present.COLUMN_KEYS, present.historical_candidate_row(row, terms_code="en"), strict=True))
    assert cells["score"] == present.amount_text(1234)
    assert cells["distance"] == present.amount_text(15.5)
    assert cells["doing"] and cells["doing"] != "sell_mined_resources"
    assert cells["notes"] == "Stored explanation"
    assert cells["per_ton"] == "-" and cells["demand"] == "-"
    context = present.historical_ranking_context({"power": "Synthetic power", "reference_system": "Saved origin"})
    assert "Synthetic power" in context and "Saved origin" in context


def test_estimate_source_label_fits_in_destinations(published, tmp_path):  # noqa: F811
    from tests.test_d419_mining_targets_scope import MINING, _case

    global _APP
    engine, settings, _proof = published
    _APP = QApplication.instance() or QApplication([])
    app = _APP
    previous_language, previous_palette = i18n.current(), app.palette()
    try:
        for language in ("fr", "en"):
            i18n.install(language)
            for dark in (False, True):
                palette = QPalette(previous_palette)
                palette.setColor(QPalette.ColorRole.Window, QColor("#202124" if dark else "#f4f4f4"))
                palette.setColor(QPalette.ColorRole.Base, QColor("#282828" if dark else "#ffffff"))
                palette.setColor(QPalette.ColorRole.AlternateBase, QColor("#303030" if dark else "#f4f4f4"))
                palette.setColor(QPalette.ColorRole.Button, QColor("#303030" if dark else "#f4f4f4"))
                palette.setColor(QPalette.ColorRole.ButtonText, QColor("#f4f4f4" if dark else "#151515"))
                palette.setColor(QPalette.ColorRole.Text, QColor("#f4f4f4" if dark else "#151515"))
                palette.setColor(QPalette.ColorRole.WindowText, QColor("#f4f4f4" if dark else "#151515"))
                app.setPalette(palette)
                main = qt.MainWindow(engine, settings)
                main.timer.stop()
                try:
                    main.show_destinations()
                    main.set_columns({"system", "score", "doing"}, persist=False)
                    main._user_widths = {}
                    rows = []
                    for branch in ("historical", "ratio", "single_price"):
                        candidate, evidence = _case(branch)
                        candidate = deepcopy(candidate)
                        candidate.update(
                            evidence=evidence, best_activity=MINING, merits_per_hour_est=0.0, score_confidence="C"
                        )
                        rows.append(candidate)
                    for width in (944, 1520, 1920):
                        main.resize(width, 850)
                        main.show()
                        app.processEvents()
                        cells = [present.candidate_row(row, lang=i18n.lang(language)) for row in rows]
                        main.visible_rows = rows
                        main._table_cells = cells
                        main._table_tips = [[None] * len(present.COLUMN_KEYS) for _ in rows]
                        main.candidates_table.setRowCount(len(rows))
                        main._fill_candidate_columns(
                            [present.COLUMN_INDEX[key] for key in ("system", "score", "doing")]
                        )
                        main._fit_key = None
                        main._fit_candidate_columns(cells)
                        app.processEvents()
                        score_column = present.COLUMN_INDEX["score"]
                        items = [main.candidates_table.item(i, score_column) for i in range(len(rows))]
                        assert all(item is not None for item in items)
                        assert [item.text().split(" · ")[-1] for item in items] == (
                            ["panier", "ratio", "prix seul"]
                            if language == "fr"
                            else ["basket", "ratio", "target price"]
                        )
                        assert main.candidates_table.columnWidth(score_column) >= max(
                            main.candidates_table.fontMetrics().horizontalAdvance(item.text()) for item in items
                        )
                        assert main.grab().save(str(tmp_path / f"{language}-{dark}-{width}.png"))
                finally:
                    main.close()
                    main.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    app.processEvents()
    finally:
        i18n.install(previous_language)
        app.setPalette(previous_palette)


def test_old_mining_policy_visibly_suspends_sort_and_lead_filter_until_recalculation(window, monkeypatch):
    main, _engine, _proof = window
    version = ranking_admission.MINING_POLICY_VERSION
    main.sort_spec = (("score", True),)
    main.doing_filter.set_value("sell_mined_resources")
    monkeypatch.setattr(ranking_admission, "MINING_POLICY_VERSION", version + 1)
    main.refresh_candidates_table(force=True, historical_reason=("table", "role_source_changed"))
    assert main._legacy_mining_history()
    assert not main.doing_filter.isEnabled() and not main.sort_box.isEnabled()
    assert not main.candidates_table.horizontalHeader().sectionsClickable()
    assert "alphabétique" in main.sort_label.text()
    assert not main.sort_chips and main.engine_order_button.isHidden()
    assert not main._table_tints
    assert all(
        "▲" not in main.candidates_table.horizontalHeaderItem(i).text()
        and "▼" not in main.candidates_table.horizontalHeaderItem(i).text()
        for i in range(main.candidates_table.columnCount())
    )
    before = main.sort_spec
    main.on_header_clicked(present.COLUMN_INDEX["score"])
    assert main.sort_spec == before
    monkeypatch.setattr(ranking_admission, "MINING_POLICY_VERSION", version)
    main.refresh_candidates_table(force=True)
    assert not main._legacy_mining_history()
    assert main.doing_filter.isEnabled() and main.sort_box.isEnabled()
    assert main.candidates_table.horizontalHeader().sectionsClickable()


def test_read_diagnostics_deduplicate_an_entire_failure_episode(caplog):
    owner = SimpleNamespace()
    outcomes = [
        {"read_failure": {"stage": "table", "reason": "role_source_changed", "fallback": "failed"}},
        {
            "read_failure": {"stage": "admission", "reason": "owner_generation_changed", "fallback": "received"},
            "page": {"ranking_state": "historical"},
        },
    ]
    with caplog.at_level(logging.INFO, logger=qt.__name__):
        for _ in range(4):
            for payload in outcomes:
                qt.MainWindow._record_table_read_outcome(owner, payload)
        assert len(caplog.records) == 2
        qt.MainWindow._record_table_read_outcome(owner, {"page": {"ranking_state": "unavailable"}})
        assert len(caplog.records) == 2
        qt.MainWindow._record_table_read_outcome(owner, {"page": {"ranking_state": "dated"}})
        assert len(caplog.records) == 3 and "recovered" in caplog.records[-1].message
        qt.MainWindow._record_table_read_outcome(owner, outcomes[0])
        assert len(caplog.records) == 4
        qt.MainWindow._record_table_read_outcome(
            owner,
            {"read_failure": {"stage": "private stage", "reason": "private value", "fallback": "private fallback"}},
        )
    assert "private" not in caplog.text
    assert qt._table_read_reason(ship_role_reader.RoleReadFailure("role_source_changed")) == "role_source_changed"
    assert qt._table_read_reason(ValueError("private exception")) == "read_error"


@pytest.mark.parametrize("interface", ("fr", "en"))
@pytest.mark.parametrize("client", ("fr", "en"))
def test_historical_state_help_is_a_glossary_without_current_rules(monkeypatch, interface, client):
    before = i18n.capture_interface()
    try:
        assert i18n.preview(interface)
        monkeypatch.setattr(present, "candidate_column_help", lambda *_a: pytest.fail("Current rule headers used"))
        helps = present.historical_candidate_column_help(terms_code=client)
        warning = present.tr("Valeur conservée du calcul précédent ; réglages actuels non vérifiés.")
        names = {
            "fr": "Exploité, Consolidé, Défendu, Inoccupé",
            "en": "Exploited, Fortified, Stronghold, Unoccupied",
        }[client]
        assert len(helps) == len(present.COLUMN_KEYS)
        header = helps[present.COLUMN_INDEX["state"]]
        assert names in header and header.endswith("\n" + warning)
        assert (
            "Les noms d’état du tableau utilisent la langue des termes du calcul précédent si elle est connue,"
            " sinon le réglage actuel."
            if interface == "fr"
            else "State names in the table use the previous calculation's Game terms language if known;"
            " otherwise, they use the current setting."
        ) in header
        assert all(text == warning for key, text in zip(present.COLUMN_KEYS, helps, strict=True) if key != "state")
        assert "exclu" not in header.casefold() and "bonus" not in header.casefold()
    finally:
        i18n.restore_interface(before)


def test_historical_state_help_changes_language_without_relabelling_saved_cells(window, monkeypatch):
    main, engine, _proof = window
    original = engine.candidates_page

    def fail(*_args, **_kwargs):
        raise ship_role_reader.RoleReadFailure("role_source_changed")

    previous_run = None
    for saved, chosen in (("fr", "en"), ("en", "fr")):
        main.terms_box.setCurrentIndex(main.terms_box.findData(saved))
        main.flush_pending()
        engine.flush_writes()
        assert engine.scheduler.run_job(Job("candidates", "Synthetic ranking", engine._job_candidates)) == "ok"
        main.refresh_candidates()
        main.refresh_candidates_table(force=True)
        assert main._ranking_display_state in ("current", "dated")
        run_id = main._last_run["run_id"]
        assert run_id != previous_run
        previous_run = run_id
        monkeypatch.setattr(engine, "candidates_page", fail)
        main.refresh_candidates_table(force=True)
        assert main._ranking_display_state == "historical"
        state = present.COLUMN_INDEX["state"]
        cells = [main.candidates_table.item(row, state).text() for row in range(len(main.visible_rows))]
        assert any(row.get("powerplay_state") for row in main.visible_rows)
        assert cells == [
            terms.term("pp_state", row["powerplay_state"], saved) if row.get("powerplay_state") else "-"
            for row in main.visible_rows
        ]
        rows = [dict(row) for row in main.visible_rows]
        with monkeypatch.context() as blocked:
            blocked.setattr(present, "candidate_column_help", lambda *_a: pytest.fail("Current rule headers used"))
            blocked.setattr(engine, "reference_info", lambda: pytest.fail("Historical page asked for current origin"))
            blocked.setattr(engine, "known_systems", lambda: pytest.fail("Historical page asked for current inventory"))
            main.terms_box.setCurrentIndex(main.terms_box.findData(chosen))
            main.flush_pending()
            engine.flush_writes()
            main.refresh_candidates_table(force=True)
            assert terms.current() == chosen
            assert main._ranking_display_state == "historical" and main._last_run["run_id"] == run_id
            assert main.visible_rows == rows
            assert [main.candidates_table.item(row, state).text() for row in range(len(rows))] == cells
            assert (
                main.candidates_table.horizontalHeaderItem(state).toolTip()
                == present.historical_candidate_column_help(terms_code=chosen)[state]
            )
        monkeypatch.setattr(engine, "candidates_page", original)
        assert engine.scheduler.run_job(Job("candidates", "Synthetic ranking", engine._job_candidates)) == "ok"
        main.refresh_candidates()
        main.refresh_candidates_table(force=True)
        assert main._ranking_display_state in ("current", "dated")
        assert (
            main.candidates_table.horizontalHeaderItem(state).toolTip()
            == present.candidate_column_help(main.rules)[state]
        )


def test_activity_change_clears_old_rows_before_worker_and_returns_to_full_ranking(window, monkeypatch):
    main, engine, _ = window
    assert any(row["best_activity"] == "sell_mined_resources" for row in main.visible_rows)
    held = []
    current = engine.set_profile(activities={"bounty_hunting"})
    current["handle"].result(5)
    with monkeypatch.context() as patch:
        patch.setattr(main, "_request_view", lambda name, compute, apply: held.append((name, compute, apply)))
        main._profile_applied(current)
        assert main.page_index == 0 and not main.visible_rows and not main.candidates_table.rowCount()
    _, compute, apply = next(item for item in reversed(held) if item[0] == "table")
    apply(compute())
    assert main._ranking_display_state == "historical"
    assert main._historical_context["activity_preview"]
    assert all(row["best_activity"] == "bounty_hunting" for row in main.visible_rows)
    assert main.local_global_status.text().startswith(("Aperçu", "Preview"))
    assert not main._page_context_pending
    assert engine.scheduler.run_job(Job("candidates", "Synthetic", engine._job_candidates)) == "ok"
    main.refresh_candidates_table(force=True)
    assert main._ranking_display_state == "current" and main.visible_rows
    assert not any(row["best_activity"] == "sell_mined_resources" for row in main.visible_rows)
    assert not main.local_global_status.text().startswith(("Aperçu", "Preview"))


def test_empty_activity_preview_uses_normal_refresh_until_the_selection_changes(window):
    main, engine, _ = window
    change = engine.set_profile(activities={"scan_datalinks"})
    change["handle"].result(5)
    main._profile_applied(change)
    assert main._ranking_display_state == "historical" and not main.visible_rows
    assert main._empty_inputs["activity_preview"]
    assert not main.next_page_button.isEnabled()
    assert main._global_admission["previous_context_page"]
    assert main._periodic_candidates_receipt is not None
    engine.set_profile(activities={"bounty_hunting"})["handle"].result(5)
    assert main._periodic_candidates_due()


def test_real_table_falls_back_once_and_keeps_historical_selection(window, monkeypatch):
    main, engine, proof = window
    assert main._ranking_display_state in ("current", "dated") and len(main.visible_rows) == 9
    main.candidates_table.selectRow(0)
    selected = main._selected_candidate()["system_address"]
    original = engine.candidates_page
    calls = []

    def fail(*_args, **_kwargs):
        calls.append(True)
        raise ship_role_reader.RoleReadFailure("role_source_changed")

    monkeypatch.setattr(engine, "candidates_page", fail)
    monkeypatch.setattr(engine, "reference_info", lambda: pytest.fail("Historical page asked for current origin"))
    monkeypatch.setattr(engine, "known_systems", lambda: pytest.fail("Historical page asked for current inventory"))
    monkeypatch.setattr(present, "candidate_column_help", lambda *_a: pytest.fail("Current rule headers used"))
    main.refresh_candidates_table(force=True)
    assert calls == [True]
    assert main._ranking_display_state == "historical" and len(main.visible_rows) == 9
    assert main._ranking_snapshot_at == proof.snapshot_at
    assert main._selected_candidate()["system_address"] == selected
    assert main._last_run["run_id"] == proof.run_id
    assert main._historical_context["ship_configuration_recorded"] is True
    assert any((row.get("evidence") or {}).get("activity_ships") for row in main.visible_rows)
    assert main._table_error is None
    assert main.local_global_status.isHidden() is False
    assert main.freshness.text() == qt.tr("Résultat précédent · vérification indisponible")
    main.refresh_candidates_table(force=True)
    assert len(calls) == 2 and main._ranking_display_state == "historical"
    assert main._selected_candidate()["system_address"] == selected
    monkeypatch.setattr(engine, "candidates_page", original)


def test_choices_failure_requests_history_directly_without_a_second_current_read(window, monkeypatch):
    main, engine, proof = window
    monkeypatch.setattr(engine, "candidates_page", lambda *_a, **_k: pytest.fail("Repeated current read"))
    monkeypatch.setattr(engine, "market_selection_stamp", lambda: pytest.fail("Historical request reopened selection"))
    main._apply_choices(ship_role_reader.RoleReadFailure("role_source_changed"))
    assert main._ranking_display_state == "historical"
    assert main._last_run["run_id"] == proof.run_id and len(main.visible_rows) == 9
    assert main._global_admission["state"] == "historical"


def test_failed_historical_attempt_is_not_retried(window, monkeypatch):
    main, engine, _proof = window
    calls = []

    def fail_current(*_args, **_kwargs):
        raise ship_role_reader.RoleReadFailure("role_source_changed")

    def fail_history(*_args, **_kwargs):
        calls.append(True)
        raise RuntimeError("synthetic historical read failure")

    monkeypatch.setattr(engine, "candidates_page", fail_current)
    monkeypatch.setattr(engine, "historical_candidates_page", fail_history)
    main.refresh_candidates_table(force=True)
    assert calls == [True]
    assert main._table_error == "synthetic historical read failure"


def test_refused_historical_page_never_reads_current_origin_or_inventory(window, monkeypatch):
    main, engine, _proof = window
    history_calls = []
    historical_page = engine.historical_candidates_page

    def observe_history(*args, **kwargs):
        history_calls.append(True)
        return historical_page(*args, **kwargs)

    monkeypatch.setattr(engine, "historical_candidates_page", observe_history)
    # Remove the native proof, leaving the stored rows: it must not become history.
    engine._write(
        "synthetic missing proof", lambda conn: conn.execute("UPDATE candidate_runs SET parameters = '{}'")
    ).result(5)
    monkeypatch.setattr(engine, "reference_info", lambda: pytest.fail("Refusal asked for current origin"))
    monkeypatch.setattr(engine, "known_systems", lambda: pytest.fail("Refusal asked for current inventory"))
    main.refresh_candidates_table(force=True, historical_reason=("table", "role_source_changed"))
    assert main._ranking_display_state == "unavailable" and not main.visible_rows
    assert history_calls == [True]
    # A present unproved head still takes the autonomous historical path.
    page = engine.candidates_page(main._current_filter(), main.sort_spec, main.row_limit)
    assert page["ranking_state"] == "unavailable" and page["ranking_head_presence"] == "present"
    main.refresh_candidates_table(force=True)
    assert history_calls == [True, True]
    assert main._ranking_display_state == "unavailable" and not main.visible_rows


def test_historical_request_order_and_origin_filters_remain_owned(window):
    main, engine, _proof = window
    spec = main._current_filter()
    columns = qt.destinations_view.shown_columns(main.candidate_columns, mining=main._mining())
    main._table_request_seq += 1
    old = main._compute_table(
        spec,
        main.sort_spec,
        main.row_limit,
        True,
        prose=engine.ranking_prose(),
        receipt=main._table_request_seq,
        columns=columns,
        historical_reason=("table", "role_source_changed"),
        filter_at=main._page_filter_time,
    )
    assert old["page"]["ranking_state"] == "historical"
    # A newer request owns the paint; an older historical response cannot replace it.
    main._table_request_seq += 1
    newer = main._compute_table(
        spec,
        main.sort_spec,
        main.row_limit,
        True,
        prose=engine.ranking_prose(),
        receipt=main._table_request_seq,
        columns=columns,
        historical_reason=("table", "role_source_changed"),
        filter_at=main._page_filter_time,
    )
    main._apply_table(newer)
    order = main._table_admitted_order
    assert order == newer["request_receipt"] and main._ranking_display_state == "historical"
    main._apply_table(old)
    assert main._table_admitted_order == order
    assert main._ranking_display_state == "historical"
    main._restore_filter(present.CandidateFilter(hide_excluded=False, max_distance=10))
    main._apply_table(old)
    assert main._table_admitted_order == order
