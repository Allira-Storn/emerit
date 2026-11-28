# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Exercise mission consultation through a synthetic Engine and real Qt controls."""

from __future__ import annotations

import copy
import json

import pytest

from emerit import i18n, share, strategy
from emerit.storage import repo
from tests.test_bgs_mission_facts import NOW, effect, influence, mission, seed

pytest.importorskip("PySide6")


@pytest.fixture(params=("fr", "en"))
def language(request):
    i18n.install(request.param)
    yield request.param
    i18n.install("fr")


@pytest.fixture
def window(settings, conn, language):
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    seed(
        conn,
        [
            mission(effect("A Corp", influence(), influence(None, "DownBad", None)), effect(None, influence())),
            mission(effect("A Corp", influence(12, "DownBad", "+")), effect("B Corp", influence(11, "UpGood", ""))),
            {"event": "MissionCompleted", "Faction": "Giver"},
            {"event": "RedeemVoucher", "Type": "bounty", "Amount": 300, "Faction": "Followed Guild"},
        ],
    )
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_factions(conn, 100, [{"name": "Followed Guild", "influence": 0.5}], NOW.isoformat(), "eddn")
    conn.execute("COMMIT")
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction("Followed Guild")
    engine.set_activity_signature("Synthetic Commander")
    main = None
    try:
        main = MainWindow(engine, settings)
        main.timer.stop()
        main.resize(944, 850)
        main.show()
        app.processEvents()
        yield main
    finally:
        try:
            if main is not None:
                if main.squad_page.share_dialog:
                    main.squad_page.share_dialog.reject()
                engine.unsubscribe(main.listener)
                main.close()
            else:
                engine.listeners.clear()  # Do not notify a partially constructed Qt window on shutdown.
        finally:
            engine.stop()
            app.processEvents()


def consult(window):
    window.show_recap("merits")
    squad = window.squad_page
    squad.card_faction.clicked.emit("faction")
    squad.bgs.mode_box.setCurrentIndex(squad.bgs.mode_box.findData("missions"))
    return squad, squad.bgs.missions


def choose_a(view):
    row = next(row for row in range(view.faction_table.rowCount()) if view.faction_table.row_key(row) == "acorp")
    view.faction_table.selectRow(row)


def test_discovery_survives_followed_bounties_and_local_consultation_has_no_business_reader(
    window, conn, monkeypatch, language
):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window.show_recap("merits")
    squad = window.squad_page
    assert squad.data["totals"]["faction"]["bounties"] == 300
    assert squad.mission_discovery.isHidden()
    assert not squad.card_faction.isHidden() and "3" in squad.card_faction.value.text()
    before = repo.get_meta(conn, strategy.FACTION_META_KEY)
    with monkeypatch.context() as guard:
        guard.setattr(window.engine, "_read", lambda: pytest.fail("no business reader for a received view"))
        guard.setattr(window.engine, "recap", lambda *_a, **_k: pytest.fail("no new calculation for a local choice"))
        guard.setattr(window, "open_system", lambda *_a, **_k: pytest.fail("a faction is not a system link"))
        squad.card_faction.clicked.emit("faction")
        squad.bgs.mode_box.setCurrentIndex(squad.bgs.mode_box.findData("missions"))
        view = squad.bgs.missions
        assert squad.current_tab() == "bgs" and squad.bgs.mode_box.currentData() == "missions"
        assert view.faction_table.rowCount() == 2 and view.faction_table.currentRow() == -1
        row = next(row for row in range(2) if view.faction_table.row_key(row) == "acorp")
        point = view.faction_table.visualItemRect(view.faction_table.item(row, 0)).center()
        QTest.mouseClick(view.faction_table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        assert view.selected_key == "acorp" and view.detail_kind is None
        assert view.details_button.isEnabled() and "2" in view.details_button.text()
        view.details_button.click()
        assert view.detail_kind == "faction" and view.detail_table.rowCount() == 2
        assert all(view.detail_table.row_system(row) is None for row in range(2))
        assert "Eleven" in view.detail_table.item(0, 2).text()
        view.back_button.click()
        assert view.selected_key == "acorp"
        view.unattributed_button.click()
        assert view.detail_kind == "unattributed" and view.detail_table.rowCount() == 2
        assert not view.share_button.isEnabled()
        view.back_button.click()
        squad.show_tab("merits")
        squad.show_tab("bgs")
        QApplication.processEvents()
        assert view.selected_key == "acorp" and repo.get_meta(conn, strategy.FACTION_META_KEY) == before


def test_empty_followed_card_does_not_hide_other_missions(window, conn, language):
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM journal_events WHERE event='RedeemVoucher'")
    conn.execute("COMMIT")
    window.engine.forget_recap()
    window.show_recap("merits")
    squad = window.squad_page
    assert not any(squad.data["totals"]["faction"].values())
    assert squad.mission_discovery.isHidden()
    assert not squad.card_faction.isHidden() and "2" in squad.card_faction.value.text()
    squad.card_faction.clicked.emit("faction")
    assert len(squad.bgs.all_factions.snapshot["facts"]["factions"]) == 2


def test_missions_remain_available_without_a_followed_faction(window, language):
    window.engine.set_strategy_faction("")
    squad, view = consult(window)
    assert squad.data["faction"] is None
    assert view.faction_table.rowCount() == 2
    choose_a(view)
    view.details_button.click()
    assert view.detail_table.rowCount() == 2 and view.share_button.isEnabled()


def test_disappearing_selected_faction_returns_to_summary_without_selecting_another(window, conn, language):
    squad, view = consult(window)
    choose_a(view)
    view.details_button.click()
    conn.execute("BEGIN IMMEDIATE")
    for row in conn.execute("SELECT event_id,payload FROM journal_events WHERE event='MissionCompleted'").fetchall():
        payload = json.loads(row["payload"])
        if isinstance(payload.get("FactionEffects"), list):
            payload["FactionEffects"] = [item for item in payload["FactionEffects"] if item.get("Faction") != "A Corp"]
            conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(payload), row["event_id"]))
    conn.execute("COMMIT")
    window.engine.forget_recap()
    squad.refresh(force=True)
    assert view.selected_key is None and view.detail_kind is None
    assert view.faction_table.rowCount() == 1 and view.faction_table.currentRow() == -1
    assert not view.share_button.isEnabled()
    assert view.status.text() == i18n.interface().tr(
        "La faction sélectionnée n'apparaît plus dans ce calcul. Choisis-en une dans la liste."
    )


