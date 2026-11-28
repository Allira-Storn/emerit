# SPDX-License-Identifier: GPL-3.0-or-later
"""A cold source switch must not strand combat behind an unreadable role book."""

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import qt
from emerit.storage import db, repo
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import Frozen, _store
from tests.test_ship_roles_engine import owner as owner

_APP = None


def test_cold_refused_p1_source_switch_keeps_the_combat_fleet_available(owner, monkeypatch):
    global _APP
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    connection = db.connect(settings.db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        repo.set_meta(connection, "ui:ship_roles", '{"version":999,"roles":[]}')
        connection.execute("COMMIT")
    finally:
        connection.close()
    engine._job_role_context()
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")

    class DelayedRareMain(qt.MainWindow):
        def _request_view(self, name, compute, apply):
            if name.endswith(":rare_circuit"):
                self.rare_requests.append((compute, apply))
            else:
                super()._request_view(name, compute, apply)

    # The override can be called by construction, so the queue exists first.
    DelayedRareMain.rare_requests = []
    main = DelayedRareMain(engine, settings)
    main.timer.stop()
    try:
        main.resize(944, 900)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        _APP.processEvents()
        panel = main.consulted
        assert panel.guide_address is None and not panel._cache_commands_current
        assert len(main.rare_requests) == 1
        session_compute, session_receive = main.rare_requests.pop()
        session_packet = session_compute()
        assert session_packet["fleet"]["ships"]
        panel.rare_circuit.panel.source_box.setCurrentIndex(1)
        _APP.processEvents()
        assert engine.rare_plan_source == "role" and main.rare_requests
        role_compute, role_receive = main.rare_requests.pop()
        role_receive(role_compute())
        session_receive(session_packet)
        assert engine.rare_plan_source == "role"
        assert panel.guide_address is None and not panel.here_share.isEnabled()
        assert any(key is not None for key in panel.fleet_selector._keys)
        assert panel.fleet_selector.combo.isEnabled()
        assert "combat" in panel.fleet_selector.scope.text().casefold()
        native_index = next(i for i, key in enumerate(panel.fleet_selector._keys) if key is not None)
        panel.fleet_selector.combo.setCurrentIndex(native_index)
        _APP.processEvents()
        assert engine.estimate_ship_stamp[0] == panel.fleet_selector._keys[native_index]
    finally:
        main.quitting = True
        main.stop_views()
        main.timer.stop()
        main.coalesce.stop()
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()
        assert not shiboken6.isValid(main)


def test_received_future_configuration_keeps_five_groups_at_narrow_large_text(owner, monkeypatch):
    global _APP
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    _store(engine, document())
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        main.resize(944, 800)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        _APP.processEvents()
        panel = main.consulted
        panel.rare_tools_toggle.click()
        _APP.processEvents()
        panel.rare_circuit.panel.source_box.setCurrentIndex(1)
        _APP.processEvents()
        main.setFont(QFont("Segoe UI", 12))
        _APP.processEvents()
        assert len(panel.rare_circuit.panel.proposals) == 1
        groups = panel.rare_circuit.panel.groups
        assert len([label for label in groups if label.isVisible()]) == 5
        assert "au plus 20 t" in groups[0].text() and "scénario futur" in groups[4].text()
        panel._guide_scroll.ensureWidgetVisible(groups[4], 0, 12)
        _APP.processEvents()
        dimensions = {
            "main": (main.width(), main.height()),
            "main_minimum": (main.minimumSizeHint().width(), main.minimumSizeHint().height()),
            "sheet_minimum": (panel.minimumSizeHint().width(), panel.minimumSizeHint().height()),
            "group5_bottom": groups[4].mapTo(main, groups[4].rect().bottomLeft()).y(),
        }
        assert dimensions["main"] == (944, 800), dimensions
        assert dimensions["group5_bottom"] < 800, dimensions
        assert panel.fleet_selector.combo.isEnabled()
    finally:
        main.quitting = True
        main.stop_views()
        main.timer.stop()
        main.coalesce.stop()
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()
        assert not shiboken6.isValid(main)
