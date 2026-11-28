# SPDX-License-Identifier: GPL-3.0-or-later
"""Real synthetic engine result reaches the visible system-sheet activity."""

import json
import time
import zlib
from dataclasses import replace
from datetime import timedelta
from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtTest import QTest

from emerit import i18n, local_activity_present
from emerit.app.system_sheet import SystemSheet
from emerit.eddn import listener as listener_module
from emerit.eddn.normalize import SCHEMA_COMMODITY
from emerit.powerplay import iso_utc
from emerit.records import MarketItem
from emerit.storage import db, repo
from tests.test_rare_activity_stability_qt import BASE, _rare_cells, _table_reading
from tests.test_rare_activity_stability_qt import native_sheet as native_sheet
from tests.test_rare_eddn_data_guard_20261105 import power_packet
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import NOW, Frozen, _store
from tests.test_ship_roles_engine import owner as owner


def test_real_worker_result_is_rendered_in_activity_table(native_sheet):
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
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(202, request=("synthetic", 1, 202), context_stamp=stamp, include_remote=True)
    remote = result["remote_plan"]
    assert remote["best"] is not None
    sheet.receive_remote_rare(remote, 202, stamp)
    cells = _rare_cells(sheet)[2]
    assert "Synthetic Origin" in cells[2] and "Synthetic Destination" in cells[2]
    assert "mérites/h" in cells[1]
    before = _table_reading(sheet)
    sheet.remote_rare_failed("remote_deadline", 202, stamp)
    after = _table_reading(sheet)
    assert after[0] == before[0]
    assert all(abs(old - new) <= 2 for old, new in zip(before[1], after[1], strict=True)), (before[1], after[1])
    assert "Échec de l’actualisation" in sheet.facet_texts["todo"].toPlainText()


@pytest.mark.parametrize("mutation", ["role", "aba", "sheet_markets", "main_markets", "language"])
def test_future_role_result_is_rendered_without_session_ship_attribution(native_sheet, mutation):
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
    _store(engine, document())
    engine.select_rare_plan_source("role")
    stamp = engine.rare_circuit_context_stamp
    result = engine.rare_circuit_plan(202, request=("synthetic", 1, 202), context_stamp=stamp, include_remote=True)
    remote = result["remote_plan"]
    assert remote["best"] is not None and remote["ship_key"] is None
    assert remote["role_identity"] == engine.rare_circuit_semantic_key[1]
    sheet.receive_remote_rare(remote, 202, stamp)
    cells = _rare_cells(sheet)[2]
    assert "Configuration future" in cells[2]
    assert "Synthetic Origin" in cells[2] and "Synthetic Destination" in cells[2]
    retained = sheet._current_rare_activity_display()
    assert retained is not None and retained.role_owner is not None
    assert retained.ship_key is None and retained.travel_signature is None and retained.table_context is None
    sheet._rare_activity_display_state = "failed"
    sheet.set_remote_verification(retained.role_owner[0], "pending")
    sheet.set_remote_verification(retained.role_owner[0], None)
    assert sheet._rare_activity_display_state == "failed"
    sheet._rare_activity_display_state = None
    if mutation == "role":
        _store(engine, document(capacity=210))
    elif mutation == "aba":
        engine.select_rare_plan_source("session")
        engine.select_rare_plan_source("role")
    elif mutation == "sheet_markets":
        sheet._market_selection_stamp = "different"
    elif mutation == "main_markets":
        main._market_selection_stamp = "different"
    else:
        i18n.install("en")
    current = sheet._current_rare_activity_display()
    if mutation in {"role", "aba"}:
        assert current is not None
        assert current.role_owner != retained.role_owner
        assert current.role_owner == sheet._role_rare_activity_owner()
        assert sheet._remote_rare[1]["status"] == "conditional" and sheet._remote_rare[1]["best"] is not None
        assert sheet._remote_rare[1]["role_identity"] == engine.rare_circuit_semantic_key[1]
    else:
        assert current is None


