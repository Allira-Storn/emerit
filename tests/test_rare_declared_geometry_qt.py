# SPDX-License-Identifier: GPL-3.0-or-later
"""The existing native fold reads declared effort and retains its own packet on reentry."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import rare_circuit_present, ship_roles
from emerit.app import qt
from tests.test_advice_fleet_native_qt import _application, _close
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_circuit_reader import _prepare
from tests.test_rare_declared_geometry_present import declared_context
from tests.test_rare_role_native_qt import source_native as source_native
from tests.test_rare_role_reader import document
from tests.test_ship_roles_engine import _store
from tests.test_ship_roles_engine import owner as owner


def test_existing_native_five_groups_and_keyboard_fold_render_real_declared_packets(source_native):
    _sheet, controller, main, engine = source_native
    engine.future = declared_context()
    engine.select_rare_plan_source("role")
    controller.sync()
    result = main.finish()
    panel = controller.panel
    assert len([label for label in panel.groups if not label.isHidden()]) == 5
    assert "aller 12 sauts estimés, retour 4 sauts estimés" in panel.groups[2].text()
    assert "lot prévu : 30 t" in panel.groups[0].text()
    panel.fold.setFocus()
    QTest.keyClick(panel.fold, Qt.Key.Key_Space)
    QApplication.instance().processEvents()
    assert panel.fold.isChecked() and panel._details_built
    assert panel.fold.text() == rare_circuit_present.details_label(panel.proposals, coverage_count=len(panel._coverage))
    assert "Modèle déclaré" in " ".join(panel.proposals[0].details)
    assert result["plan"]["proposals"][0]["circuit"]["legs"][0]["declared_geometry"]["estimated_jumps"] == 12
    assert len(panel.buttons) == 4 and len(panel.choice_buttons) == 2


def test_dated_declared_packet_stays_its_own_model_during_pending_error_and_hot_return(source_native):
    sheet, controller, main, engine = source_native
    engine.future = declared_context()
    engine.select_rare_plan_source("role")
    controller.sync()
    main.finish()
    panel = controller.panel
    panel.fold.setChecked(True)
    panel._choose(1)
    QApplication.instance().processEvents()
    bar = panel.details_scroll.verticalScrollBar()
    assert bar.maximum() > 35
    bar.setValue(35)
    reading, groups = controller._shown, tuple(label.text() for label in panel.groups)
    before = panel.reading()
    old_button = panel.buttons[0]
    engine.future = declared_context(empty=50, loaded=50)
    engine.epoch += 1
    engine.revision += 1
    controller.sync()
    assert tuple(label.text() for label in panel.groups) == groups
    assert "non actualisé" in panel.notice.text()
    old_button.click()
    assert main.opens == []
    engine.fail = True
    main.finish()
    assert controller._shown is reading and tuple(label.text() for label in panel.groups) == groups
    assert "actualisation impossible" in panel.notice.text()
    assert panel._proposal_index == 1 and panel.reading() == before
    calls = len(engine.calls)
    sheet._facet = "markets"
    controller.sync()
    sheet._facet = "todo"
    controller.sync()
    QApplication.instance().processEvents()
    assert controller._shown is reading and panel.reading() == before
    assert main.pending == [] and len(engine.calls) == calls


def test_real_main_future_receives_declared_effort_without_a_new_native_owner(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = document()
    role = next(item for item in original.roles if item.role == "long_range_cargo")
    changed = replace(
        role,
        overrides=(
            *role.overrides,
            ("empty_range", ship_roles.EvidenceValue(10.0, "user", None, "2026-09-12T11:00:00Z", "own-editor-field")),
        ),
    )
    value = replace(original, roles=tuple(changed if item.role == changed.role else item for item in original.roles))
    _store(engine, value)
    engine.select_rare_plan_source("role")
    app = _application(monkeypatch)
    main = qt.MainWindow(engine, settings)
    main.timer.stop()
    try:
        main.resize(944, 800)
        main.open_system(1, "Target", facet="todo", allow_enrichment=False)
        main.show()
        app.processEvents()
        sheet = main.consulted
        panel = sheet.rare_circuit.panel
        assert not sheet.rare_tools_toggle.isChecked() and not panel.isVisible()
        sheet._guide_scroll.ensureWidgetVisible(sheet.rare_tools_toggle, 0, 8)
        QTest.mouseClick(sheet.rare_tools_toggle, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert sheet.rare_tools_toggle.isChecked() and panel.isVisible()
        assert "aller 12 sauts estimés, retour 4 sauts estimés" in panel.groups[2].text()
        assert len([label for label in panel.groups if label.isVisible()]) == 5
        assert sheet.fleet_selector.combo.isEnabled()
        packet = sheet.rare_circuit._shown.packet
        assert packet["source_mode"] == "role" and packet["fleet"] is None
        text = "\n".join(panel.proposals[0].details)
        assert "own-editor-field" in text and "unité non précisée" in text
        assert not any(settings.journal_dir.iterdir())
    finally:
        _close(main, app)
