# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""A nearby search supplies an origin that the rare-plan worker checks before adding a loop."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event, current_thread

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, terms
from emerit.app.engine import RareReadVersionChanged
from emerit.storage import db
from tests.test_d319_history_route_admission import _seed
from tests.test_rare_dedicated_lane_20261104 import pump_until
from tests.test_rare_dedicated_lane_20261104 import running as running
from tests.test_rare_nearby_plan_domain_20261104 import _hint_only_origin, _mask_with_recent_captures
from tests.test_rare_ship_plan import capture
from tests.test_ship_roles_engine import owner as owner


def _received_scene(running, monkeypatch):
    main, engine, _requests, _releases = running
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _hint_only_origin(conn)
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=12")
        _mask_with_recent_captures(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()
    calls = _record_attempts(engine, monkeypatch, engine.rare_circuit_plan)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(lambda: control._automatic_received and control._shown is not None)
    _await_orientation_committed(main, engine)
    search = main.rare_nearby_panel
    search.center.setText("Target")
    search.radius.setValue(100.0)
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and control._automatic_received
            and control._shown is not None
            and control._shown.packet["plan"].get("nearby_extension", {}).get("reason") == "added"
        )
    )
    assert _successful_attempts(calls) == 2
    return main, engine, control, search, calls


def _record_attempts(engine, monkeypatch, read):
    calls = []

    def observed(address, **kwargs):
        attempt = {"address": address, "options": kwargs, "outcome": "pending", "thread": current_thread().name}
        calls.append(attempt)
        try:
            result = read(address, **kwargs)
        except RareReadVersionChanged as exc:
            attempt.update(outcome="version_changed", identity=exc.database_identity)
            raise
        except Exception:
            attempt["outcome"] = "unexpected_error"
            raise
        attempt["outcome"] = "success"
        return result

    monkeypatch.setattr(engine, "rare_circuit_plan", observed)
    return calls


def _successful_attempts(calls):
    """Count successful plans only after proving any retry followed a real version refusal."""
    successes = 0
    index = 0
    while index < len(calls):
        attempt = calls[index]
        if attempt["outcome"] == "version_changed":
            assert index + 1 < len(calls)
            retry = calls[index + 1]
            assert retry["outcome"] == "success"
            assert retry["address"] == attempt["address"]
            identity = attempt["identity"]
            assert isinstance(identity, tuple) and len(identity) == 2
            assert all(type(part) is int for part in identity)
            assert retry["options"]["request"][1:] == attempt["options"]["request"][1:]
            assert retry["options"]["context_stamp"] == attempt["options"]["context_stamp"]
            assert retry["options"].get("nearby") is attempt["options"].get("nearby")
            assert retry["options"].get("expected_database_identity") == attempt["identity"]
            index += 1
            attempt = retry
        assert attempt["outcome"] == "success"
        successes += 1
        index += 1
    return successes


def _update_synthetic_quote(engine, price):
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            "UPDATE market_observations SET buy_price=? WHERE market_id=12 AND commodity='hintrare' AND is_latest=1",
            (price,),
        )
        assert cursor.rowcount == 1
        conn.execute("COMMIT")
    finally:
        conn.close()


def _await_orientation_committed(main, engine):
    assert pump_until(lambda: main.consulted._here_oriented)
    barrier = engine._writes.submit("synthetic orientation barrier", lambda conn: None)
    assert barrier.done.wait(10) and barrier.committed and barrier.error is None
    conn = db.connect_readonly(engine.settings.db_path)
    try:
        from emerit.storage import repo

        assert repo.get_meta(conn, "ui:here_oriented") == "1"
    finally:
        conn.close()