@pytest.mark.parametrize("language", ["fr", "en"])
def test_role_unknown_budget_compact_row_keeps_historical_detail(native_sheet, language):
    main, sheet, _tailer, _writer = native_sheet
    i18n.install(language)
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
    _store(engine, document(reserves=None))
    engine.select_rare_plan_source("role")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    remote = sheet._remote_rare[1]
    assert "future_budget_unknown" in remote["reasons"]
    row = _rare_cells(sheet)[2]
    assert len(row[3]) < 110
    assert ("vérifie la configuration" if language == "fr" else "check the configuration") in row[3]
    local = next(item for item in sheet._local_activity_data if item["activity_key"] == "sell_rare_goods")
    historical = local_activity_present._rare_row(local, lang=i18n.lang(language), terms_code="fr")[3]
    section = next(
        item for item in sheet._documents["synthesis"].sections if item.key == local_activity_present.DETAIL_KEY
    )
    assert [value for _, value in section.blocks].count(historical) == 1


@pytest.mark.parametrize("kind", ["empty", "buyer_without_range"])
def test_partial_reading_and_following_row_remain_visible_on_failure(native_sheet, kind):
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
    stamp = engine.rare_circuit_context_stamp
    remote = engine.rare_circuit_plan(202, request=("synthetic", 1, 202), context_stamp=stamp, include_remote=True)[
        "remote_plan"
    ]
    assert remote["best"] is not None
    if kind == "empty":
        remote.update(status="empty", best=None, purchase=None)
    else:
        remote["best"]["forecast"] = {"status": "unavailable", "merits": None, "merits_per_hour": None}
        unknown = {"status": "unavailable", "duration_seconds": None}
        remote["best"]["trips"] = {"first_sale": dict(unknown), "repeat": dict(unknown)}
    rare = next(item for item in sheet._local_activity_evaluations if item["activity_key"] == "sell_rare_goods")
    rare["conditions"].update(status="blocked", rare_eligibility="ineligible")
    rare["automatic"].update(
        forecast={"status": "unavailable"}, merits_per_hour=None, personal_reference=None, plan=None
    )
    sheet.receive_remote_rare(remote, 202, stamp)
    before = _table_reading(sheet)
    sheet.remote_rare_failed("remote_deadline", 202, stamp)
    after = _table_reading(sheet)
    assert after[0] == before[0]
    assert all(abs(old - new) <= 2 for old, new in zip(before[1], after[1], strict=True)), (before[1], after[1])
    assert "Échec de l’actualisation" in sheet.facet_texts["todo"].toPlainText()


def test_main_market_selection_change_immediately_retires_cached_activity(native_sheet):
    main, sheet, _tailer, _writer = native_sheet
    assert sheet._current_rare_activity_display() is not None
    main._market_selection_stamp = "synthetic-new-selection"
    assert sheet._current_rare_activity_display() is None


def test_automatic_controller_admits_real_worker_result(native_sheet, monkeypatch):
    main, sheet, _tailer, writer = native_sheet
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    listener = listener_module.EddnListener(
        replace(sheet.engine.settings, commodity_watchlist=None),
        writer,
        Event(),
        rare_data_begin=sheet.engine._rare_eddn_data_begin,
    )
    message = {
        "$schemaRef": SCHEMA_COMMODITY,
        "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
        "message": {
            "timestamp": (BASE + timedelta(seconds=12)).isoformat(),
            "marketId": 22,
            "systemName": "Synthetic Destination",
            "stationName": "Synthetic Buyer",
            "commodities": [{"name": "soontillrelics", "sellPrice": 1000, "buyPrice": 0, "demand": 100, "stock": 0}],
        },
    }
    listener.process_message(zlib.compress(json.dumps(message).encode("utf-8")))
    assert writer.barrier(10) and writer.failures == 0 and listener.kept == 1
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    assert sheet._remote_rare is not None
    assert sheet._remote_rare[1]["best"] is not None
    assert "Synthetic Origin" in _rare_cells(sheet)[2][2]
    with db.connect(sheet.engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE systems SET controlling_power='Edmund Mahon',powerplay_state='Exploited' WHERE system_address=202"
        )
        conn.execute("COMMIT")
    sheet.invalidate_cache(202, sections=("guide",))
    sheet.refresh_guide()
    assert "Synthetic Origin" not in " ".join(_rare_cells(sheet)[2])


