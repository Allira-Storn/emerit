# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepared synthetic real-Engine witnesses for the two-level role chooser.

This file is preparation only.  It must be admitted into a new source copy's
tests directory and independently reviewed before pytest collection or execution.
"""

from __future__ import annotations

import json

import pytest

from emerit import fleet, ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.app.engine import AppEngine
from emerit.storage import db, repo
from tests.test_fleet import NOW as FLEET_NOW
from tests.test_fleet import add, base, outfit
from tests.test_fleet_mining_options import fitted
from tests.test_ship_role_candidates import site
from tests.test_ship_roles_profile_qt import NOW
from tests.test_ship_roles_profile_qt import main_owner as main_owner
from tests.test_ship_roles_profile_qt import native as native


def _seed(engine, settings):
    engine.set_profile(capacity=1254)["handle"].result(5)
    conn = db.connect(settings.db_path)
    try:
        events = base()[:2] + [
            fitted(1, "anaconda", 64, "hpt_mininglaser_fixed_medium"),
            fitted(2, "anaconda", 144, "hpt_mininglaser_fixed_medium"),
        ]
        add(conn, events, start=int((engine.clock() - FLEET_NOW).total_seconds()) - 30)
        site(conn, pad="L")
        data = fleet.load(conn, engine.rules, engine.clock())
        key = next(item["key"] for item in data["ships"] if item["ship_id"] == 1)
        other_key = next(item["key"] for item in data["ships"] if item["ship_id"] == 2)
        selected = fleet.load(conn, engine.rules, engine.clock(), key)["selected"]
        other_selected = fleet.load(conn, engine.rules, engine.clock(), other_key)["selected"]
    finally:
        conn.close()
    assert selected["status"] == "received" and selected["capacity"] == 64
    assert other_selected["status"] == "received" and other_selected["capacity"] == 144
    engine._role_inputs_changed("synthetic fleet")
    engine._job_role_context()
    return key, selected, other_key, other_selected


def _open(main, engine):
    host = main.profile_editor
    assert host.load(main._profile_state())
    host.open_below(main.profile_button, roles=True)
    assert host.load_roles(engine.role_editor_context())
    host.roles_form.open_role("laser_mining")
    return host, host.roles_form.roles["laser_mining"]


def _apply(host):
    host.apply()
    handle = host._pending_handle
    if handle is not None:
        assert handle.done.wait(5)
        host._poll_receipt()
    assert not host.isVisible(), host.message.text()


def _set_capacity_and_reserves(role, mode):
    capacity, reserves = role.fields["capacity"], role.fields["reserves"]
    capacity.mode.setCurrentIndex(capacity.mode.findData("user" if mode == "custom" else "automatic"))
    if mode == "custom":
        capacity.edit.setText("64")
    else:
        assert capacity.effective() == role._chosen().capacity == 64
        assert capacity.value() is None  # The dated hold is a preview, not a declared override.
    reserves.mode.setCurrentIndex(reserves.mode.findData("user"))
    reserves.edit.setText("0")


@pytest.mark.parametrize("mode", ["follow_latest", "pinned", "custom"])
def test_selected_mode_is_committed_and_used_after_engine_restart(main_owner, mode):
    app, engine, main, settings = main_owner
    key, selected, other_key, other_selected = _seed(engine, settings)
    host, role = _open(main, engine)
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    assert role.mode.currentData() is None
    role.mode.setCurrentIndex(role.mode.findData(mode))
    if mode != "custom":
        index = next(index for index, choice in enumerate(role._choices) if choice.ship_key == key)
        role.choice.setCurrentIndex(index + 1)
    _set_capacity_and_reserves(role, mode)
    _apply(host)
    app.processEvents()
    engine._job_role_context()
    context = engine.role_snapshot().context("ring_mining")
    assert context.role.mode == mode and context.role.field("capacity").value == 64
    assert context.role.field("useful_capacity").value == 64
    if mode == "custom":
        assert context.role.ship_key is None and context.role.reference is None
    else:
        assert context.role.ship_key == key
        assert context.role.reference.source_key == ship_roles.LoadoutReference(**selected["loadout_ref"]).source_key
    engine._job_candidates()
    conn = db.connect(settings.db_path)
    try:
        document = ship_roles.parse_roles(repo.get_meta(conn, ship_role_reader.META_KEY))
        committed = next(item for item in document.roles if item.role == "laser_mining")
        assert committed.mode == mode
        assert repo.get_meta(conn, repo.MINING_CAPACITY_META_KEY) == "1254"
        parameters = json.loads(repo.latest_candidate_run(conn)["parameters"])
        assert parameters["ship_role_fingerprint"] == engine_module.candidate_engine.ranking_role_fingerprint(
            engine.role_snapshot()
        )
        evidence = conn.execute("SELECT evidence FROM candidates WHERE system_address=100").fetchone()
        assert evidence is not None
        result = json.loads(evidence[0])
        assert result["mining_capacity"] == 64 and result["capacity_source"] == "role"
    finally:
        conn.close()
    conn = db.connect(settings.db_path)
    try:
        add(
            conn,
            [("Loadout", outfit(2, capacity=160))],
            file="Journal.synthetic.02.log",
            start=int((engine.clock() - FLEET_NOW).total_seconds()) - 20,
        )
        other_new = fleet.load(conn, engine.rules, engine.clock(), other_key)["selected"]
        assert other_new["status"] == "received" and other_new["capacity"] == 160
        assert (
            ship_roles.LoadoutReference(**other_new["loadout_ref"]).source_key
            != ship_roles.LoadoutReference(**other_selected["loadout_ref"]).source_key
        )
    finally:
        conn.close()
    engine._role_inputs_changed("synthetic unrelated loadout")
    engine._job_role_context()
    only_other_ship = engine.role_snapshot().context("ring_mining").role
    assert only_other_ship.field("capacity").value == 64
    assert only_other_ship.fingerprint == context.role.fingerprint
    conn = db.connect(settings.db_path)
    try:
        events = [("Loadout", outfit(1, capacity=96)), ("Loadout", outfit(2, capacity=192))]
        add(conn, events, file="Journal.synthetic.03.log", start=int((engine.clock() - FLEET_NOW).total_seconds()) - 10)
        latest = fleet.load(conn, engine.rules, engine.clock(), key)["selected"]
        assert latest["status"] == "received" and latest["capacity"] == 96
    finally:
        conn.close()
    engine._role_inputs_changed("synthetic new loadouts")
    engine._job_role_context()
    refreshed = engine.role_snapshot().context("ring_mining").role
    expected_capacity = 96 if mode == "follow_latest" else 64
    assert refreshed.field("capacity").value == expected_capacity
    if mode == "pinned":
        assert refreshed.reference.source_key == ship_roles.LoadoutReference(**selected["loadout_ref"]).source_key
    elif mode == "follow_latest":
        assert refreshed.reference.source_key == ship_roles.LoadoutReference(**latest["loadout_ref"]).source_key
    restarted = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        restarted._job_role_context()
        role_after_restart = restarted.role_snapshot().context("ring_mining").role
        assert role_after_restart.mode == mode and role_after_restart.field("capacity").value == expected_capacity
        assert role_after_restart.field("useful_capacity").value == expected_capacity
        assert role_after_restart.ship_key == (None if mode == "custom" else key)
        if mode == "pinned":
            assert (
                role_after_restart.reference.source_key
                == ship_roles.LoadoutReference(**selected["loadout_ref"]).source_key
            )
        elif mode == "follow_latest":
            assert (
                role_after_restart.reference.source_key
                == ship_roles.LoadoutReference(**latest["loadout_ref"]).source_key
            )
    finally:
        restarted.stop()


def test_auto_base_does_not_borrow_pinned_value_and_is_durable(main_owner):
    app, engine, main, settings = main_owner
    key, selected, _other_key, _other_selected = _seed(engine, settings)
    host, role = _open(main, engine)
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    role.mode.setCurrentIndex(role.mode.findData("pinned"))
    index = next(index for index, choice in enumerate(role._choices) if choice.ship_key == key)
    role.choice.setCurrentIndex(index + 1)
    _set_capacity_and_reserves(role, "pinned")
    _apply(host)
    app.processEvents()
    engine._job_role_context()
    assert engine.role_snapshot().context("ring_mining").role.field("capacity").value == 64
    host, role = _open(main, engine)
    assert role.mode.currentData() == "pinned"
    assert role._chosen().reference.source_key == ship_roles.LoadoutReference(**selected["loadout_ref"]).source_key
    role.source_mode.setCurrentIndex(role.source_mode.findData("automatic"))
    assert role.fields["capacity"].effective() is None
    assert "flotte" in role.reference.text().lower() and "application" in role.reference.text().lower()
    _apply(host)
    engine._job_role_context()
    committed = engine.role_snapshot().context("ring_mining").role
    assert committed.mode == "automatic" and committed.ship_key is None and committed.reference is None
    assert committed.field("capacity").value == 1254
    restarted = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        restarted._job_role_context()
        after_restart = restarted.role_snapshot().context("ring_mining").role
        assert after_restart.mode == "automatic" and after_restart.field("capacity").value == 1254
    finally:
        restarted.stop()


def test_source_mode_cas_conflict_preserves_manual_draft_and_database(main_owner, monkeypatch):
    _app, engine, main, settings = main_owner
    initial = ship_roles.convert_legacy()
    engine.set_profile(ship_roles_document=initial, ship_roles_expected=None)["handle"].result(5)
    engine._job_role_context()
    host, role = _open(main, engine)
    role.source_mode.setCurrentIndex(role.source_mode.findData("choose"))
    role.mode.setCurrentIndex(role.mode.findData("custom"))
    _set_capacity_and_reserves(role, "custom")
    conn = db.connect(settings.db_path)
    try:
        old_raw = repo.get_meta(conn, ship_role_reader.META_KEY)
        assert isinstance(old_raw, str)
        concurrent_raw = old_raw + " "
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, ship_role_reader.META_KEY, concurrent_raw)
        conn.execute("COMMIT")
    finally:
        conn.close()
    errors = []
    original_on_error = engine._writes.on_error

    def observe_error(label, error):
        errors.append((label, error))
        original_on_error(label, error)

    monkeypatch.setattr(engine._writes, "on_error", observe_error)
    host.apply()
    handle = host._pending_handle
    if handle is not None:
        assert handle.done.wait(5)
        host._poll_receipt()
    assert host.isVisible() and ("impossible" in host.message.text() or "non appliqué" in host.message.text())
    assert len(errors) == 1 and errors[0][0] == "profil"
    assert isinstance(errors[0][1], engine_module.Refusal) and "ont changé ailleurs" in str(errors[0][1])
    assert role.source_mode.currentData() == "choose" and role.mode.currentData() == "custom"
    assert role.fields["capacity"].edit.text() == "64" and role.fields["reserves"].edit.text() == "0"
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) == concurrent_raw
    finally:
        conn.close()
