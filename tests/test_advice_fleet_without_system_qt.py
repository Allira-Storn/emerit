# SPDX-License-Identifier: GPL-3.0-or-later
"""A private native fleet receipt does not require any system address or valid role."""

from emerit.storage import db, repo
from tests.test_advice_fleet_native_qt import _application, _close
from tests.test_fleet import add, base
from tests.test_ship_roles_engine import owner as owner


def test_todo_without_system_or_readable_role_still_receives_the_native_combat_fleet(owner, monkeypatch):
    from emerit.app import qt

    engine, settings, _requests = owner
    connection = db.connect(settings.db_path)
    try:
        rows = add(connection, base())
        connection.execute("BEGIN IMMEDIATE")
        repo.set_meta(connection, "ui:ship_roles", '{"version":999}')
        connection.execute("COMMIT")
    finally:
        connection.close()
    engine.live.feed_rows(rows)
    engine._on_fleet_committed(rows)
    engine._job_role_context()
    engine.select_rare_plan_source("role")
    monkeypatch.setattr(
        engine,
        "rare_circuit_plan",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("No system permits a rare market worker")),
    )
    app = _application(monkeypatch)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        main.here.show_facet("todo")
        assert main.here._fleet_received is None
        share_before = main.here.here_share.isEnabled()
        main.show()
        app.processEvents()
        assert main.here._physical_target() == (None, None)
        assert main.here.guide_address is None
        assert main.here._fleet_received == engine.advice_fleet_context_stamp
        assert main.here.fleet_selector._snapshot["selected"]["capacity"] == 72
        assert any(key is not None for key in main.here.fleet_selector._keys)
        assert main.here.fleet_selector.combo.isEnabled()
        assert main.here.here_share.isEnabled() == share_before
    finally:
        _close(main, app)