def test_real_nearby_search_retires_old_plan_and_adds_one_bounded_local_origin(running, monkeypatch):
    main, engine, _requests, releases = running
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _hint_only_origin(conn)
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=12")
        _mask_with_recent_captures(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()

    actual = engine.rare_circuit_plan
    reading_nearby, release = Event(), Event()
    releases.append(release)

    def observed(address, **kwargs):
        if kwargs.get("nearby") is not None:
            reading_nearby.set()
            assert release.wait(20), "synthetic rare reader barrier expired"
        return actual(address, **kwargs)

    calls = _record_attempts(engine, monkeypatch, observed)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(lambda: control._automatic_received and control._shown is not None)
    _await_orientation_committed(main, engine)
    old = deepcopy(control._shown.packet)
    assert [item["origin_market_id"] for item in old["plan"]["proposals"]] == [11]
    control.panel.fold.setChecked(True)
    QApplication.instance().processEvents()
    assert control.panel.buttons and any(button.isEnabled() for button in control.panel.buttons)

    search = main.rare_nearby_panel
    search.center.setText("Target")
    search.radius.setValue(100.0)
    assert _successful_attempts(calls) == 1 and all(item["options"].get("nearby") is None for item in calls)
    baseline = len(calls)
    search.start()
    try:
        assert pump_until(reading_nearby.is_set)
        assert search.result is not None and search.result.center_address == 1
        assert any(offer.market_id == 12 for offer in (*search.result.offers, *search.result.leads))
        assert control._shown.packet == old and not control._automatic_received
        assert all(not button.isEnabled() for button in control.panel.buttons)
        assert len(calls) == baseline + 1 and calls[-1]["options"].get("nearby") is not None
    finally:
        release.set()

    assert pump_until(
        lambda: (
            control._automatic_received
            and control._shown is not None
            and control._shown.packet["plan"].get("nearby_extension", {}).get("reason") == "added"
        )
    )
    result = control._shown.packet["plan"]
    assert result["proposals"][:-1] == old["plan"]["proposals"]
    assert result["proposals"][-1]["origin_market_id"] == 12
    assert result["nearby_extension"]["additional_simple_count"] == 1
    assert _successful_attempts(calls) == 2
    assert all(item["thread"] == "emerit-rare" for item in calls)
    completed = len(calls)
    for _ in range(10):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert len(calls) == completed


def test_real_nearby_addition_and_empty_return_preserve_open_reading_and_focus(running, monkeypatch):
    main, engine, _requests, releases = running
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _hint_only_origin(conn)
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=12")
        _mask_with_recent_captures(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()

    main.resize(944, 650)
    actual = engine.rare_circuit_plan
    reading_nearby, release = Event(), Event()
    releases.append(release)
    copies = []

    def observed(address, **kwargs):
        packet = actual(address, **kwargs)
        if kwargs.get("nearby") is not None and not reading_nearby.is_set():
            reading_nearby.set()
            assert release.wait(20), "synthetic received-plan barrier expired"
        return packet

    calls = _record_attempts(engine, monkeypatch, observed)
    monkeypatch.setattr(main, "_copy_name", copies.append)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(lambda: control._automatic_received and control._shown is not None)
    _await_orientation_committed(main, engine)
    panel = control.panel
    sheet = main.consulted
    assert not sheet.rare_tools_toggle.isChecked() and not panel.isVisible()
    sheet._guide_scroll.ensureWidgetVisible(sheet.rare_tools_toggle, 0, 8)
    QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
    QApplication.instance().processEvents()
    assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
    panel.fold.setChecked(True)
    assert pump_until(lambda: bool(panel.buttons) and panel.details_scroll.verticalScrollBar().maximum() > 40)
    bar = panel.details_scroll.verticalScrollBar()
    bar.setValue(35)
    panel.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.instance().processEvents()
    assert panel.buttons[0].hasFocus()
    old_scroll = bar.value()
    assert old_scroll > 0 and panel.fold.isChecked()
    old_identity = panel.proposals[panel._proposal_index].identity
    old_port = panel.proposals[panel._proposal_index].ports[0]
    old_token = control._activation

    search = main.rare_nearby_panel
    search.center.setText("Target")
    search.radius.setValue(100.0)
    search.start()
    try:
        assert pump_until(reading_nearby.is_set)
        assert not control._automatic_received
        assert all(not button.isEnabled() for button in panel.buttons)
        control.activate(old_token, old_identity, old_port, "copy")
        assert copies == []
    finally:
        release.set()
    assert pump_until(
        lambda: (
            control._automatic_received
            and control._shown is not None
            and control._shown.packet["plan"].get("nearby_extension", {}).get("reason") == "added"
        )
    )
    assert pump_until(lambda: panel.reading() == (True, old_scroll))
    assert panel.proposals[panel._proposal_index].identity == old_identity
    assert panel.details_scroll.hasFocus()
    control.activate(old_token, old_identity, old_port, "copy")
    assert copies == []

    extended_token = control._activation
    extended_identity = panel.proposals[panel._proposal_index].identity
    extended_port = panel.proposals[panel._proposal_index].ports[0]
    panel.details_scroll.setFocus(Qt.FocusReason.OtherFocusReason)
    QApplication.instance().processEvents()
    assert panel.details_scroll.hasFocus()
    extended_scroll = bar.value()
    assert _successful_attempts(calls) == 2
    completed = len(calls)
    search.radius.setValue(20.0)
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and not search.result.offers
            and not search.result.leads
            and (ref := main._nearby_reference("consulted", 1)) is not None
            and ref.hint is None
            and control._automatic_received
        )
    )
    assert pump_until(lambda: panel.reading() == (True, extended_scroll))
    assert panel.proposals[panel._proposal_index].identity == old_identity
    assert panel.details_scroll.hasFocus() and len(calls) == completed
    control.activate(extended_token, extended_identity, extended_port, "copy")
    assert copies == []