@pytest.mark.parametrize("status", ["empty", "failed", "revoked"])
def test_visible_retry_button_coalesces_real_keyboard_gesture(native_sheet, monkeypatch, status):
    main, sheet, _tailer, _writer = native_sheet
    controller = sheet.rare_circuit
    assert controller._remote_identity is not None and controller._pending is None
    controller._remote_reading = {"status": "empty", "source_at": "2026-11-07T00:00:00Z"} if status == "empty" else None
    controller._remote_failed = status != "empty"
    controller._remote_reason = "remote_quote_changed" if status == "revoked" else "remote_deadline"
    sheet._guide_candidate["chosen_activities"] = ["sell_rare_goods"]
    controller._update_retry_button()
    QCoreApplication.processEvents()
    button = sheet.rare_retry_button
    assert "recherche locale à relancer" in sheet.rare_tools_toggle.text()
    assert not button.isVisible()
    sheet.rare_tools_toggle.setChecked(True)
    assert button.isVisible() and button.isEnabled() and button.text() == "Rechercher à nouveau"
    assert "données locales" in button.accessibleName()
    pending = []
    monkeypatch.setattr(main, "_request_rare_view", lambda *args: pending.append(args))
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert len(pending) == 1 and not button.isEnabled()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert len(pending) == 1
    _name, compute, receive = pending.pop()
    receive(compute())
    assert controller._remote_user_retry is False


def test_retry_is_hidden_for_mining_only_without_moving_activity_table(native_sheet):
    _main, sheet, _tailer, _writer = native_sheet
    controller = sheet.rare_circuit
    sheet._guide_candidate["chosen_activities"] = ["sell_mined_resources"]
    before = _table_reading(sheet)
    controller._remote_reading = {"status": "empty", "source_at": "2026-11-07T00:00:00Z"}
    controller._update_retry_button()
    QCoreApplication.processEvents()
    after = _table_reading(sheet)
    assert after[0] == before[0] and all(abs(a - b) <= 2 for a, b in zip(after[1], before[1], strict=True))
    assert "recherche locale à relancer" not in sheet.rare_tools_toggle.text()
    sheet.rare_tools_toggle.setChecked(True)
    assert not sheet.rare_retry_button.isVisible()