def test_personal_mission_preview_keeps_its_displayed_payload_language_and_scope(window, conn, monkeypatch, language):
    from PySide6.QtWidgets import QApplication

    from emerit import vault
    from emerit.app.engine import WEBHOOK_META_KEYS

    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, WEBHOOK_META_KEYS["activity_bgs"], "SyntheticCiphertext")
    conn.execute("COMMIT")
    monkeypatch.setattr(vault, "unprotect", lambda _value: "https://discord.com/api/webhooks/1/Synthetic")
    window.engine.forget_recap()
    squad, view = consult(window)
    choose_a(view)
    sent = []
    pending = []
    monkeypatch.setattr(
        window.engine,
        "share_send",
        lambda kind, payload, **guards: sent.append((kind, payload, guards)) or "Synthetic sent",
    )
    monkeypatch.setattr(window, "_request_once", lambda name, compute, apply: pending.append((name, compute, apply)))
    view.share_button.click()
    dialog = squad.share_dialog
    assert dialog is not None and dialog.kind == "activity_bgs" and sent == []
    payload = copy.deepcopy(dialog.payload)
    captured_lang = dialog.lang
    body = json.dumps(payload, ensure_ascii=False)
    assert "A Corp" in body and "Giver" in body
    assert all(
        word not in body for word in ("B Corp", "Followed Guild", "Origin", "event_id", "SystemAddress", "Reward")
    )
    squad.set_period("7d")
    captured_generation = dialog.personal_context["identity"]["generation"]
    captured_revision = dialog.personal_context["route_revision"]
    with monkeypatch.context() as guard:
        guard.setattr(window.engine, "_read", lambda: pytest.fail("copying and sending use the displayed message"))
        dialog.copy_button.click()
        assert QApplication.clipboard().text() == share.to_markdown(payload, lang=captured_lang)
        assert dialog.payload == payload and sent == []
        dialog.send_button.click()
        dialog.send_button.click()
        assert len(pending) == 1 and sent == []
        result = pending[0][1]()
        assert sent == [
            (
                "activity_bgs",
                payload,
                {"expected_generation": captured_generation, "expected_route_revision": captured_revision},
            )
        ]
        pending[0][2](result)


def test_repeated_invalidations_preserve_the_received_detail_scroll(window, conn, language):
    from PySide6.QtWidgets import QApplication

    conn.execute("BEGIN IMMEDIATE")
    last = conn.execute("SELECT MAX(event_id) FROM journal_events").fetchone()[0]
    for index in range(60):
        key = last + index + 1
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
            " VALUES(?,1,?,0,?,'MissionCompleted',?,?)",
            (
                key,
                key,
                f"2026-10-25T10:01:{index:02}Z",
                json.dumps(mission(effect("A Corp", influence()))),
                NOW.isoformat(),
            ),
        )
    conn.execute("COMMIT")
    window.engine.forget_recap()
    squad, view = consult(window)
    choose_a(view)
    view.details_button.click()
    QApplication.processEvents()
    bar = view.detail_table.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(min(5, bar.maximum()))
    before = bar.value()
    assert before > 0
    for _ in range(2):
        window.engine.forget_recap()
        squad.invalidate_missions()
    squad.refresh(force=True)
    QApplication.processEvents()
    assert bar.maximum() > 0
    assert view.detail_kind == "faction" and bar.value() == min(before, bar.maximum())