def test_date_only_quote_change_and_empty_result_update_one_real_plan(running, monkeypatch):
    main, engine, control, search, calls = _received_scene(running, monkeypatch)
    original = search.result
    reference = main._nearby_reference("consulted", 1)
    old_reading = control._shown
    attempts_before = len(calls)
    search._receive(
        "rare_nearby",
        (search._serial, (i18n.interface(), terms.current()), replace(original, searched_at="2026-09-14T22:01:00Z")),
    )
    QApplication.instance().processEvents()
    assert main._nearby_reference("consulted", 1) is reference
    assert control._shown is old_reading and _successful_attempts(calls) == 2
    assert len(calls) == attempts_before

    _update_synthetic_quote(engine, 123)
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and any(offer.market_id == 12 and offer.price == 123 for offer in search.result.offers)
            and control._automatic_received
            and control._shown is not None
            and any(
                item.get("origin_market_id") == 12 and item.get("ask") == 123
                for item in control._shown.packet["plan"]["proposals"]
            )
        )
    )
    assert _successful_attempts(calls) == 3 and main._nearby_reference("consulted", 1) is not reference
    attempts_before = len(calls)

    search.radius.setValue(20.0)
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and not search.result.offers
            and not search.result.leads
            and main._nearby_reference("consulted", 1) is not None
            and main._nearby_reference("consulted", 1).hint is None
            and main._nearby_reference("consulted", 1).content_key is None
            and control._automatic_received
        )
    )
    assert all(item.get("origin_market_id") != 12 for item in control._shown.packet["plan"]["proposals"])
    assert _successful_attempts(calls) == 3
    assert len(calls) == attempts_before


def test_incompatible_and_stale_aba_search_callbacks_cannot_replace_real_receipt(running, monkeypatch):
    main, engine, control, search, calls = _received_scene(running, monkeypatch)
    original = search.result
    reference = main._nearby_reference("consulted", 1)
    languages = i18n.interface(), terms.current()
    old_serial = search._serial
    attempts_before = len(calls)
    foreign = replace(original, database_identity=("foreign-synthetic-source", *original.database_identity[1:]))
    search._receive("rare_nearby", (old_serial, languages, foreign))
    assert main._nearby_reference("consulted", 1) is reference and _successful_attempts(calls) == 2
    assert len(calls) == attempts_before

    started, release = Event(), Event()
    running[3].append(release)
    actual = engine.search_rare_nearby

    def hold(*args, **kwargs):
        result = actual(*args, **kwargs)
        started.set()
        assert release.wait(20), "synthetic nearby reader barrier expired"
        return result

    monkeypatch.setattr(engine, "search_rare_nearby", hold)
    search.center.setText("Origin")
    search.center.setText("Target")
    search.start()
    try:
        assert pump_until(started.is_set)
        search._receive("rare_nearby", (old_serial, languages, original))
        assert search.result is None and main._nearby_reference("consulted", 1) is reference
        assert _successful_attempts(calls) == 2 and control._automatic_received
        assert len(calls) == attempts_before
    finally:
        release.set()
    assert pump_until(lambda: search.result is not None and not search._running)
    assert main._nearby_reference("consulted", 1) is reference and _successful_attempts(calls) == 2
    assert len(calls) == attempts_before


