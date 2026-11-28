# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ground task navigation carries a local, captured place without changing surveys or guidance."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from emerit import checks, guide, i18n, terms
from emerit.app import ground_feedback, views
from emerit.app.engine import AppEngine
from emerit.app.qt import MainWindow
from emerit.config import Settings
from emerit.storage import db, repo, schema
from tests.conftest import ensure_windows_fonts
from tests.test_candidates import _system
from tests.test_check_presentation import row

NOW = datetime(2026, 10, 8, 10, tzinfo=UTC)
STAMP = "2026-10-08T10:00:00Z"
A, B, C = 101, 202, 303
NAMES = {A: "Synthetic A", B: "Synthetic B", C: "Synthetic C"}
BODY = "Synthetic A 1"
OTHER = "Synthetic A 2"
SUPPORT = "Synthetic B 1"


@pytest.fixture
def window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    old_font = app.font()
    if os.name == "nt":
        ensure_windows_fonts()
        app.setFont(QFont("Segoe UI", 9))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    conn.execute("BEGIN IMMEDIATE")
    for address, name in NAMES.items():
        _system(conn, address, name, settings.power, "Fortified")
    for address, number, body, locations in ((A, 1, BODY, 3), (A, 2, OTHER, 2), (B, 1, SUPPORT, 0)):
        repo.upsert_body(
            conn, address, NAMES[address], number, body, "Rocky body", "rocky", True, 1200, 0.12, STAMP, "journal"
        )
        if locations:
            repo.upsert_body_mining_locations(conn, address, NAMES[address], number, body, locations, STAMP, "journal")
    conn.commit()
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    requested: list[int] = []
    monkeypatch.setattr(engine, "request_enrichment", lambda address, name=None: requested.append(address))
    engine.live.feed_events(
        [{"timestamp": STAMP, "event": "Location", "StarSystem": NAMES[A], "SystemAddress": A, "Docked": False}]
    )
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    main = MainWindow(engine, settings)
    main.resize(944, 800)
    main.show()
    main.here.refresh_guide()
    app.processEvents()
    requested.clear()
    main.enrichment_calls = requested
    try:
        yield main
    finally:
        main.timer.stop()
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.quitting = True
        main.close()
        engine.stop()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        app.setFont(old_font)
        i18n.install("fr")
        terms.install("fr")


def action(address: Any = A, body: str | None = BODY) -> dict[str, Any]:
    return {"action": "open_ground", "system_address": address, "system_name": NAMES.get(address), "body_name": body}


def move(window: Any, address: int) -> None:
    window.engine.live.feed_events(
        [{"timestamp": STAMP, "event": "FSDJump", "StarSystem": NAMES[address], "SystemAddress": address}]
    )


