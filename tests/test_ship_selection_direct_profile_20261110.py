# SPDX-License-Identifier: GPL-3.0-or-later
"""The direct choice crosses the shared editor and a real synthetic writer."""

from emerit import ship_role_reader
from emerit.storage import db
from tests.test_fleet import add, base, outfit
from tests.test_ship_roles_profile_qt import main_owner as main_owner
from tests.test_ship_roles_profile_qt import native as native


def test_direct_selection_is_received_from_fleet_and_durably_applied(main_owner, monkeypatch):
    app, engine, main, settings = main_owner
    conn = db.connect(settings.db_path)
    try:
        rows = add(conn, base(1) + [("Loadout", outfit(2, capacity=240, name="Synthetic second"))])
    finally:
        conn.close()
    engine._on_fleet_committed(rows)
    engine._job_role_context()
    monkeypatch.setattr(main, "_request_view", lambda _name, compute, receive: receive(compute()))
    main.open_profile_editor(roles=True)
    app.processEvents()
    editor = main.profile_editor
    context = editor._roles_context
    assert context is not None and len(context["choices"]) >= 2
    index = next(i for i, value in enumerate(context["choices"]) if "Synthetic second" in value["label"])
    key = context["choices"][index]["key"]
    editor.roles_form.open_role("laser_mining")
    role = editor.roles_form.roles["laser_mining"]
    role.choose_ship_button.click()
    assert role.choice.currentData() is None
    role.choice.setCurrentIndex(role.choice.findData(index))
    role.fields["capacity"].mode.setCurrentIndex(role.fields["capacity"].mode.findData("automatic"))
    editor.apply()
    handle = editor._pending_handle
    if handle is not None:
        handle.result(5)
        editor._poll_receipt()
    app.processEvents()
    conn = db.connect(settings.db_path)
    try:
        saved = ship_role_reader.read_document(conn)
    finally:
        conn.close()
    laser = next(item for item in saved.roles if item.role == "laser_mining")
    assert laser.mode == "follow_latest" and laser.ship_key == key
    engine._job_role_context()
    received = next(item for item in engine.role_snapshot().roles if item.role == "laser_mining")
    assert received.ship_key == key and received.field("capacity").value == 240
