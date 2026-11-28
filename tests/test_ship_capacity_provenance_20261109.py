# SPDX-License-Identifier: GPL-3.0-or-later
"""An automatic preview must not masquerade as the previous manual draft."""

import json

import pytest

from emerit import fleet, ship_role_reader, ship_roles
from emerit.app import engine as engine_module
from emerit.app import present
from emerit.app.engine import AppEngine
from emerit.app.ship_roles_qt import VehicleChoice, _Field, _MethodsField, _VehicleField
from emerit.storage import db, repo
from tests.test_fleet import NOW as FLEET_NOW
from tests.test_fleet import add, base
from tests.test_fleet_mining_options import fitted
from tests.test_ship_role_candidates import site
from tests.test_ship_roles_profile_qt import NOW
from tests.test_ship_roles_profile_qt import main_owner as main_owner
from tests.test_ship_roles_profile_qt import native as native


@pytest.mark.parametrize("draft", ["1254", "0", "not a number"])
@pytest.mark.parametrize("auto", [None, 64])
def test_switching_origin_projects_the_effective_value_and_keeps_manual_draft(native, draft, auto):
    _app, owned = native
    field = _Field("capacity")
    owned.append(field)
    field.mode.setCurrentIndex(field.mode.findData("user"))
    field.edit.setText(draft)
    field._automatic = ship_roles.EvidenceValue(auto, "observed" if auto is not None else "unknown")
    field.mode.setCurrentIndex(field.mode.findData("automatic"))
    assert not field.edit.isEnabled() and field.edit.isHidden()
    assert field.effective() == auto and field.value() is None
    assert ("inconnu" if auto is None else "64") in field.source.text()
    field.mode.setCurrentIndex(field.mode.findData("user"))
    assert field.edit.isEnabled() and not field.edit.isHidden() and field.edit.text() == draft
    field.mode.setCurrentIndex(field.mode.findData("unknown"))
    assert field.effective() is None and field.edit.isHidden()
    field.mode.setCurrentIndex(field.mode.findData("user"))
    assert field.edit.text() == draft


def test_non_numeric_sources_hide_unapplied_controls_but_keep_the_draft(native):
    _app, owned = native
    pad = _Field("pad")
    methods = _MethodsField()
    vehicle = _VehicleField()
    owned.extend((pad, methods, vehicle))
    vehicle.receive_choices((VehicleChoice("a", "A"), VehicleChoice("b", "B")))
    pad.load(ship_roles.EvidenceValue("L", "user"), ship_roles.EvidenceValue("M", "observed"))
    methods.load(ship_roles.EvidenceValue(("laser",), "user"), ship_roles.EvidenceValue(("core",), "observed"))
    vehicle.load(ship_roles.EvidenceValue("a", "user"), ship_roles.EvidenceValue("b", "observed"))
    for field, controls in ((pad, (pad.pad,)), (methods, tuple(methods.boxes.values())), (vehicle, (vehicle.combo,))):
        field.mode.setCurrentIndex(field.mode.findData("automatic"))
        assert all(control.isHidden() for control in controls)
        assert field.value() is None
        field.mode.setCurrentIndex(field.mode.findData("unknown"))
        assert field.source.text() == "inconnu" and all(control.isHidden() for control in controls)
        field.mode.setCurrentIndex(field.mode.findData("user"))
        assert all(not control.isHidden() for control in controls)
    assert pad.pad.currentData() == "L"
    assert methods.boxes["laser"].isChecked() and not methods.boxes["core"].isChecked()
    assert vehicle.combo.currentData() == "a"


def test_automatic_source_changes_without_showing_the_previous_manual_value(native):
    _app, owned = native
    field = _Field("capacity")
    owned.append(field)
    field.load(ship_roles.EvidenceValue(1254, "user"), ship_roles.EvidenceValue(64, "observed"))
    field.mode.setCurrentIndex(field.mode.findData("automatic"))
    assert "64" in field.source.text() and field.edit.isHidden()
    field._automatic = ship_roles.EvidenceValue()
    field._sync()
    assert "inconnu" in field.source.text() and "64" not in field.source.text()
    assert field.edit.isHidden() and field.effective() is None
    field.mode.setCurrentIndex(field.mode.findData("user"))
    assert field.edit.text() == "1254"