def test_changed_real_rarity_proof_is_reread_before_extending_plan(running, monkeypatch):
    main, engine, control, search, calls = _received_scene(running, monkeypatch)
    reference = main._nearby_reference("consulted", 1)
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        capture(conn, market=12, name="Nearby", commodity="hintrare", at="2026-09-14T19:00:00Z", ask=101)
        start = datetime(2026, 9, 14, 20, tzinfo=UTC)
        for index in range(257):
            capture(conn, market=11, name="Origin", at=(start + timedelta(seconds=index)).isoformat())
        conn.execute("COMMIT")
    finally:
        conn.close()
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and any(
                offer.market_id == 12
                and offer.rarity_at == "2026-09-14T19:00:00Z"
                and offer.price == 101
                and offer.quote_at == "2026-09-14T19:00:00Z"
                for offer in search.result.offers
            )
            and control._automatic_received
            and control._shown is not None
            and any(
                item.get("origin_market_id") == 12
                and item.get("rarity_at") == "2026-09-14T19:00:00Z"
                and item.get("ask") == 101
                for item in control._shown.packet["plan"]["proposals"]
            )
        )
    )
    assert main._nearby_reference("consulted", 1) is not reference and _successful_attempts(calls) == 3
    attempts_after = len(calls)
    for _ in range(20):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert len(calls) == attempts_after


def test_database_generation_changed_after_read_rechecks_without_external_sync(running, monkeypatch):
    main, engine, control, search, calls = _received_scene(running, monkeypatch)
    reading, release = Event(), Event()
    running[3].append(release)
    original = engine.rare_circuit_plan
    scheduling = []
    schedule = control._schedule_guard_recheck
    held_packets = []

    def observed_schedule(*args):
        scheduling.append(args)
        return schedule(*args)

    def hold_after_read(address, **kwargs):
        packet = original(address, **kwargs)
        if kwargs.get("nearby") is not None and not reading.is_set():
            held_packets.append(packet)
            reading.set()
            assert release.wait(20), "synthetic completed-packet barrier expired"
        return packet

    monkeypatch.setattr(control, "_schedule_guard_recheck", observed_schedule)
    monkeypatch.setattr(engine, "rare_circuit_plan", hold_after_read)
    _update_synthetic_quote(engine, 123)
    search.start()
    try:
        assert pump_until(reading.is_set)
        old_frame = control._capture
        assert control._pending == old_frame and not scheduling
        assert held_packets[0]["plan"]["nearby_extension"]["reason"] == "added"
        with engine._role_lock:
            engine._role_database_revision += 1
        assert engine.rare_circuit_context_stamp != old_frame[2]
        assert control._capture == control._pending == old_frame and not scheduling
    finally:
        release.set()
    assert pump_until(
        lambda: (
            bool(scheduling)
            and control._pending is None
            and control._automatic_received
            and control._capture is not None
            and control._capture[2] == engine.rare_circuit_context_stamp
        )
    )
    assert control._shown.packet is not held_packets[0]
    assert control._shown.packet["context_stamp"] == engine.rare_circuit_context_stamp
    assert main._nearby_reference("consulted", 1) is None
    for _ in range(20):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert len(scheduling) == 1 and _successful_attempts(calls) == 4
    assert control._pending is None and not control._guard_retry_timer.isActive()