@pytest.mark.parametrize("detail", ("faction", "unattributed"))
def test_return_to_a_scrolling_faction_summary_keeps_its_received_position(window, conn, language, detail):
    from PySide6.QtWidgets import QApplication

    conn.execute("BEGIN IMMEDIATE")
    last = conn.execute("SELECT MAX(event_id) FROM journal_events").fetchone()[0]
    for index in range(20):
        key = last + index + 1
        payload = mission(effect(f"Zeta Example {index:02}", influence()))
        conn.execute(
            "INSERT INTO journal_events(event_id,file_id,line_no,byte_offset,timestamp,event,payload,ingested_at)"
            " VALUES(?,1,?,0,?,'MissionCompleted',?,?)",
            (key, key, f"2026-10-25T10:01:{index:02}Z", json.dumps(payload), NOW.isoformat()),
        )
    conn.execute("COMMIT")
    window.engine.forget_recap()
    squad, view = consult(window)
    QApplication.processEvents()
    view.faction_table.selectRow(5)
    selected = view.selected_key
    bar = view.faction_table.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(min(5, bar.maximum()))
    before = bar.value()
    assert before > 0
    if detail == "faction":
        view.details_button.click()
        for _ in range(2):
            window.engine.forget_recap()
            squad.invalidate_missions()
        squad.refresh(force=True)
    else:
        view.unattributed_button.click()
    view.back_button.click()
    QApplication.processEvents()
    assert view.selected_key == selected and view.pages.currentWidget() is view.faction_table
    assert bar.maximum() > 0 and bar.value() == min(before, bar.maximum())


def test_generation_rejects_a_direct_old_result_and_old_failure_in_the_ui(window, monkeypatch, language):
    window.show_recap("bgs")
    squad = window.squad_page
    pending = []
    original = window._request_view
    monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: pending.append((compute, apply)))
    squad.refresh(force=True)
    old = pending[-1][0]()
    window.engine.forget_recap()
    pending[-1][1](old)
    assert squad.stale and squad.bgs.snapshot is None
    assert not squad.bgs.missions.share_button.isEnabled()
    monkeypatch.setattr(window, "_request_view", original)
    squad.refresh(force=True)
    accepted = squad.bgs.snapshot
    squad._receive_recap((*old[:3], RuntimeError("obsolete failure")))
    assert squad.bgs.snapshot is accepted and "obsolete failure" not in squad.bgs.status.text()


def test_period_a_b_a_keeps_the_latest_ticket_even_for_the_same_generation(window, monkeypatch, language):
    window.show_recap("bgs")
    squad = window.squad_page
    pending = []
    monkeypatch.setattr(window, "_request_view", lambda name, compute, apply: pending.append((compute, apply)))
    squad.refresh(force=True)
    squad.set_period("7d")
    squad.set_period("tick")
    old = pending[0][0]()
    latest = pending[-1][0]()
    pending[-1][1](latest)
    accepted = squad.bgs.snapshot
    pending[0][1](old)
    pending[0][1]((*old[:3], RuntimeError("obsolete A failure")))
    assert squad.bgs.snapshot is accepted and "obsolete A" not in squad.bgs.status.text()


@pytest.mark.parametrize("visible", ("merits", "bgs", "sessions", "hidden"))
def test_committed_actions_use_existing_ui_coalescing_and_leave_hidden_or_sessions_idle(
    window, monkeypatch, language, visible
):
    window.show_recap(visible if visible != "hidden" else "merits")
    if visible == "hidden":
        window.tabs.setCurrentWidget(window.settings_page)
    window.pending.clear()
    window.coalesce.stop()
    calls = []
    monkeypatch.setattr(window.squad_page, "refresh", lambda **kwargs: calls.append(kwargs))
    for _ in range(2):
        window.engine.forget_recap()
        window.on_engine_event(
            "recap_committed",
            {"generation": window.engine.recap_generation(), "missions": True, "bgs": True, "merits": False},
        )
    assert calls == []
    window.coalesce.stop()
    window.flush_pending()
    assert calls == ([{"force": True}] if visible in ("merits", "bgs") else [])