def test_same_sheet_opens_its_body_without_guidance_or_collection(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(window.guide, "go_to", lambda *args: calls.append(args))
    monkeypatch.setattr(window.engine, "save_ground_spot", lambda *args: calls.append(args))
    monkeypatch.setattr(window.engine, "save_ground_deposit", lambda *args: calls.append(args))
    route = window.engine.route()
    window.here._follow_task_link(action(body=OTHER))
    assert window.tabs.currentWidget() is window.here and not window.history
    assert window.here.facet() == "ground" and window.here.ground_panel.body == OTHER
    assert not window.here.guide_allows_enrichment()
    assert window.engine.route() == route and calls == window.enrichment_calls == []
    window.here._follow_task_link(action())  # same tab: selection still happens
    assert window.here.ground_panel.body == BODY


@pytest.mark.parametrize(
    "link", [action(None), action(True), action("101"), {"action": "unknown", "step": object()}, {}]
)
def test_incomplete_or_unknown_actions_never_start_guidance(
    window: Any, monkeypatch: pytest.MonkeyPatch, link: Any
) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(window.guide, "go_to", lambda *args: calls.append(args))
    window.here._follow_task_link(link)
    assert not calls and not window.history


def test_the_legacy_session_link_still_guides(window: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    target = guide.point(BODY, 1, 2, system_address=A, system=NAMES[A])
    monkeypatch.setattr(window.guide, "go_to", calls.append)
    window.here._follow_task_link({"step": target})
    assert calls == [target]


def test_other_system_opens_locally_and_history_keeps_the_local_permission(window: Any) -> None:
    window.open_system(A, NAMES[A], facet="ground", allow_enrichment=False, ground_body=OTHER)
    window.enrichment_calls.clear()
    window.consulted._follow_task_link(action(B, SUPPORT))
    assert window.consulted.guide_address == B and window.consulted.ground_panel.body == SUPPORT
    assert window.history[-1].address == A and not window.history[-1].allow_enrichment
    window.go_back()
    assert window.consulted.guide_address == A and window.consulted.ground_panel.body == OTHER
    assert not window.consulted.guide_allows_enrichment() and window.enrichment_calls == []
    window.open_system(A, NAMES[A])
    assert window.consulted.guide_allows_enrichment() and window.enrichment_calls


def test_local_recalculations_stay_local_but_the_next_here_system_does_not(window: Any) -> None:
    window.here.open_ground(A, NAMES[A], BODY)
    window.here.refresh_guide()
    window.here._guide_event()
    assert not window.enrichment_calls
    move(window, B)
    window.here.refresh_guide()
    assert window.here.guide_address == B and window.here.guide_allows_enrichment()
    assert window.enrichment_calls == [B]


def test_the_worker_uses_the_captured_position_and_old_answers_cannot_move_the_sheet(window: Any) -> None:
    sheet = window.here
    sheet.open_ground(A, NAMES[A], BODY)
    old_key = sheet._guide_key()
    move(window, B)
    payload = sheet._compute_guide(old_key)
    assert payload["address"] == A and not window.enrichment_calls
    sheet.refresh_guide()
    sheet._apply_guide(payload)
    assert sheet.guide_address == B


def test_a_click_after_a_jump_keeps_its_captured_destination(window: Any) -> None:
    move(window, B)
    window.here._follow_task_link(action())
    assert window.tabs.currentWidget() is window.consulted
    assert window.consulted.guide_address == A and window.consulted.ground_panel.body == BODY
    assert not window.enrichment_calls


@pytest.mark.parametrize("new_rendered", [False, True])
def test_an_old_composition_failure_cannot_stop_loading_or_replace_the_new_system(
    window: Any, monkeypatch: pytest.MonkeyPatch, new_rendered: bool
) -> None:
    held: list[Any] = []
    original_request = window._request_view

    def request(name: str, compute: Any, apply: Any) -> None:
        if name == "consulted:guide":
            held.append((compute, apply))
        else:
            original_request(name, compute, apply)

    original_collection = window.engine.collection_state

    def collection(address: Any) -> Any:
        if address == B:
            raise OSError("Synthetic old composition failure")
        return original_collection(address)

    monkeypatch.setattr(window, "_request_view", request)
    monkeypatch.setattr(window.engine, "collection_state", collection)
    window.here.open_ground(B, NAMES[B], SUPPORT)
    old_compute, old_apply = held.pop()
    # The failure is already queued for delivery when the player opens C.
    old_failure = old_compute()
    assert old_failure["error"] == "Synthetic old composition failure"
    window.consulted.open_ground(C, NAMES[C])
    new_compute, new_apply = held.pop()
    if new_rendered:
        new_apply(new_compute())
    sheet = window.consulted
    before = (sheet.here_name.text(), sheet.verdict_word.text(), sheet._loading, sheet.here_busy.isHidden())
    old_apply(old_failure)
    # In the actual worker, an applier with the same view name may already have been replaced.
    new_apply(old_failure)
    assert (sheet.here_name.text(), sheet.verdict_word.text(), sheet._loading, sheet.here_busy.isHidden()) == before
    if not new_rendered:
        new_apply(new_compute())
    assert sheet.guide_address == C and sheet._loading is None


def test_a_pinned_sheet_keeps_its_own_panel_for_a_same_system_link(window: Any) -> None:
    window.open_system(A, NAMES[A])
    window.pins.pin(A, NAMES[A], "todo")
    history = list(window.history)
    window.consulted._follow_task_link(action(body=OTHER))
    assert window.tabs.currentWidget() is window.consulted and window.history == history
    assert window.consulted.ground_panel.body == OTHER and window.pins.model.is_pinned(A)


def test_a_known_unevaluated_place_keeps_ground_access_and_recovers_normal_facets(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app import present

    original = window.engine.guide

    def unevaluated(*args: Any, **kwargs: Any) -> Any:
        data = original(*args, **kwargs)
        return {**data, "candidate": None, "document": None}

    monkeypatch.setattr(window.engine, "guide", unevaluated)
    window.here.open_ground(B, NAMES[B], SUPPORT)
    sheet = window.consulted
    assert sheet.guide_address == B and sheet.facet() == "ground" and sheet.ground_panel.body == SUPPORT
    assert sheet.here_splitter.isVisible() and sheet.facet_bar.isVisible()
    assert sheet.here_tasks.isHidden() and sheet.here_recap.isHidden() and sheet._here_empty_holder.isHidden()
    assert all(
        sheet.facet_bar.isTabEnabled(present.SHEET_FACETS.index(key))
        for key in ("ground", "markets", "powerplay", "todo")
    )
    assert sheet.facet_bar.isTabEnabled(present.SHEET_FACETS.index("measures"))
    assert not sheet.facet_bar.isTabEnabled(present.SHEET_FACETS.index("mining"))
    sheet.show_facet("measures")
    QApplication.processEvents()
    assert sheet.facet() == "measures" and sheet._combat_address == B
    assert i18n.tr("Ton combat observé") in sheet.facet_texts["measures"].toPlainText()
    assert not window.enrichment_calls
    sheet.show_facet("markets")
    assert sheet.facet() == "markets" and sheet.markets_panel.address == B
    sheet.refresh_guide()
    assert sheet.facet() == "markets" and sheet.here_splitter.isVisible()
    sheet.show_facet("ground")
    monkeypatch.setattr(window.engine, "guide", original)
    sheet.refresh_guide()
    assert all(sheet.facet_bar.isTabEnabled(index) for index in range(sheet.facet_bar.count()))
    assert not sheet.here_tasks.isHidden() and not sheet.here_recap.isHidden()
    sheet.show_facet("mining")
    assert sheet.facet() == "mining"
    sheet.show_facet("ground")
    assert sheet.ground_panel.body == SUPPORT and not window.enrichment_calls


def test_no_system_keeps_the_original_empty_state(window: Any) -> None:
    sheet = window.consulted
    sheet.followed = None
    sheet.refresh_guide()
    assert sheet.guide_address is None and sheet.here_splitter.isHidden()
    assert not sheet._here_empty_holder.isHidden()


@pytest.mark.parametrize("origin", ["here", "consulted", "pinned"])
@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_captured_support_header_never_takes_the_players_new_system(
    window: Any, monkeypatch: pytest.MonkeyPatch, origin: str, language: str
) -> None:
    i18n.install(language)
    if origin != "here":
        window.open_system(A, NAMES[A])
        if origin == "pinned":
            window.pins.pin(A, NAMES[A], "todo")
    source = window.here if origin == "here" else window.consulted
    move(window, C)
    source.open_ground(B, NAMES[B], SUPPORT)
    sheet = window.consulted
    assert sheet.here_name.text() == sheet.guide_system_name == NAMES[B]
    assert sheet.guide_address == B and sheet.ground_panel.body == SUPPORT
    original = window.engine.guide

    def absent(*args: Any, **kwargs: Any) -> Any:
        data = original(*args, **kwargs)
        return {**data, "candidate": None, "document": None}

    monkeypatch.setattr(window.engine, "guide", absent)
    sheet.refresh_guide()
    assert sheet.here_name.text() == sheet.guide_system_name == NAMES[B]
    assert sheet.guide_address == sheet.ground_panel.address == B and sheet.ground_panel.body == SUPPORT
    assert NAMES[C] not in sheet.here_name.text() and not sheet.guide_allows_enrichment()
    monkeypatch.setattr(window.engine, "guide", original)
    sheet.refresh_guide()
    assert sheet.here_name.text() == NAMES[B] and sheet.guide_address == B


@pytest.mark.parametrize("language", ["fr", "en"])
def test_a_missing_body_has_a_separate_persistent_local_notice(window: Any, language: str) -> None:
    i18n.install(language)
    missing = "Synthetic A missing body"
    window.here.open_ground(A, NAMES[A], missing)
    panel = window.here.ground_panel
    assert panel.body in (BODY, OTHER) and missing not in [item["name"] for item in panel.tab_bodies()]
    assert missing in panel.navigation_message.text() and not panel.navigation_message.isHidden()
    assert panel._read_status == "ready" and not panel.read_message.text()
    assert panel.summary_scroll.maximumHeight() <= 80
    window.here._show_ground()
    assert missing in panel.navigation_message.text()
    panel.open_body(OTHER)
    assert not panel.navigation_message.text()


def test_body_request_survives_read_failure_and_is_only_resolved_by_its_system(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = window.here.ground_panel
    pending: list[Any] = []
    monkeypatch.setattr(window, "_request_once", lambda name, compute, apply: pending.append((compute, apply)))
    panel.show_system(A, NAMES[A], preferred_body=OTHER)
    first = pending.pop()
    first[1](OSError("private synthetic failure"))
    assert panel._read_status == "error" and not panel.navigation_message.text()
    assert panel._navigation_body == (A, OTHER)
    panel._load_survey(force=True)
    second = pending.pop()
    second[1](second[0]())
    assert panel.body == OTHER and not panel._navigation_body
    panel.show_system(B, NAMES[B], preferred_body=SUPPORT)
    third = pending.pop()
    first[1](first[0]())
    assert panel.address == B and panel.body is None
    third[1](third[0]())
    assert panel.body == SUPPORT and not panel.navigation_message.text()


def test_navigation_restores_drafts_errors_and_fold_without_writing(
    window: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sheet = window.here
    sheet.open_ground(A, NAMES[A], BODY)
    panel = sheet.ground_panel
    panel._open_form()
    panel.number.setValue(2)
    panel.note.setText("Retain this draft")
    panel.coordinates.setText("invalid coordinate")
    intent = ground_feedback.Intent(1, A, NAMES[A], BODY, "state", "fixture", "line", (), "exhausted", "fixture")
    result = panel._feedback.start(intent, "Saved")
    panel._feedback.finish(result, OSError("Hidden"))
    panel._show_feedback()
    panel.form_toggle.setChecked(False)
    calls: list[Any] = []
    monkeypatch.setattr(window.engine, "save_ground_spot", lambda *args: calls.append(args))
    sheet.open_ground(A, NAMES[A], OTHER)
    sheet.open_ground(A, NAMES[A], BODY)
    assert panel.note.text() == "Retain this draft" and panel.coordinates.text() == "invalid coordinate"
    assert not panel.form_toggle.isChecked() and panel.coordinates_field.readout.text()
    assert result in panel._feedback.for_context((A, BODY), "line") and not calls
    panel.number.setFocus(Qt.FocusReason.OtherFocusReason)
    sheet.refresh_guide()
    assert QApplication.focusWidget() is panel.number


@pytest.mark.parametrize("cause", ["check", "needs_enrichment", "station_body"])
def test_local_engine_guide_preserves_data_and_never_requests_enrichment(
    settings: Settings, conn: Any, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    candidate = row(checks.Point("synthetic", "synthetic", kind="stations", automatic=cause == "check"))
    evidence = candidate["evidence"]
    if cause == "needs_enrichment":
        evidence["needs_enrichment"] = True
    if cause == "station_body":
        from emerit import sheet

        monkeypatch.setattr(sheet, "surface_bodies_missing", lambda stations: True)
    monkeypatch.setattr(views, "guide_view", lambda *args, **kwargs: {"candidate": candidate})
    calls: list[Any] = []
    monkeypatch.setattr(engine, "request_enrichment", lambda *args: calls.append(args))
    try:
        local = engine.guide(A, NAMES[A], allow_enrichment=False)
        assert not calls
        normal = engine.guide(A, NAMES[A])
        assert local == normal and len(calls) == 1
        assert conn.execute("SELECT COUNT(*) FROM source_requests").fetchone()[0] == 0
    finally:
        engine.stop()