def test_database_generation_changes_inside_nearby_getter_rechecks_once(running, monkeypatch):
    main, engine, control, search, calls = _received_scene(running, monkeypatch)
    reading, release = Event(), Event()
    running[3].append(release)
    original_read = engine.rare_circuit_plan
    original_lookup = main._nearby_reference
    original_schedule = control._schedule_guard_recheck
    armed, changed, schedules, packets = [], [], [], []

    def hold_after_read(address, **kwargs):
        packet = original_read(address, **kwargs)
        if kwargs.get("nearby") is not None and not reading.is_set():
            packets.append(packet)
            reading.set()
            assert release.wait(20), "synthetic completed-packet barrier expired"
        return packet

    def change_during_lookup(owner, address):
        if armed and not changed:
            with engine._role_lock:
                engine._role_database_revision += 1
            changed.append(True)
        return original_lookup(owner, address)

    def observe_schedule(*args):
        schedules.append(args)
        return original_schedule(*args)

    monkeypatch.setattr(engine, "rare_circuit_plan", hold_after_read)
    monkeypatch.setattr(main, "_nearby_reference", change_during_lookup)
    monkeypatch.setattr(control, "_schedule_guard_recheck", observe_schedule)
    _update_synthetic_quote(engine, 123)
    search.start()
    try:
        assert pump_until(reading.is_set)
        old_frame = control._capture
        assert control._pending == old_frame and not changed and not schedules
        assert packets[0]["plan"]["nearby_extension"]["reason"] == "added"
        armed.append(True)
    finally:
        release.set()
    assert pump_until(
        lambda: (
            changed == [True]
            and bool(schedules)
            and control._pending is None
            and control._automatic_received
            and control._capture is not None
            and control._capture[2] == engine.rare_circuit_context_stamp
        )
    )
    assert control._shown.packet["context_stamp"] == engine.rare_circuit_context_stamp
    assert control._shown.packet["context_stamp"] != packets[0]["context_stamp"]
    assert original_lookup("consulted", 1) is None
    for _ in range(20):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert len(schedules) == 1 and _successful_attempts(calls) == 4
    assert control._pending is None and not control._guard_retry_timer.isActive()


def test_new_real_nearby_receipt_does_not_replace_historical_draft(running, monkeypatch):
    main, engine, control, search, calls = _received_scene(running, monkeypatch)
    control.prepare_history(_seed())
    assert pump_until(lambda: control._history_shown is not None and control._history_pending is None)
    history = control._history_shown
    history_packet = deepcopy(history.packet)
    before = _successful_attempts(calls)
    attempts_before = len(calls)
    _update_synthetic_quote(engine, 123)
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and any(offer.market_id == 12 and offer.price == 123 for offer in search.result.offers)
            and control._deferred_nearby_center == 1
        )
    )
    assert control._history_shown is history and history.packet == history_packet
    assert control.panel._history_mode and _successful_attempts(calls) == before
    assert len(calls) == attempts_before
    outcomes, admissions = [], []
    plan = engine.rare_circuit_plan
    render = control._render

    def observe_plan(address, **kwargs):
        try:
            packet = plan(address, **kwargs)
        except RareReadVersionChanged as exc:
            outcomes.append(("version_changed", address, kwargs, exc.database_identity))
            raise
        except Exception as exc:
            outcomes.append(("unexpected_error", address, kwargs, exc))
            raise
        outcomes.append(("success", address, kwargs, packet))
        return packet

    def observe_render(packet, *, activation, state):
        if state == "received":
            admissions.append(packet)
        return render(packet, activation=activation, state=state)

    monkeypatch.setattr(engine, "rare_circuit_plan", observe_plan)
    monkeypatch.setattr(control, "_render", observe_render)
    control.discard_history(control._history_revision)
    assert pump_until(
        lambda: (
            control._automatic_received
            and control._shown is not None
            and any(
                item.get("origin_market_id") == 12 and item.get("ask") == 123
                for item in control._shown.packet["plan"]["proposals"]
            )
        )
    )
    for _ in range(20):
        QApplication.instance().processEvents()
        QTest.qWait(5)
    assert control._history_seed is None
    assert len(admissions) == 1 and admissions[0] is control._shown.packet
    assert [item[0] for item in outcomes] in (["success"], ["version_changed", "success"])
    assert _successful_attempts(calls) == before + 1
    assert outcomes[-1][1] == 1
    current_reference = main._nearby_reference("consulted", 1)
    assert current_reference is not None and outcomes[-1][2].get("nearby") is current_reference
    assert control._shown.packet["context_stamp"] == engine.rare_circuit_context_stamp
    if len(outcomes) == 2:
        refused, accepted = outcomes
        assert refused[1] == accepted[1]
        assert refused[2]["context_stamp"] == accepted[2]["context_stamp"]
        assert refused[2]["nearby"] is accepted[2]["nearby"]
        assert accepted[2]["expected_database_identity"] == refused[3]
    assert control._pending is None and not control._guard_retry_timer.isActive()