def test_remote_verification_never_clears_another_stale_owner(native_sheet):
    _main, sheet, _tailer, _writer = native_sheet
    key = sheet.rare_circuit._remote_identity
    assert key is not None
    sheet._remote_rare = (key, {"status": "empty"})
    sheet._rare_activity_display_state = "failed"
    sheet.set_remote_verification(key, "pending")
    assert sheet._remote_verification == (key, "pending")
    sheet.set_remote_verification(("wrong-owner",), None)
    assert sheet._remote_verification == (key, "pending")
    sheet.set_remote_verification(key, None)
    assert sheet._remote_verification is None and sheet._rare_activity_display_state == "failed"


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("changed", [False, True])
def test_role_result_revalidated_on_tab_return_after_real_hidden_eddn(native_sheet, monkeypatch, language, changed):
    main, sheet, _tailer, writer = native_sheet
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    i18n.install(language)
    listener = listener_module.EddnListener(
        replace(sheet.engine.settings, commodity_watchlist=None),
        writer,
        Event(),
        rare_pp_begin=sheet.engine._rare_eddn_begin,
        rare_data_begin=sheet.engine._rare_eddn_data_begin,
    )

    def buyer(at, price):
        payload = {
            "$schemaRef": SCHEMA_COMMODITY,
            "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
            "message": {
                "timestamp": at.isoformat(),
                "marketId": 22,
                "systemName": "Synthetic Destination",
                "stationName": "Synthetic Buyer",
                "commodities": [
                    {"name": "soontillrelics", "sellPrice": price, "buyPrice": 0, "demand": 100, "stock": 0}
                ],
            },
        }
        return zlib.compress(json.dumps(payload).encode("utf-8"))

    listener.process_message(buyer(BASE + timedelta(seconds=12), 1000))
    assert writer.barrier(10) and writer.failures == 0
    _store(sheet.engine, document())
    sheet.engine.select_rare_plan_source("role")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    reading = sheet._current_rare_activity_display()
    assert reading is not None and reading.role_owner is not None
    old_key, old_identity = reading.role_owner[:2]
    sheet._guide_candidate["chosen_activities"] = ["sell_rare_goods"]
    old_quote = sheet._remote_rare[1]["best"]["offer"]["quote"]
    old_quote_identity = {key: old_quote.get(key) for key in ("market_id", "commodity", "obs_id")}
    from emerit.app import views

    original_guard = views._remote_quote_guard
    guard_results = []

    def observed_guard(conn, expected, now):
        result = original_guard(conn, expected, now)
        guard_results.append(result)
        return result

    monkeypatch.setattr(views, "_remote_quote_guard", observed_guard)
    pending = []
    monkeypatch.setattr(main, "_request_rare_view", lambda *args: pending.append(args))
    sheet.show_facet("markets")
    assert sheet.facet() == "markets"
    listener.process_message(buyer(BASE + timedelta(seconds=15), 1200 if changed else 1000))
    assert writer.barrier(10) and writer.failures == 0
    QTest.qWait(100)
    sheet.show_facet("todo")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        QTest.qWait(20)
        if pending or sheet._remote_verification is None:
            break
    if changed:
        assert len(pending) == 1
        if sheet._remote_verification == (old_key, "pending"):
            notice = (
                "Données de la proposition à revérifier." if language == "fr" else "Proposal data needs rechecking."
            )
            assert notice in sheet.facet_texts["todo"].toPlainText()
            assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
        else:
            assert any(
                result.get("status") == "changed" and result.get("identity") == old_quote_identity
                for result in guard_results
            )
            assert sheet._remote_rare is None and sheet._current_rare_activity_display() is None
            assert "Synthetic Origin" not in " ".join(_rare_cells(sheet)[2])
            assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
            # Select the rare activity while the older worker is still in flight.
            sheet._guide_candidate["chosen_activities"] = ["sell_rare_goods"]
            sheet.rare_circuit._update_retry_button()
            sheet.rare_tools_toggle.setChecked(True)
            assert not sheet.rare_retry_button.isEnabled()
        _name, compute, receive = pending.pop(0)
        receive(compute())
        retained = sheet._current_rare_activity_display()
        if retained is None:
            # The prior in-flight worker was captured before the exact revocation.
            # Its reply is refused; one explicit gesture must start a fresh read.
            assert sheet._remote_rare is None
            QTest.qWait(100)
            assert sheet.rare_retry_button.isEnabled()
            sheet.rare_retry_button.setFocus()
            QTest.keyClick(sheet.rare_retry_button, Qt.Key.Key_Space)
            assert len(pending) == 1
            _name, compute, receive = pending.pop(0)
            receive(compute())
            retained = sheet._current_rare_activity_display()
        assert retained is not None and retained.role_owner[:2] == (old_key, old_identity)
        assert sheet._remote_rare[1]["best"]["offer"]["quote"]["sell_price"] == 1200
        assert sheet._remote_rare_error is None
    else:
        assert sheet._remote_verification is None and not pending
        assert sheet._current_rare_activity_display().role_owner[:2] == (old_key, old_identity)


