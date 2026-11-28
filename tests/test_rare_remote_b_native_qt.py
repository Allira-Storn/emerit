"""A real synthetic journal receipt can inform a different buyer system."""

import sqlite3
import time
from datetime import timedelta
from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtTest import QTest

from emerit import rare_local
from emerit.app import views
from emerit.app.engine import RareReadCancelled
from emerit.app.system_sheet import _same_personal_sale_identity
from emerit.records import EventRow, MarketItem
from emerit.storage import db, repo
from emerit.storage.writer import WriteReceipt
from tests.test_fleet_tailer import journal
from tests.test_rare_activity_stability_qt import BASE, EMPTY_CARGO, JOURNAL_NAME, ORIGIN, TARGET, _rare_cells
from tests.test_rare_activity_stability_qt import native_sheet as native_sheet
from tests.test_ship_roles_engine import owner as owner


def test_personal_guard_identity_rejects_boolean_numeric_aliases():
    quote = {"sale_event_id": 1, "market_id": 1, "commodity": "soontillrelics"}
    assert _same_personal_sale_identity(dict(quote), quote)
    assert not _same_personal_sale_identity({**quote, "sale_event_id": True}, quote)
    assert not _same_personal_sale_identity({**quote, "market_id": True}, quote)


def test_distant_buyer_receives_paired_personal_sale_before_ranking(native_sheet):
    main, sheet, _tailer, _writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            (BASE + timedelta(seconds=12)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")
    result = engine.rare_circuit_plan(
        101, request=("synthetic", 1, 101), context_stamp=engine.rare_circuit_context_stamp, include_remote=True
    )
    remote = result["remote_plan"]
    assert remote["status"] == "conditional"
    assert remote["best"]["offer"]["port"]["system_address"] == 202
    forecast = remote["best"]["forecast"]
    assert forecast["reference"] and forecast["merits_per_hour"] is not None
    assert forecast["comparison_rule_projection"]["merits_per_hour"]
    assert remote["coverage"]["measurements"]["examined"] >= 1
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    cells = _rare_cells(sheet)[2]
    assert "mérites/h" in cells[1]
    assert "basée sur tes ventes" in cells[3] and "Synthetic Buyer" in cells[3]
    assert "Comparaison limitée" in cells[3]


def test_cancel_during_reader_cleanup_is_rechecked_before_engine_admission(native_sheet, monkeypatch):
    _main, sheet, _tailer, _writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            (BASE + timedelta(seconds=12)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")
    cancelled, called = Event(), []
    original = rare_local.load_many

    def reader(conn, rules, *, cleanup, **kwargs):
        def stop_after_real_release(release):
            cleanup(release)
            # The real reader closed its SAVEPOINT, then the request is cancelled
            # before its returned facts can be admitted by Engine.
            assert conn.execute("SELECT 1").fetchone()[0] == 1
            with pytest.raises(sqlite3.OperationalError, match="no such savepoint"):
                conn.execute("RELEASE SAVEPOINT rare_local_multi")
            called.append(True)
            cancelled.set()

        return original(conn, rules, cleanup=stop_after_real_release, **kwargs)

    monkeypatch.setattr(rare_local, "load_many", reader)
    with pytest.raises(RareReadCancelled):
        engine.rare_circuit_plan(
            101,
            request=("synthetic", 1, 101),
            context_stamp=engine.rare_circuit_context_stamp,
            include_remote=True,
            cancelled=cancelled.is_set,
        )
    assert called == [True] and cancelled.is_set()


def test_personal_read_error_keeps_model_and_reports_partial_coverage(native_sheet, monkeypatch):
    _main, sheet, _tailer, _writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            (BASE + timedelta(seconds=12)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")

    def failed(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic read error")

    monkeypatch.setattr(rare_local, "load_many", failed)
    result = engine.rare_circuit_plan(
        101,
        request=("synthetic", 1, 101),
        context_stamp=engine.rare_circuit_context_stamp,
        include_remote=True,
    )
    remote = result["remote_plan"]
    assert remote["best"]["forecast"]["reference"] is None
    assert remote["best"]["forecast"]["rule_projection"]["merits_per_hour"]
    assert not remote["coverage"]["measurements"]["complete"]
    assert "personal_read_failed" in remote["coverage"]["measurements"]["reasons"]


def test_release_failure_is_never_published_as_a_model_result(native_sheet, monkeypatch):
    _main, sheet, _tailer, _writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            (BASE + timedelta(seconds=12)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")

    def reader(_conn, _rules, *, cleanup, **_kwargs):
        def fail_release():
            raise sqlite3.OperationalError("synthetic RELEASE failure")

        cleanup(fail_release)
        raise AssertionError("cleanup must fail")

    monkeypatch.setattr(rare_local, "load_many", reader)
    result = engine.rare_circuit_plan(
        101,
        request=("synthetic", 1, 101),
        context_stamp=engine.rare_circuit_context_stamp,
        include_remote=True,
    )
    assert result["remote_plan"].get("best") is None
    assert "remote_read_failed" in result["remote_plan"]["reasons"]


def test_competing_journal_payment_reserves_before_writer_submission(native_sheet, monkeypatch):
    main, sheet, tailer, writer = native_sheet
    engine = sheet.engine
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    previous_revision = engine._rare_source_revision
    tailer.reserve_journal = engine._rare_journal_begin
    original = writer.submit_many_receipt
    old_on_rows = tailer.on_rows
    observed, committed_before_feed = [], []

    def submit(*args, **kwargs):
        observed.append(engine.rare_circuit_semantic_key)
        return original(*args, **kwargs)

    def after_commit(rows):
        assert writer.barrier(10)
        committed_before_feed.append(engine.rare_personal_state)
        assert engine.rare_circuit_semantic_key is None
        old_on_rows(rows)

    monkeypatch.setattr(writer, "submit_many_receipt", submit)
    tailer.on_rows = after_commit
    journal(
        engine.settings,
        JOURNAL_NAME,
        [
            (
                "Bounty",
                {
                    "timestamp": (BASE + timedelta(seconds=70)).isoformat(),
                    "Rewards": [{"Faction": "Synthetic", "Reward": 100}],
                },
            )
        ],
        append=True,
    )
    assert tailer.run_once() >= 1 and writer.barrier(10)
    assert observed == [None] and committed_before_feed == ["pending"]
    assert engine._rare_source_revision > previous_revision
    assert engine.rare_personal_state == "pending"
    assert engine.rare_circuit_semantic_key is None
    engine._job_derive()
    assert engine.rare_personal_state == "ready"
    assert engine.rare_circuit_semantic_key is not None


@pytest.mark.parametrize("order", ["failure_before_live", "live_before_failure"])
def test_accepted_failed_journal_batch_needs_same_batch_commit_and_derivation(native_sheet, monkeypatch, order):
    main, sheet, tailer, writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            (BASE + timedelta(seconds=12)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    assert sheet._remote_rare[1]["best"]["forecast"]["reference"]
    tailer.reserve_journal = engine._rare_journal_begin
    real_ingest, attempts = repo.ingest_journal_batch, []
    entered, release = Event(), Event()

    def fail_once(conn, *args):
        attempts.append(True)
        if len(attempts) == 1:
            entered.set()
            if order == "live_before_failure":
                assert release.wait(10)
            raise RuntimeError("synthetic accepted batch failure")
        return real_ingest(conn, *args)

    monkeypatch.setattr(repo, "ingest_journal_batch", fail_once)
    old_on_rows = tailer.on_rows
    if order == "failure_before_live":

        def receive_after_failure(rows):
            assert writer.barrier(10)
            assert engine.rare_personal_state == "error"
            old_on_rows(rows)

        tailer.on_rows = receive_after_failure
    journal(
        engine.settings,
        JOURNAL_NAME,
        [
            (
                "Bounty",
                {
                    "timestamp": (BASE + timedelta(seconds=70)).isoformat(),
                    "Rewards": [{"Faction": "Synthetic", "Reward": 100}],
                },
            )
        ],
        append=True,
    )
    try:
        assert tailer.run_once() >= 1
        pending = tailer._pending_files[JOURNAL_NAME]
        assert pending.ticket.accepted and entered.wait(10)
        if order == "live_before_failure":
            assert engine.rare_personal_state == "pending"
    finally:
        release.set()
    assert writer.barrier(10)
    assert pending.ticket.event.is_set() and not pending.ticket.committed
    assert engine.rare_personal_state == "error"
    assert engine.rare_circuit_semantic_key is None
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled():
        QTest.qWait(20)
    assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
    # A different batch can commit, but cannot repair the failed PendingFile.
    other = EventRow(2, 0, BASE.isoformat(), "Bounty", None, None, None, None, "{}")
    other_terminal = engine._rare_journal_begin([other], object())
    other_ticket = writer.submit_receipt(lambda _conn: None, on_terminal=other_terminal)
    assert other_ticket.accepted and writer.barrier(10) and other_ticket.committed
    engine._job_derive()
    assert engine.rare_personal_state == "error" and engine.rare_circuit_semantic_key is None
    assert tailer._pending_files[JOURNAL_NAME] is pending
    assert tailer.run_once() >= 1 and writer.barrier(10)
    assert pending.ticket.committed and len(attempts) == 2
    assert engine.rare_personal_state == "pending"
    engine._job_derive()
    assert engine.rare_personal_state == "ready" and engine.rare_circuit_semantic_key is not None


@pytest.mark.parametrize("known", [True, False])
def test_rejected_or_uncertain_journal_batch_remains_fenced_until_retried(native_sheet, monkeypatch, known):
    _main, sheet, tailer, writer = native_sheet
    engine = sheet.engine
    tailer.reserve_journal = engine._rare_journal_begin
    submit = writer.submit_many_receipt

    def reject(_ops, *, on_terminal=None, **_kwargs):
        receipt = WriteReceipt(on_terminal)
        receipt.finish(False, known=known)
        return receipt

    monkeypatch.setattr(writer, "submit_many_receipt", reject)
    journal(
        engine.settings,
        JOURNAL_NAME,
        [
            (
                "Bounty",
                {
                    "timestamp": (BASE + timedelta(seconds=70)).isoformat(),
                    "Rewards": [{"Faction": "Synthetic", "Reward": 100}],
                },
            )
        ],
        append=True,
    )
    assert tailer.run_once() == 0
    assert engine.rare_personal_state == "error"
    assert engine._rare_personal_pending == 0 and engine.rare_circuit_semantic_key is None
    monkeypatch.setattr(writer, "submit_many_receipt", submit)
    assert tailer.run_once() >= 1 and writer.barrier(10)
    assert engine.rare_personal_state == "pending"
    engine._job_derive()
    assert engine.rare_personal_state == "ready" and engine.rare_circuit_semantic_key is not None


def test_all_personal_source_events_and_context_interruptions_are_reserved(native_sheet):
    _main, sheet, _tailer, _writer = native_sheet
    engine = sheet.engine
    for event in (*rare_local.EVENTS, "CarrierJump", "ClearSavedGame", "NewCommander"):
        row = EventRow(1, 0, BASE.isoformat(), event, None, None, None, None, "{}")
        finish = engine._rare_journal_begin([row])
        assert finish is not None and engine.rare_personal_state == "pending", event
        finish(True)
        finish(True)
        assert engine.rare_personal_state == "pending" and engine._rare_personal_pending == 0, event
    other = EventRow(2, 0, BASE.isoformat(), "SyntheticUnrelated", None, None, None, None, "{}")
    assert engine._rare_journal_begin([other]) is None
    engine._job_derive()
    assert engine.rare_personal_state == "ready"


def test_derivation_failure_is_reported_and_later_recovery_can_admit(native_sheet, monkeypatch):
    _main, sheet, tailer, writer = native_sheet
    engine = sheet.engine
    tailer.reserve_journal = engine._rare_journal_begin
    journal(
        engine.settings,
        JOURNAL_NAME,
        [
            (
                "Bounty",
                {
                    "timestamp": (BASE + timedelta(seconds=70)).isoformat(),
                    "Rewards": [{"Faction": "Synthetic", "Reward": 100}],
                },
            )
        ],
        append=True,
    )
    assert tailer.run_once() >= 1 and writer.barrier(10)
    assert engine.rare_personal_state == "pending"
    with monkeypatch.context() as failing:

        def fail(_conn):
            raise RuntimeError("synthetic derivation failure")

        failing.setattr(engine, "_ensure_derived", fail)
        with pytest.raises(RuntimeError, match="synthetic derivation failure"):
            engine._job_derive()
    assert engine.rare_personal_state == "error"
    assert engine.rare_circuit_semantic_key is None
    engine._job_derive()
    assert engine.rare_personal_state == "ready"
    assert engine.rare_circuit_semantic_key is not None


@pytest.mark.parametrize("personal_response", ["unknown", "missing", "wrong_identity"])
def test_sale_then_late_payment_are_rederived_and_invalidate_without_manual_refresh(
    native_sheet, monkeypatch, personal_response
):
    main, sheet, tailer, writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            (BASE + timedelta(seconds=12)).isoformat(),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    initial = sheet._remote_rare[1]["best"]["forecast"]
    assert initial["reference"] and initial["reference"]["observed_quantity"] == 20
    initial_revision = engine._rare_source_revision
    goods = {"Type": "soontillrelics", "Count": 20}
    entries = [
        ("FSDJump", {**ORIGIN, "PowerplayState": "Fortified", "ControllingPower": "Li Yong-Rui"}),
        ("Docked", {**ORIGIN, "MarketID": 11, "StationName": "Synthetic Seller", "StationType": "Coriolis"}),
        ("MarketBuy", {**goods, "MarketID": 11, "BuyPrice": 100, "TotalCost": 2000, "StolenGoods": False}),
        ("Undocked", {"MarketID": 11}),
        ("FSDJump", {**TARGET, "PowerplayState": "Unoccupied", "Powers": [engine.power]}),
        ("Docked", {**TARGET, "MarketID": 22, "StationName": "Synthetic Buyer", "StationType": "Coriolis"}),
        (
            "MarketSell",
            {
                **goods,
                "MarketID": 22,
                "SellPrice": 1500,
                "TotalSale": 30000,
                "AvgPricePaid": 100,
                "StolenGoods": False,
                "BlackMarket": False,
            },
        ),
    ]
    journal(
        engine.settings,
        JOURNAL_NAME,
        [
            (kind, {**payload, "timestamp": (BASE + timedelta(seconds=40 + i)).isoformat()})
            for i, (kind, payload) in enumerate(entries)
        ],
        append=True,
    )
    assert tailer.run_once() >= len(entries) and writer.barrier(10)
    assert engine._rare_source_revision > initial_revision
    pending = engine.rare_circuit_plan(
        101, request=("synthetic", 2, 101), context_stamp=engine.rare_circuit_context_stamp, include_remote=True
    )
    assert "personal_derivation_pending" in pending["remote_plan"]["coverage"]["measurements"]["reasons"]
    engine._job_derive()
    after_sale = engine._rare_source_revision
    assert after_sale > initial_revision
    journal(
        engine.settings,
        JOURNAL_NAME,
        [
            (
                "PowerplayMerits",
                {
                    "timestamp": (BASE + timedelta(seconds=50)).isoformat(),
                    "Power": engine.power,
                    "MeritsGained": 200,
                    "TotalMerits": 300,
                },
            ),
            ("Cargo", {**EMPTY_CARGO, "timestamp": (BASE + timedelta(seconds=51)).isoformat()}),
        ],
        append=True,
    )
    assert tailer.run_once() >= 2 and writer.barrier(10)
    assert engine._rare_source_revision > after_sale
    engine._job_derive()
    fresh = engine.rare_circuit_plan(
        101, request=("synthetic", 3, 101), context_stamp=engine.rare_circuit_context_stamp, include_remote=True
    )
    new_forecast = fresh["remote_plan"]["best"]["forecast"]
    assert new_forecast["reference"]["merits_per_ton"] == 5
    assert new_forecast["sale_quote"].get("source") == "native_personal_sale"
    assert new_forecast["sale_quote"]["price"] == 1500
    best = fresh["remote_plan"]["best"]
    proof, receipt = best["personal_sale_proof"], fresh["remote_plan"]["personal_receipt"]
    assert proof["sale_event_id"] == new_forecast["sale_quote"]["sale_event_id"]
    assert proof["dock_event_id"] < proof["sale_event_id"]
    assert proof["scope"] == receipt["ship_key"][1]
    assert receipt["personal_revision"] == engine.rare_personal_receipt_state["personal_revision"]
    assert receipt["source_revision"] == engine.rare_personal_receipt_state["source_revision"]
    assert receipt["power"] == engine.power and receipt["fingerprint"]
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        QTest.qWait(30)
        remote = sheet._remote_rare
        if remote and remote[1].get("best"):
            quote = remote[1]["best"]["forecast"].get("sale_quote") or {}
            if quote.get("source") == "native_personal_sale" and quote.get("price") == 1500:
                break
    assert sheet._remote_rare[1]["best"]["forecast"]["reference"]["merits_per_ton"] == 5
    assert sheet._remote_rare[1]["best"]["forecast"]["sale_quote"]["source"] == "native_personal_sale"
    requested = sheet._remote_quote_guard_input()
    assert requested and requested["personal_sale"]["proof"] and requested["personal_sale"]["receipt"]
    original_nonce = requested["personal_nonce"]
    guide = engine.guide(101, "Synthetic Origin", allow_enrichment=False, remote_purchase_guard=requested)
    assert guide["remote_purchase_guard"]["personal_sale"]["status"] == "unchanged"
    sheet.invalidate_cache(101, sections=("guide",))
    sheet.refresh_guide()
    QCoreApplication.processEvents()
    assert not sheet._personal_remote_waiting()
    assert sheet._remote_rare[1]["best"]["forecast"]["sale_quote"]["price"] == 1500
    assert sheet._personal_remote_nonce == original_nonce
    guard_calls = []

    def unknown_personal(_conn, expected, _now, *, power=None):
        guard_calls.append(expected)
        quote = expected["quote"]
        if personal_response == "missing":
            return None
        identity = {k: quote.get(k) for k in ("sale_event_id", "market_id", "commodity")}
        if personal_response == "wrong_identity":
            identity["sale_event_id"] += 1
            return {"status": "unchanged", "identity": identity}
        return {"status": "unknown", "identity": identity}

    original_native_guard = views._remote_native_sale_guard
    monkeypatch.setattr(views, "_remote_native_sale_guard", unknown_personal)
    sheet.invalidate_cache(101, sections=("guide",))
    sheet.refresh_guide()
    QCoreApplication.processEvents()
    assert guard_calls
    assert "Données de la proposition à revérifier." in sheet.facet_texts["todo"].toPlainText(), (
        sheet._personal_remote_verification,
        sheet._remote_verification,
        sheet._rare_activity_display_remote,
        sheet._current_rare_activity_display(),
    )
    assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
    current_key = sheet._remote_rare[0]
    sheet.set_remote_verification(current_key, None)
    sheet.confirm_personal_remote_reading(("different-owner",))
    assert sheet._personal_remote_waiting() and sheet._personal_remote_nonce == original_nonce
    sheet.rare_circuit.sync()
    QCoreApplication.processEvents()
    assert "Données de la proposition à revérifier." in sheet.facet_texts["todo"].toPlainText()

    # Hold a real guide callback, including its old unknown guard, across a later admission.
    old_guide_callback = old_guide_payload = None
    if personal_response == "unknown":
        guides = []
        original_view_request = main._request_view

        def hold_guide(name, compute, apply):
            if name == sheet._view("guide"):
                guides.append((compute, apply))
            else:
                original_view_request(name, compute, apply)

        monkeypatch.setattr(main, "_request_view", hold_guide)
        sheet.invalidate_cache(101, sections=("guide",))
        sheet.refresh_guide()
        assert len(guides) == 1
        old_guide_compute, old_guide_callback = guides.pop()
        old_guide_payload = old_guide_compute()
        assert old_guide_payload["remote_quote_guard"]["personal_sale"]["status"] == "unknown"
        assert old_guide_payload["remote_purchase_guard"]["personal_nonce"] == original_nonce
        monkeypatch.setattr(main, "_request_view", original_view_request)

    # The current guide need not have selected rares: unknown still exposes one bounded retry.
    pending = []
    original_request = main._request_rare_view
    monkeypatch.setattr(main, "_request_rare_view", lambda *args: pending.append(args))
    sheet.rare_tools_toggle.setChecked(True)
    button = sheet.rare_retry_button
    assert button.isVisible() and button.isEnabled()
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert len(pending) == 1 and not button.isEnabled()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert len(pending) == 1
    _name, compute, receive = pending.pop()
    with monkeypatch.context() as failed:

        def fail(*_args, **_kwargs):
            raise TimeoutError("synthetic remote timeout")

        failed.setattr(engine, "rare_circuit_plan", fail)
        receive(compute())
    assert sheet._personal_remote_waiting() and not pending
    assert sheet._personal_remote_nonce == original_nonce
    assert button.isEnabled() and not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert len(pending) == 1
    _name, compute, receive = pending.pop()
    receive(compute())
    assert not sheet._personal_remote_waiting()
    assert sheet._remote_rare[1]["best"]["forecast"]["sale_quote"]["price"] == 1500
    assert sheet._personal_remote_nonce == original_nonce + 1
    if old_guide_callback is not None:
        old_guide_callback(old_guide_payload)
        assert not sheet._personal_remote_waiting()
        assert sheet._remote_rare[1]["best"]["forecast"]["sale_quote"]["price"] == 1500
    sheet._set_personal_remote_verification(sheet._remote_rare[0], requested)
    assert not sheet._personal_remote_waiting()  # Old same-source callback cannot undo the newer receipt.
    assert not pending
    after_admission_nonce = sheet._personal_remote_nonce
    sheet.rare_circuit.sync()
    QCoreApplication.processEvents()
    assert sheet._personal_remote_nonce == after_admission_nonce  # A repaint/cache reuse is not an admission.
    if personal_response == "unknown":
        before_navigation = sheet._remote_quote_guard_input()
        monkeypatch.setattr(views, "_remote_native_sale_guard", original_native_guard)
        monkeypatch.setattr(main, "_request_rare_view", original_request)
        main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
        main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
        QCoreApplication.processEvents()
        after_navigation = sheet._remote_quote_guard_input()
        assert before_navigation and after_navigation
        assert before_navigation["personal_owner"] != after_navigation["personal_owner"]
        assert old_guide_callback is not None
        old_guide_callback(old_guide_payload)
        assert sheet.guide_address == 101 and not sheet._personal_remote_waiting()
        sheet._set_personal_remote_verification(sheet._remote_rare[0], before_navigation)
        assert not sheet._personal_remote_waiting()
