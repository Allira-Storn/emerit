# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Actual Engine/Main integration remains independent of a refused P1 guide."""

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n
from emerit.app import qt
from emerit.storage import db, repo
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner

_APP = None


@pytest.mark.parametrize("roles", [None, '{"version":999,"roles":[]}'])
def test_real_main_rare_worker_only_runs_when_visible_and_survives_refused_p1(owner, monkeypatch, roles):
    global _APP
    engine, settings, _requests = _prepare(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    if roles is not None:
        connection = db.connect(settings.db_path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            repo.set_meta(connection, "ui:ship_roles", roles)
            connection.execute("COMMIT")
        finally:
            connection.close()
    engine._job_role_context()
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    i18n.install("fr")
    calls = []
    original = engine.rare_circuit_plan

    def observed(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(engine, "rare_circuit_plan", observed)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        main.resize(944, 900)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        assert calls == [], "A hidden Main must not run the rare loop worker"
        main.show()
        _APP.processEvents()
        panel = main.consulted
        controller = panel.rare_circuit
        assert calls and controller._shown is not None
        assert controller._shown.packet["plan"]["proposals"][0]["circuit"]["quantity"] == 3
        assert len(controller.panel.proposals) == 1
        assert panel.fleet_selector.isVisible() and panel.rare_tools_toggle.isVisible()
        assert not panel.rare_tools_toggle.isChecked() and not controller.panel.isVisible()
        assert panel.fleet_selector._snapshot["selected"]["capacity"] == 20
        assert controller.panel.parentWidget() is panel.rare_tools_body
        column = panel.here_docs_holder.layout()
        assert (
            column.indexOf(panel.fleet_selector)
            < column.indexOf(panel.scenario_bar)
            < column.indexOf(panel.facet_stack)
        )
        assert (
            panel._todo_column.indexOf(panel.facet_texts["todo"])
            < panel._todo_column.indexOf(panel.rare_tools_toggle)
            < panel._todo_column.indexOf(panel.rare_tools_body)
        )
        assert panel.rare_tools_body.layout().indexOf(controller.panel) == 0
        assert panel.rare_tools_body.layout().indexOf(panel.rare_sellers) == 1
        panel._guide_scroll.ensureWidgetVisible(panel.rare_tools_toggle, 0, 8)
        _APP.processEvents()
        QTest.mouseClick(panel.rare_tools_toggle, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        assert panel.rare_tools_toggle.isChecked() and controller.panel.isVisible()
        if roles is not None:
            assert panel.guide_address is None and not panel._cache_commands_current
            assert not panel.here_share.isEnabled() and not panel.acquisition_advice_copy.isEnabled()
        selected_packet = controller._shown.packet
        panel._sync_scenario_bar()
        assert controller._shown.packet is selected_packet
        assert panel.fleet_selector.combo.isEnabled()
        assert panel.fleet_selector._snapshot["selected"]["capacity"] == 20
        native_index = next(index for index, key in enumerate(panel.fleet_selector._keys) if key is not None)
        panel.fleet_selector.combo.setCurrentIndex(native_index)
        _APP.processEvents()
        assert engine.estimate_ship_stamp[0] == panel.fleet_selector._keys[native_index]
        assert panel.fleet_selector.combo.isEnabled()
        assert controller._shown.packet["fleet"]["selected"]["capacity"] == 20
        if roles is not None:
            assert panel.guide_address is None and not panel._cache_commands_current
        controller.panel.fold.setChecked(True)
        _APP.processEvents()
        before = tuple(calls)
        with monkeypatch.context() as guarded:
            guarded.setattr(engine, "_read", lambda: pytest.fail("Warm return read SQLite"))
            guarded.setattr(panel, "refresh_guide", lambda: pytest.fail("Rare panel refreshed guide"))
            guarded.setattr(panel, "_render_scenarios", lambda **_k: pytest.fail("Rare panel rebuilt scenarios"))
            guarded.setattr(panel, "_show_facet", lambda *_a, **_k: pytest.fail("Rare panel rebuilt document"))
            controller.sync()
            controller.panel.fold.setChecked(False)
            controller.panel.fold.setChecked(True)
            controller.sync()
        assert tuple(calls) == before
        assert controller.panel.fold.isChecked()
        assert not any(settings.journal_dir.iterdir())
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
