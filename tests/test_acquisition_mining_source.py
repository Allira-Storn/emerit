# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Acquisition support advice preserves source identity, distance origin and native clipboard admission."""

from __future__ import annotations

import copy
import sqlite3
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import acquisition_advice, i18n, sheet
from emerit import candidates as candidate_engine
from emerit.app import present
from emerit.catalog import PAD_RANK
from emerit.config import Settings
from emerit.powerplay import iso_utc
from emerit.records import StationSighting
from emerit.rules import MINING_ACTIVITY, load_rules
from emerit.storage import db, repo
from tests.test_candidates import _ring
from tests.test_mining_loops import AMBER, LINDEN, SUPPORT, TARGET, _afternoon

NOW = datetime(2026, 10, 3, 12, 42, tzinfo=UTC)
STAMP = iso_utc(NOW)
RULES = load_rules()
SUPPORT_NAME = "Appui"
TARGET_NAME = "Cible"


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return NOW if tz is not None else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def frozen_clocks(monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit import collector, powerplay, trials
    from emerit.app import engine as engine_module
    from emerit.app import live as live_module
    from emerit.app import qt as qt_module

    monkeypatch.setattr(engine_module, "datetime", FrozenDateTime)
    monkeypatch.setattr(qt_module, "datetime", FrozenDateTime)
    monkeypatch.setattr(live_module, "datetime", FrozenDateTime)
    monkeypatch.setattr(powerplay, "datetime", FrozenDateTime)
    monkeypatch.setattr(trials, "datetime", FrozenDateTime)
    if hasattr(collector, "datetime"):
        monkeypatch.setattr(collector, "datetime", FrozenDateTime)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")


def candidate(**extra: Any) -> dict[str, Any]:
    """A serialized owner result with an external support, not a newly selected source."""
    result: dict[str, Any] = {
        "system_address": TARGET,
        "system_name": TARGET_NAME,
        "status": "recommandable",
        "powerplay_state": "Unoccupied",
        "pp_activity": "acquisition",
        "best_activity": MINING_ACTIVITY,
        "chosen_activities": [MINING_ACTIVITY],
        "best_commodity": "bromellite",
        "best_station": "Synthetic Port",
        "merits_per_hour_est": 3000,
        "evidence": {
            "acquisition_source": {
                "address": SUPPORT,
                "name": SUPPORT_NAME,
                "state": "Fortified",
                "distance_ly": 17,
                "others": [{"name": "Closer support", "distance_ly": 1}],
            },
            "alternatives": [{"commodity": "bromellite", "method": "laser", "site": "Appui 3 A Ring"}],
        },
    }
    result.update(extra)
    return result


def guide(data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"candidate": candidate() if data is None else data, "generated_at": STAMP, "reference_system": "Origin"}


def setup_world(settings: Settings, *, known_sale_pads: bool = True) -> sqlite3.Connection:
    """Use the owner's synthetic journal replay; never write derived sessions or sales."""
    conn = _afternoon(settings)
    repo.upsert_system(conn, TARGET, TARGET_NAME, 100, 0, 0, STAMP)
    repo.upsert_system(conn, SUPPORT, SUPPORT_NAME, 117, 0, 0, STAMP)
    repo.upsert_system(conn, 999900, "Origin", 0, 0, 0, STAMP)
    _ring(conn, SUPPORT, SUPPORT_NAME, 3, "Appui 3", [("Appui 3 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, SUPPORT, SUPPORT_NAME, 3, "Appui 3 A Ring", {"bromellite": 2}, STAMP, "journal")
    if known_sale_pads:
        for market, name, services in ((AMBER, "Amber", ["dock", "rearm"]), (LINDEN, "Linden", ["dock"])):
            repo.upsert_station(
                conn,
                StationSighting(
                    market,
                    TARGET,
                    TARGET_NAME,
                    name,
                    "Outpost",
                    None,
                    1600.0,
                    None,
                    services,
                    False,
                    False,
                    "2026-10-03T12:38:00Z",
                    "journal",
                    max_pad="L",
                ),
            )
        offers = {
            row["market_id"]: row
            for row in repo.station_offers(conn, TARGET)
            if row["commodity"] == "bromellite" and row["market_id"] in (AMBER, LINDEN)
        }
        assert set(offers) == {AMBER, LINDEN}
        for offer in offers.values():
            assert PAD_RANK[offer["max_pad"]] >= PAD_RANK[settings.required_pad]
            assert offer["sell_price"] > 0
            assert datetime.fromisoformat(offer["observed_at"].replace("Z", "+00:00")) <= NOW
    return conn


def test_acquisition_can_sell_a_measured_coproduct_without_targeting_its_hotspot(settings: Settings) -> None:
    conn = setup_world(settings)
    try:
        repo.upsert_ring_signals(
            conn, SUPPORT, SUPPORT_NAME, 3, "Appui 3 A Ring", {"bromellite": 2}, STAMP, "journal", complete=True
        )
        result = candidate_engine.evaluate_one(
            conn, TARGET, TARGET_NAME, settings, RULES, now=NOW, methods=frozenset({"laser"})
        )
        assert result.best_commodity == "bromellite" and result.merits_per_hour_est > 0
        assert result.evidence["mining_quote"]["laser_hotspot_status"] == "confirmed"
        assert all(option["commodity"] != "tritium" for option in result.alternatives)
        receipt = result.evidence["mining_basket_receipt"]
        assert receipt["state"] == "complete"
        tritium = next(row for row in receipt["rows"] if row["commodity"] == "tritium")
        assert tritium["valued"] and tritium["tons"] == 20
        assert tritium["option"]["market_id"] == AMBER and tritium["option"]["site"] is None
        target_only = candidate_engine.evaluate_one(
            conn,
            TARGET,
            TARGET_NAME,
            settings,
            RULES,
            now=NOW,
            methods=frozenset({"laser"}),
            commodities=frozenset({"tritium"}),
        )
        assert target_only.best_commodity is None and not target_only.evidence.get("acquisition_source")
        assert MINING_ACTIVITY in candidate_engine.activity_blocks(target_only, RULES)
    finally:
        conn.close()


def test_unknown_sale_pads_do_not_fabricate_a_retained_support_or_copy(settings: Settings) -> None:
    conn = setup_world(settings, known_sale_pads=False)
    try:
        offers = [row for row in repo.station_offers(conn, TARGET) if row["market_id"] in (AMBER, LINDEN)]
        assert offers and all(row["max_pad"] is None for row in offers)
        selected = candidate_engine.evaluate_one(conn, TARGET, TARGET_NAME, settings, RULES, now=NOW)
        assert selected.pp_activity == "acquisition" and not selected.evidence.get("acquisition_source")
        assert MINING_ACTIVITY in candidate_engine.activity_blocks(selected, RULES)
        data = sheet.build(conn, selected, NOW, settings=settings, rules=RULES)
        banner = present.here_banner(data, None, RULES)
        assert banner is None or banner.get("acquisition_advice") is None
        advice = acquisition_advice.project(selected.as_row())
        assert advice is None or advice.copy_name is None
    finally:
        conn.close()


def test_unknown_support_ring_does_not_claim_no_compatible_mineral(settings: Settings) -> None:
    conn = setup_world(settings)
    try:
        repo.upsert_body_rings(
            conn,
            SUPPORT,
            SUPPORT_NAME,
            3,
            "Appui 3",
            "CommonResources",
            [{"name": "Appui 3 A Ring", "class": None}],
            100.0,
            STAMP,
            "journal",
        )
        selected = candidate_engine.evaluate_one(
            conn, TARGET, TARGET_NAME, settings, RULES, now=NOW, methods=frozenset({"laser"})
        )
        assert selected.pp_activity == "acquisition" and not selected.evidence.get("acquisition_source")
        reason = str(selected.evidence["acquisition_block"])
        assert "site ou méthode de minage à confirmer" in reason
        assert "aucun de leurs anneaux connus" not in reason
    finally:
        conn.close()


def test_owner_evaluation_names_target_as_distance_origin_without_changing_scores(settings: Settings) -> None:
    settings = replace(settings, reference_system="Origin")
    conn = setup_world(settings)
    try:
        selected = candidate_engine.evaluate_one(conn, TARGET, TARGET_NAME, settings, RULES, now=NOW)
        assert selected.pp_activity == "acquisition"
        assert selected.evidence["acquisition_source"]["address"] == SUPPORT
        assert selected.evidence["acquisition_source"]["distance_ly"] == 17
        assert selected.distance_ly == 100
        data = sheet.build(conn, selected, NOW, settings=settings, rules=RULES)
        before = copy.deepcopy(data)
        banner = present.here_banner(data, None, RULES)
        assert banner is not None
        advice = banner["acquisition_advice"]
        assert advice.source_name == SUPPORT_NAME and advice.target_name == TARGET_NAME
        assert advice.distance_origin == "consulted_target" and advice.role == "advice"
        assert "17,0 AL de Cible" in sheet.acquisition_advice_text(advice)
        assert "100" not in sheet.acquisition_advice_text(advice)
        text = sheet.render(data, settings, RULES, NOW)
        assert "17,0 AL de Cible" in text
        assert data == before
        assert selected.as_row() == before["candidate"]
    finally:
        conn.close()


def test_projection_follows_retained_support_and_is_immutable() -> None:
    data = candidate()
    before = copy.deepcopy(data)
    advice = acquisition_advice.project(data, generated_at=STAMP)
    assert advice is not None and advice.copy_name == SUPPORT_NAME
    assert advice.source_address == SUPPORT and advice.distance_ly == 17
    assert data == before
    with pytest.raises(FrozenInstanceError):
        advice.source_name = "Closer support"
    data["evidence"]["acquisition_source"]["name"] = "Changed later"
    assert advice.copy_name == SUPPORT_NAME


@pytest.mark.parametrize("distance", [None, -1, True, False, "17", float("inf"), float("nan")])
def test_unusable_distance_does_not_become_zero_or_remove_known_name(distance: Any) -> None:
    data = candidate()
    data["evidence"]["acquisition_source"]["distance_ly"] = distance
    advice = acquisition_advice.project(data)
    assert advice is not None and advice.distance_ly is None and advice.copy_name == SUPPORT_NAME
    assert sheet.acquisition_distance_text(advice) == "Distance depuis Cible inconnue"


def test_established_zero_is_displayed_and_missing_address_still_allows_exact_copy() -> None:
    data = candidate()
    data["evidence"]["acquisition_source"].update(address=None, distance_ly=0, name=" Exact &<Support> ")
    advice = acquisition_advice.project(data)
    assert advice is not None and advice.source_address is None
    assert advice.copy_name == " Exact &<Support> "
    assert sheet.acquisition_distance_text(advice) == "0,0 AL de Cible"


@pytest.mark.parametrize("source", [None, {}, "invalid", [], False, {"address": SUPPORT, "name": " "}])
def test_missing_or_unusable_source_never_substitutes_the_sale_target(source: Any) -> None:
    data = candidate()
    data["evidence"]["acquisition_source"] = source
    advice = acquisition_advice.project(data)
    assert advice is not None and advice.copy_name is None
    assert TARGET_NAME not in sheet.acquisition_advice_text(advice)
    assert "dans cette évaluation" in sheet.acquisition_advice_text(advice)


def test_same_address_different_name_is_not_an_external_mining_instruction() -> None:
    data = candidate()
    data["evidence"]["acquisition_source"].update(address=TARGET, name="Another spelling")
    advice = acquisition_advice.project(data)
    assert advice is not None and advice.issue == "same_address" and advice.copy_name is None
    assert "reste inconnu" in sheet.acquisition_advice_text(advice)
    assert "miner à Another spelling" not in sheet.acquisition_advice_text(advice)


@pytest.mark.parametrize("here, expected", [("Appui 3 A Ring", "EXPLOITER"), ("Appui 4 A Ring", "NEXT")])
def test_ring_branches_keep_source_and_distance_without_repeating_fallback(here: str, expected: str) -> None:
    data = candidate()
    data["evidence"]["ring_options"] = {
        "Appui 3 A Ring": {
            "options": [{"commodity": "bromellite", "usable": True, "merits_per_ton": 100, "station": "Port"}]
        },
        "Appui 4 A Ring": {
            "options": [{"commodity": "tritium", "usable": True, "merits_per_ton": 1, "station": "Port"}]
        },
    }
    state = {"session": {"body_name": here, "prospected": 0}}
    banner = present.here_banner(guide(data), state, RULES)
    assert banner is not None and banner["state"] == expected
    assert banner["acquisition_advice"].copy_name == SUPPORT_NAME
    assert "17,0 AL de Cible" in sheet.acquisition_advice_text(banner["acquisition_advice"])
    fallback = present.here_banner(guide(), None, RULES)
    assert fallback is not None and "miner à" not in fallback["phrase"]
    assert fallback["acquisition_advice"].copy_name == SUPPORT_NAME
    decided = present.guide_verdict(guide(), None, RULES)
    assert decided is not None and decided["phrase"].startswith("miner à Appui, puis vendre ici : viser ")
    assert fallback["text"] == decided["text"]
    synthesis = present.synthesis(guide(), None, RULES)
    assert synthesis is not None and synthesis.facts[0].value == decided["text"]
    assert "acquisition_target_phrase" not in present.guide_verdict(guide(data), state, RULES)


@pytest.mark.parametrize(
    "source",
    [None, {}, "invalid", {"address": SUPPORT, "name": " "}, {"address": TARGET, "name": "Another spelling"}],
)
def test_source_diagnostic_preserves_the_acquisition_rule_without_inventing_a_cause(
    settings: Settings, source: Any
) -> None:
    data = candidate()
    data["evidence"]["acquisition_source"] = source
    advice = acquisition_advice.project(data)
    assert advice is not None and advice.copy_name is None
    text = sheet._activity(data, settings, RULES)
    assert sheet.plain(text).startswith("Acquisition ; minage sans appui chiffrable : le minerai d'ici ne paie rien. ")
    assert text.endswith(sheet.acquisition_advice_text(advice))
    assert "aucun appui à portée n'a d'anneau" not in text


@pytest.mark.parametrize("proof", [{"refined": {"iridium": 1}}, {"noted": ["iridium"]}])
def test_known_planetary_ore_keeps_copy_without_reintroducing_a_task(proof: dict[str, Any]) -> None:
    data = candidate(best_commodity="iridium", site_kind="body")
    data["evidence"]["alternatives"] = [
        {"commodity": "iridium", "method": "planetary", "body": {"name": "Appui A 1 a", **proof}}
    ]
    assert sheet.ground_task(data) is None and not present.ground_task_actions(data)
    banner = present.here_banner(guide(data), None, RULES)
    assert banner is not None and banner["acquisition_advice"].copy_name == SUPPORT_NAME


@pytest.mark.parametrize("change", ["full", "excluded", "disabled", "other_activity", "blocked"])
def test_stop_exclusion_and_other_activity_do_not_receive_an_external_order(change: str) -> None:
    data = candidate()
    state = None
    if change == "full":
        data["evidence"]["cargo_capacity"] = 112
        state = {"hold": {"bromellite": 112}, "cargo_count": 112}
    elif change == "excluded":
        data.update(status="exclu", reasons=["synthetic exclusion"])
    elif change == "disabled":
        data.update(chosen_activities=["bounty_hunting"], best_commodity=None)
    elif change == "other_activity":
        data.update(best_activity="bounty_hunting", best_activity_label="Synthetic bounty")
    else:
        data["activity_scores"] = [{"key": MINING_ACTIVITY, "blocked": "synthetic block"}]
    banner = present.here_banner(guide(data), state, RULES)
    assert banner is not None and banner.get("acquisition_advice") is None


@pytest.fixture
def native_window(settings: Settings) -> Any:
    import time

    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtGui import QFont
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    settings = replace(settings, offline_mode=True, jobs_enabled=False, reference_system="Origin")
    conn = setup_world(settings)
    conn.close()
    app = QApplication.instance() or QApplication([])
    old_font = app.font()
    engine = None
    main = None
    try:
        app.setFont(QFont("Segoe UI", 9))
        engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
        # Admit the synthetic worker dependency before constructing a window with jobs disabled.
        engine._job_role_context()
        with engine._job_lock:
            engine._connection()
        assert engine.prepare_ranking_origin()
        main = MainWindow(engine, settings)
        main.timer.stop()
        main.open_system(TARGET, TARGET_NAME, facet="todo", allow_enrichment=False)
        main.show()
        main.activateWindow()
        app.processEvents()
        # Await the real origin and market response on this synthetic window, rather
        # than treating an initially painted cached advice as a completed request.
        main.consulted.refresh_guide()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.processEvents()
            if (
                main.consulted._guide_origin_pending is None
                and engine.ranking_origin_ready()
                and main._market_selection_stamp is not None
                and not main._market_strict_verification_required
                and main.consulted._acquisition_copy_current()
                and main.consulted.acquisition_advice_copy.isEnabled()
            ):
                break
            QTest.qWait(20)
        assert main.consulted._guide_origin_pending is None
        assert engine.ranking_origin_ready()
        assert main._market_selection_stamp is not None and not main._market_strict_verification_required
        assert main.consulted._acquisition_copy_current() and main.consulted.acquisition_advice_copy.isEnabled()
        yield app, engine, main
    finally:
        if main is not None:
            main.timer.stop()
            main.stop_views()
            engine.unsubscribe(main.listener)
            main.quitting = True
            main.close()
        if engine is not None:
            engine.stop()
        if main is not None:
            main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        app.setFont(old_font)


def test_native_keyboard_and_click_copy_only_support_and_preserve_global_state(native_window: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    app, engine, main = native_window
    panel = main.consulted
    assert panel.acquisition_advice_copy.isEnabled()
    before = (engine.reference_system, engine.live.snapshot(NOW), list(main.history), panel.facet())
    conn = db.connect_readonly(engine.settings.db_path)
    before_requests = conn.execute("SELECT count(*) FROM source_requests").fetchone()[0]
    try:
        app.clipboard().setText("Synthetic sentinel")
        panel.here_copy.setFocus(Qt.FocusReason.OtherFocusReason)
        for _ in range(80):
            QTest.keyClick(app.focusWidget() or main, Qt.Key.Key_Tab)
            if panel.acquisition_advice_copy.hasFocus():
                break
        assert panel.acquisition_advice_copy.hasFocus()
        QTest.keyClick(panel.acquisition_advice_copy, Qt.Key.Key_Space)
        assert app.clipboard().text() == SUPPORT_NAME
        app.clipboard().setText("Return sentinel")
        assert app.focusWidget() is panel.acquisition_advice_copy
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Return)
        assert app.clipboard().text() == SUPPORT_NAME
        app.clipboard().setText("Second sentinel")
        QTest.mouseClick(panel.acquisition_advice_copy, Qt.MouseButton.LeftButton)
        assert app.clipboard().text() == SUPPORT_NAME
        panel.here_copy.setFocus(Qt.FocusReason.OtherFocusReason)
        assert app.focusWidget() is panel.here_copy
        app.clipboard().setText("Outside support-copy sentinel")
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_Return)
        assert app.clipboard().text() != SUPPORT_NAME
        assert (engine.reference_system, engine.live.snapshot(NOW), list(main.history), panel.facet()) == before
        assert conn.execute("SELECT count(*) FROM source_requests").fetchone()[0] == before_requests
        assert conn.total_changes == 0
        panel.copy_guide_name()
        assert app.clipboard().text() == TARGET_NAME
    finally:
        conn.close()


def test_pending_changed_profile_refuses_old_copy_and_dates_the_kept_advice(native_window: Any) -> None:
    app, engine, main = native_window
    panel = main.consulted
    received = panel._acquisition_advice
    pending = []
    main._request_view = lambda name, compute, apply: pending.append((name, compute, apply))
    engine.mining_methods = frozenset({"planetary"})
    panel.refresh_guide()
    assert panel._acquisition_advice is received and panel.acquisition_advice_copy.isEnabled() is False
    assert panel.acquisition_advice_age.isHidden() is False
    assert "03/10 12:42 UTC" in panel.acquisition_advice_age.text()
    app.clipboard().setText("Unchanged sentinel")
    panel.copy_acquisition_name()
    assert app.clipboard().text() == "Unchanged sentinel"
    assert pending


def test_normal_consultation_market_choice_admits_fresh_copy_and_refuses_old_reply(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, engine, main = native_window
    panel = main.consulted
    main.open_system(TARGET, TARGET_NAME, facet="todo")
    assert panel._local_guide_address is None and panel._guide_key()[-1] is True
    assert panel.acquisition_advice_copy.isEnabled() and panel.acquisition_advice_age.isHidden()
    old = _captured_guide(panel, monkeypatch)
    pending = []
    monkeypatch.setattr(main, "_request_view", lambda name, compute, apply: pending.append((name, compute, apply)))
    engine.set_markets_excluded(TARGET, (AMBER,))
    assert engine.flush_writes(10)
    app.processEvents()
    assert panel._market_refresh_local and panel._guide_key()[-1] is False
    assert panel.acquisition_advice_copy.isEnabled() is False
    requests = [entry for entry in pending if entry[0] == panel._view("guide")]
    assert requests
    _name, compute, apply = requests[-1]
    fresh = compute()
    assert not fresh.get("error") and fresh["key"][-1] is False
    assert fresh["market_selection_stamp"] == panel._market_selection_stamp != old["market_selection_stamp"]
    assert engine.ranking_epoch_matches(fresh["ranking_epoch"])
    assert fresh["key"] == panel._guide_key()
    assert fresh["cache_context_generation"] == panel._cache_context_generation
    assert fresh["cache_projection_key"] == panel._cache_projection_key()
    assert fresh["cache_source_revision"] == main.sheet_cache.source_revision(TARGET, "guide")
    apply(fresh)
    assert panel._market_refresh_local is False and panel._guide_key()[-1] is True
    admitted = panel._guide_admitted_key, panel._guide_admitted_seq
    assert admitted == ((fresh["key"], fresh["reference_navigation"]), fresh["seq"])
    received = panel._acquisition_advice
    assert received is not None and received.copy_name == SUPPORT_NAME
    assert panel.acquisition_advice_copy.isEnabled() and panel.acquisition_advice_age.isHidden()
    app.clipboard().setText("Synthetic sentinel")
    panel.acquisition_advice_copy.click()
    assert app.clipboard().text() == SUPPORT_NAME
    panel._apply_guide(old)
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == admitted
    assert panel._acquisition_advice is received
    assert panel.acquisition_advice_copy.isEnabled() and panel.acquisition_advice_age.isHidden()
    app.clipboard().setText("Second sentinel")
    panel.acquisition_advice_copy.click()
    assert app.clipboard().text() == SUPPORT_NAME


def test_loading_and_error_remove_old_capture_immediately(native_window: Any) -> None:
    app, _engine, main = native_window
    panel = main.consulted
    panel._show_loading(SUPPORT, SUPPORT_NAME)
    assert panel._acquisition_advice is None and panel.acquisition_advice_row.isHidden()
    app.clipboard().setText("Unchanged sentinel")
    panel.copy_acquisition_name()
    assert app.clipboard().text() == "Unchanged sentinel"
    panel._apply_guide(RuntimeError("Synthetic failure"))
    assert panel._acquisition_advice is None and panel.acquisition_advice_row.isHidden()


def _captured_guide(panel: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Compute a real request envelope; only its scheduling is controlled by this test."""
    pending: list[Any] = []
    with monkeypatch.context() as held:
        held.setattr(panel.main, "_request_view", lambda name, compute, apply: pending.append((name, compute, apply)))
        panel.refresh_guide()
    _name, compute, _apply = next(item for item in pending if item[0] == panel._view("guide"))
    payload = compute()
    assert not payload.get("error") and panel.engine.ranking_epoch_matches(payload["ranking_epoch"])
    return payload


def test_admitted_new_source_rejects_late_old_reply_in_same_target(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _engine, main = native_window
    panel = main.consulted
    old = _captured_guide(panel, monkeypatch)
    seq = old["seq"] + 10
    old["seq"] = seq
    fresh = {**old, "seq": seq + 1, "banner": dict(old["banner"])}
    fresh["banner"]["acquisition_advice"] = replace(old["banner"]["acquisition_advice"], source_name="Fresh &<support>")
    panel._apply_guide(fresh)
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == (
        (fresh["key"], fresh["reference_navigation"]),
        fresh["seq"],
    )
    panel._apply_guide(old)
    assert panel._acquisition_advice.copy_name == "Fresh &<support>"
    panel.copy_acquisition_name()
    assert app.clipboard().text() == "Fresh &<support>"


@pytest.mark.parametrize("width", [1920, 1520, 944])
def test_full_plain_text_and_copy_focus_survive_resize_and_existing_rig_timer(
    native_window: Any, width: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import Qt

    app, _engine, main = native_window
    panel = main.consulted
    long_name = "Synthetic Support Sector " + "AA-A a1-1 &<Full Name> " * 6
    payload = _captured_guide(panel, monkeypatch)
    payload["seq"] += 10
    payload["banner"] = dict(payload["banner"])
    payload["banner"]["acquisition_advice"] = replace(payload["banner"]["acquisition_advice"], source_name=long_name)
    panel._apply_guide(payload)
    assert panel._guide_admitted_seq == payload["seq"] and long_name in panel.acquisition_advice_line.text()
    button = panel.acquisition_advice_copy
    button.setFocus(Qt.FocusReason.TabFocusReason)
    main.resize(width, 1080)
    app.processEvents()
    panel._refresh_rigs()
    app.processEvents()
    assert long_name in panel.acquisition_advice_line.text()
    assert panel.acquisition_advice_line.textFormat() == Qt.TextFormat.PlainText
    assert panel.acquisition_advice_line.wordWrap() and button.hasFocus()
    assert panel.acquisition_advice_copy is button
    button.click()
    assert app.clipboard().text() == long_name


def test_real_guide_request_rejects_a_revoked_epoch_before_painting(
    native_window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, engine, main = native_window
    panel = main.consulted
    payload = _captured_guide(panel, monkeypatch)
    admitted = panel._guide_admitted_key, panel._guide_admitted_seq
    advice = panel._acquisition_advice
    displayed = panel.acquisition_advice_line.text()
    navigation = panel._document_navigation
    assert panel._guide_key() == payload["key"] and payload["reference_navigation"] == navigation
    monkeypatch.setattr(engine, "_ranking_epoch", payload["ranking_epoch"] + "-revoked")
    panel._apply_guide(payload)
    assert panel._guide_stale
    assert (panel._guide_admitted_key, panel._guide_admitted_seq) == admitted
    assert panel._acquisition_advice is advice and panel.acquisition_advice_line.text() == displayed
    assert panel._document_navigation == navigation and panel._guide_key() == payload["key"]


def test_source_navigation_return_and_copy_have_separate_histories(native_window: Any) -> None:
    app, _engine, main = native_window
    panel = main.consulted
    original_facet = panel.facet()
    panel.copy_acquisition_name()
    assert app.clipboard().text() == SUPPORT_NAME and panel.facet() == original_facet
    panel.open_ground(SUPPORT, SUPPORT_NAME, "Appui 3")
    assert main.consulted.guide_address == SUPPORT and main.consulted.facet() == "ground"
    main.go_back()
    assert main.consulted.guide_address == TARGET and main.consulted.facet() == original_facet
    main.consulted.copy_acquisition_name()
    assert app.clipboard().text() == SUPPORT_NAME


def test_distance_and_name_survive_language_changes_without_translating_the_name() -> None:
    advice = acquisition_advice.project(candidate(), generated_at=STAMP)
    assert advice is not None
    previous = i18n.current()
    try:
        i18n.install("fr")
        assert "17,0" in sheet.acquisition_distance_text(advice)
        i18n.install("en")
        assert "17.0" in sheet.acquisition_distance_text(advice)
        assert advice.copy_name == SUPPORT_NAME and advice.target_name == TARGET_NAME
    finally:
        i18n.install(previous)