def test_pinned_mining_ship_is_used_after_real_profile_save(main_owner, monkeypatch):
    app, engine, main, settings = main_owner
    engine.set_profile(capacity=1254)["handle"].result(5)
    conn = db.connect(settings.db_path)
    try:
        events = base()[:2] + [
            fitted(1, "anaconda", 64, "hpt_mininglaser_fixed_medium"),
            fitted(2, "anaconda", 144, "hpt_mininglaser_fixed_medium"),
        ]
        add(conn, events, start=int((engine.clock() - FLEET_NOW).total_seconds()) - 30)
        site(conn, pad="L")
        observed = fleet.load(conn, engine.rules, engine.clock())
        selected_key = next(item["key"] for item in observed["ships"] if item["ship_id"] == 1)
        selected = fleet.load(conn, engine.rules, engine.clock(), selected_key)["selected"]
    finally:
        conn.close()
    assert selected["status"] == "received" and selected["capacity"] == 64
    engine._role_inputs_changed("synthetic fleet")
    engine._job_role_context()
    host = main.profile_editor
    host.load(main._profile_state())
    host.open_below(main.profile_button, roles=True)
    assert host.load_roles(engine.role_editor_context())
    role = host.roles_form.roles["laser_mining"]
    role.mode.setCurrentIndex(role.mode.findData("pinned"))
    index_a = next(index for index, choice in enumerate(role._choices) if choice.ship_key == selected_key)
    role.choice.setCurrentIndex(index_a + 1)
    capacity = role.fields["capacity"]
    capacity.mode.setCurrentIndex(capacity.mode.findData("automatic"))
    reserves = role.fields["reserves"]
    reserves.mode.setCurrentIndex(reserves.mode.findData("user"))
    reserves.edit.setText("0")
    assert capacity.effective() == 64 and capacity.value() is None
    host.apply()
    handle = host._pending_handle
    if handle is not None:
        handle.result(5)
        host._poll_receipt()
    assert not host.isVisible(), host.message.text()
    app.processEvents()
    engine._job_role_context()
    snapshot = engine.role_snapshot()
    context = snapshot.context("ring_mining")
    assert context.role.field("capacity").value == 64
    assert context.role.field("useful_capacity").value == 64
    assert context.role.field("capacity").reference == ship_roles.LoadoutReference(**selected["loadout_ref"])
    main._show_profile()
    profile = present.role_profile(snapshot)
    laser = dict(profile.by_assignment)["ring_mining"]
    assert "64 t" in laser and "1254 t" not in laser
    assert laser in main.profile_summary.text()
    captured = []
    original = engine_module.candidate_engine.generate_messages

    def capture(*args, **kwargs):
        captured.append(kwargs["role_snapshot"])
        return original(*args, **kwargs)

    monkeypatch.setattr(engine_module.candidate_engine, "generate_messages", capture)
    engine._job_candidates()
    assert captured and captured[-1].context("ring_mining").role.field("useful_capacity").value == 64
    conn = db.connect(settings.db_path)
    try:
        params = json.loads(repo.latest_candidate_run(conn)["parameters"])
        assert params["ship_role_fingerprint"] == engine_module.candidate_engine.ranking_role_fingerprint(captured[-1])
        assert repo.get_meta(conn, repo.MINING_CAPACITY_META_KEY) == "1254"
        row = conn.execute("SELECT evidence FROM candidates WHERE system_address = 100").fetchone()
        assert row is not None
        evidence = json.loads(row[0])
        assert evidence["mining_capacity"] == 64 and evidence["capacity_source"] == "role"
    finally:
        conn.close()
    restarted = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        restarted._job_role_context()
        after_restart = restarted.role_snapshot().context("ring_mining").role
        assert after_restart.field("capacity").value == 64
        assert after_restart.field("useful_capacity").value == 64
    finally:
        restarted.stop()
    assert host.load(main._profile_state())
    host.open_below(main.profile_button, roles=True)
    old_context = engine.role_editor_context()
    assert host.load_roles(old_context)
    role = host.roles_form.roles["laser_mining"]
    assert role.fields["capacity"].effective() == 64
    index_b = next(index for index, choice in enumerate(role._choices) if choice.ship_key != selected_key)
    role.choice.setCurrentIndex(index_b + 1)
    assert role.fields["capacity"].effective() == 144 and role.fields["capacity"].value() is None
    assert not host.load_roles(old_context)  # A late old receipt cannot replace the B draft.
    assert role._chosen().ship_key != selected_key and role.fields["capacity"].effective() == 144
    conn = db.connect(settings.db_path)
    try:
        old_raw = repo.get_meta(conn, ship_role_reader.META_KEY)
        concurrent_raw = old_raw + " "  # Same data, different durable CAS generation.
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, ship_role_reader.META_KEY, concurrent_raw)
        conn.execute("COMMIT")
    finally:
        conn.close()
    host.apply()
    handle = host._pending_handle
    if handle is not None:
        assert handle.done.wait(5)
        host._poll_receipt()
    assert host.isVisible() and ("impossible" in host.message.text() or "non appliqué" in host.message.text())
    assert role._chosen().ship_key != selected_key and role.fields["capacity"].effective() == 144
    conn = db.connect(settings.db_path)
    try:
        assert repo.get_meta(conn, ship_role_reader.META_KEY) == concurrent_raw
    finally:
        conn.close()