def test_new_unrelated_native_capture_retains_the_dated_route_and_requests_one_verification(native_sheet, monkeypatch):
    from tests.test_rare_origin_window_20261104 import _snapshot

    main, sheet, _tailer, _writer = native_sheet
    engine = sheet.engine
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        repo.record_market_observations(
            conn,
            22,
            iso_utc(BASE + timedelta(seconds=12)),
            None,
            "synthetic",
            [MarketItem("soontillrelics", 1000, 0, 100, 0)],
            None,
        )
        conn.execute("COMMIT")
    _store(engine, document())
    engine.select_rare_plan_source("role")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    key, original = sheet._remote_rare
    guard = sheet._remote_quote_guard_input()
    assert guard["rarity"]["commodity"] == "soontillrelics"
    pending = []
    monkeypatch.setattr(main, "_request_rare_view", lambda *args: pending.append(args))
    with db.connect(engine.settings.db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _snapshot(
            conn, 999, iso_utc(BASE + timedelta(seconds=15)), entries=[{"Name": "cobalt", "Rare": False}], nonce=1
        )
        conn.execute("COMMIT")
    for _ in range(2):
        sheet.invalidate_cache(202, sections=("guide",))
        sheet.refresh_guide()
        QCoreApplication.processEvents()
    assert sheet._remote_verification == (key, "pending")
    assert sheet._remote_rare[1]["best"] == original["best"]
    assert len(pending) == 1
    _name, compute, receive = pending.pop()
    receive(compute())
    QCoreApplication.processEvents()
    assert sheet._remote_verification is None and not pending
    assert sheet._remote_rare[1]["best"]["forecast"] == original["best"]["forecast"]
    assert sheet._remote_quote_guard_input()["rarity"]["window_id"] > guard["rarity"]["window_id"]


def test_unknown_guide_guard_cannot_confirm_role_result_or_late_callback(native_sheet, monkeypatch):
    """A real EDDN write followed by a synthetic unknown quote-reader result."""
    from emerit.app import views

    main, sheet, _tailer, writer = native_sheet
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    listener = listener_module.EddnListener(
        replace(sheet.engine.settings, commodity_watchlist=None),
        writer,
        Event(),
        rare_pp_begin=sheet.engine._rare_eddn_begin,
        rare_data_begin=sheet.engine._rare_eddn_data_begin,
    )

    def buyer(at, price):
        return zlib.compress(
            json.dumps(
                {
                    "$schemaRef": SCHEMA_COMMODITY,
                    "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
                    "message": {
                        "timestamp": at.isoformat(),
                        "marketId": 22,
                        "systemName": "Synthetic Destination",
                        "stationName": "Synthetic Buyer",
                        "commodities": [
                            {"name": "soontillrelics", "sellPrice": price, "buyPrice": 0, "demand": 100, "stock": 0}
                        ],
                    },
                }
            ).encode("utf-8")
        )

    listener.process_message(buyer(BASE + timedelta(seconds=12), 1000))
    assert writer.barrier(10)
    _store(sheet.engine, document())
    sheet.engine.select_rare_plan_source("role")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    retained = sheet._current_rare_activity_display()
    assert retained is not None and retained.role_owner is not None
    pending, guards = [], []
    monkeypatch.setattr(main, "_request_rare_view", lambda *args: pending.append(args))

    def unknown_quote(_conn, expected, _now):
        identity = {key: expected.get(key) for key in ("market_id", "commodity", "obs_id")}
        guards.append(identity)
        return {"status": "unknown", "identity": identity}

    monkeypatch.setattr(views, "_remote_quote_guard", unknown_quote)
    requested_guard = sheet._remote_quote_guard_input()
    assert requested_guard is not None
    listener.process_message(buyer(BASE + timedelta(seconds=15), 1200))
    assert writer.barrier(10)
    guide = sheet.engine.guide(
        202, "Synthetic Destination", allow_enrichment=False, remote_purchase_guard=requested_guard
    )
    assert guide["remote_purchase_guard"]["purchase"]["status"] == "unknown"
    assert guide["remote_purchase_guard"]["sale"]["status"] == "unknown"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (not guards or not pending):
        QTest.qWait(20)
    assert guards and len(pending) == 1
    assert sheet._remote_verification == (retained.role_owner[0], "pending")
    assert "Données de la proposition à revérifier." in sheet.facet_texts["todo"].toPlainText()
    assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
    for _ in range(3):
        QTest.qWait(30)
    assert len(pending) == 1
    _name, compute, receive = pending.pop()
    result = compute()
    sheet.engine.select_rare_plan_source("session")
    sheet.engine.select_rare_plan_source("role")
    receive(result)
    current = sheet._current_rare_activity_display()
    assert current is None or current.role_owner != retained.role_owner


def test_retry_control_is_translated_when_english_sheet_is_created(native_sheet):
    main, _sheet, _tailer, _writer = native_sheet
    previous = i18n.current()
    i18n.install("en")
    other = None
    try:
        other = SystemSheet(main, key="consulted")
        assert other.rare_retry_button.text() == "Search again"
        assert other.rare_retry_button.accessibleName() == "Search local data again for a rare goods loop"
        other._guide_candidate = {"chosen_activities": ["sell_rare_goods"]}
        other.rare_circuit._remote_identity = ("synthetic",)
        other.rare_circuit._remote_reading = {"status": "empty"}
        other.rare_circuit._update_retry_button()
        assert other.rare_tools_toggle.text() == "Detailed circuit and sellers (2) · local search needs retry"
    finally:
        if other is not None:
            other.rare_circuit.stop()
            other.close()
            other.deleteLater()
        i18n.install(previous)


@pytest.mark.parametrize(("mode", "language"), [("session", "fr"), ("role", "fr"), ("role", "en")])
@pytest.mark.parametrize("case", ["origin", "buyer", "buyer_power", "confirmation", "guard_failure"])
def test_eddn_writer_qualifies_live_remote_without_manual_refresh(native_sheet, monkeypatch, case, mode, language):
    main, sheet, _tailer, writer = native_sheet
    monkeypatch.setattr(listener_module, "datetime", Frozen)
    i18n.install(language)
    listener = listener_module.EddnListener(
        replace(sheet.engine.settings, commodity_watchlist=None),
        writer,
        Event(),
        rare_pp_begin=sheet.engine._rare_eddn_begin,
        rare_data_begin=sheet.engine._rare_eddn_data_begin,
    )

    def market_message(market, at, *, buy, sell, stock, demand):
        body = {
            "$schemaRef": SCHEMA_COMMODITY,
            "header": {"gameversion": "4.4.1.1", "gatewayTimestamp": iso_utc(NOW)},
            "message": {
                "timestamp": at.isoformat(),
                "marketId": market,
                "systemName": "Synthetic Destination" if market == 22 else "Synthetic Origin",
                "stationName": "Synthetic Buyer" if market == 22 else "Synthetic Seller",
                "commodities": [
                    {"name": "soontillrelics", "sellPrice": sell, "buyPrice": buy, "demand": demand, "stock": stock}
                ],
            },
        }
        return zlib.compress(json.dumps(body).encode("utf-8"))

    listener.process_message(market_message(22, BASE + timedelta(seconds=12), buy=0, sell=1000, stock=0, demand=100))
    assert writer.barrier(10) and writer.failures == 0
    if mode == "role":
        _store(sheet.engine, document())
        sheet.engine.select_rare_plan_source("role")
    main.open_system(101, "Synthetic Origin", facet="todo", allow_enrichment=False)
    main.open_system(202, "Synthetic Destination", facet="todo", allow_enrichment=False)
    QCoreApplication.processEvents()
    assert sheet._remote_rare is not None and sheet._remote_rare[1]["best"] is not None
    remote = sheet._remote_rare[1]
    rare = next(item for item in sheet._local_activity_evaluations if item["activity_key"] == "sell_rare_goods")
    rare["conditions"].update(status="blocked", rare_eligibility="ineligible")
    rare["automatic"].update(
        forecast={"status": "unavailable"}, merits_per_hour=None, personal_reference=None, plan=None
    )
    sheet._remote_rare = None
    sheet.receive_remote_rare(remote, 202, sheet.engine.rare_circuit_context_stamp)
    assert sheet._rare_activity_display_remote
    from emerit.app import views

    quote_guard, power_guard = views._remote_quote_guard, views._remote_powerplay_guard
    guard_results = []

    def observed_quote(*args):
        result = quote_guard(*args)
        guard_results.append(result)
        return result

    def observed_power(*args):
        result = power_guard(*args)
        guard_results.append(result)
        return result

    monkeypatch.setattr(views, "_remote_quote_guard", observed_quote)
    monkeypatch.setattr(views, "_remote_powerplay_guard", observed_power)
    view = sheet.facet_texts["todo"]
    main.activateWindow()
    view.setFocus(Qt.FocusReason.OtherFocusReason)
    QCoreApplication.processEvents()
    assert view.hasFocus()
    # Drain initial Main deliveries and coalesced work before taking the native baseline.
    assert main.views is None and main.rare_views is None
    deadline = time.monotonic() + 5
    previous, stable = None, 0
    while time.monotonic() < deadline and stable < 3:
        if main.pending and not main.coalesce.isActive():
            main.coalesce.start(1)
        QTest.qWait(40)
        ready = (
            not main.pending
            and not main.coalesce.isActive()
            and sheet._loading is None
            and sheet.rare_circuit._pending is None
            and sheet._remote_verification is None
        )
        current = _table_reading(sheet) if ready else None
        stable = stable + 1 if current is not None and current == previous else 0
        previous = current
    assert stable >= 3, "Initial Main/guide work did not settle"
    old_row = _rare_cells(sheet)[2]
    old_geometry = _table_reading(sheet)[1]
    old_guards = sheet._remote_quote_guard_input()
    retained_before = sheet._current_rare_activity_display()
    assert retained_before is not None and retained_before.cells[3] == old_row[3]
    guard_results.clear()
    pending = []
    monkeypatch.setattr(main, "_request_rare_view", lambda *args: pending.append(args))
    blocked, entered = Event(), Event()

    def block_writer(_conn):
        entered.set()
        blocked.wait(10)

    assert writer.submit_nowait(block_writer) and entered.wait(10)
    try:
        if case == "guard_failure":

            def fail_reservation(_scope):
                raise RuntimeError("synthetic rare EDDN reservation failure")

            monkeypatch.setattr(sheet.engine._rare_eddn_watch, "reserve", fail_reservation)
        if case == "buyer_power":
            event = power_packet(NOW - timedelta(seconds=1), address=202, power="Edmund Mahon")
        elif case == "origin":
            event = market_message(11, BASE + timedelta(seconds=15), buy=0, sell=0, stock=0, demand=0)
        elif case == "buyer":
            event = market_message(22, BASE + timedelta(seconds=15), buy=0, sell=0, stock=0, demand=0)
        else:
            event = market_message(22, BASE + timedelta(seconds=15), buy=0, sell=1000, stock=0, demand=100)
        listener.process_message(event)
        deadline = time.monotonic() + 5
        while sheet._remote_verification is None and time.monotonic() < deadline:
            QTest.qWait(20)
        state = "failed" if case == "guard_failure" else "pending"
        assert sheet._remote_verification is not None and sheet._remote_verification[1] == state
        assert _rare_cells(sheet)[2] == old_row
        message = (
            ("Échec de l’actualisation" if language == "fr" else "Update failed")
            if case == "guard_failure"
            else ("Données de la proposition à revérifier." if language == "fr" else "Proposal data needs rechecking.")
        )
        assert message in sheet.facet_texts["todo"].toPlainText()
        assert all(abs(old - new) <= 2 for old, new in zip(old_geometry, _table_reading(sheet)[1], strict=True))
        assert view.hasFocus()
        assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
    finally:
        blocked.set()
    assert writer.barrier(10) and writer.failures == 0
    if case == "guard_failure":
        assert sheet.engine.rare_eddn_state == "error"
        assert sheet._current_rare_activity_display() is not None
        if mode == "role":
            old_owner = sheet._current_rare_activity_display().role_owner
            _store(sheet.engine, document(capacity=210))
            retained = sheet._current_rare_activity_display()
            assert retained is None or retained.role_owner != old_owner
        return
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        QTest.qWait(20)
        if (case == "confirmation" and sheet._remote_verification is None) or pending:
            break
    if case == "confirmation":
        assert sheet._remote_verification is None and pending == []
        assert _rare_cells(sheet)[2] == old_row
    else:
        assert len(pending) == 1
        if sheet._remote_verification is not None:
            assert sheet._remote_verification[1] == "pending"
        else:
            expected = (
                old_guards["powerplay"]
                if case == "buyer_power"
                else {
                    key: old_guards["purchase" if case == "origin" else "sale"].get(key)
                    for key in ("market_id", "commodity", "obs_id")
                }
            )
            assert any(item.get("status") == "changed" and item.get("identity") == expected for item in guard_results)
            assert sheet._remote_rare is None and sheet._current_rare_activity_display() is None
            assert _rare_cells(sheet)[2] != old_row
            assert not sheet.scenario_bar.buttons["sell_rare_goods"].isEnabled()
        _name, compute, receive = pending.pop()
        receive(compute())
        assert sheet._remote_rare is None or sheet._remote_rare[1].get("best") is None
