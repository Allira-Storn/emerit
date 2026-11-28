# SPDX-License-Identifier: GPL-3.0-or-later
"""Native basket admission preserves the existing cache, focus and action owners."""

from copy import deepcopy
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from emerit.app.rare_circuit_qt import _source_words
from tests.test_rare_basket_present import basket_inputs, received_basket
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_circuits import SALE


def use_baskets(engine, *, alternatives=False):
    """The native test transport returns actual core packets, never a planner mock."""
    engine.rare_plan_source = "role"
    engine.rare_circuit_context_stamp = ("role", 1)

    def received(address, *, request, context_stamp, cancelled=None):
        engine.calls.append((address, request, context_stamp))
        sale = replace(SALE, system_address=address)
        proposals = [{"basket": received_basket(sale=sale).packet()}]
        if alternatives:
            proposals.append({"circuit": basket_inputs(sale=sale)[0].packet()})
        return {
            "address": address,
            "request": request,
            "context_stamp": context_stamp,
            "source_mode": "role",
            "computed_at": "2026-09-14T18:00:00Z",
            "plan": {"proposals": proposals},
        }

    engine.rare_circuit_plan = received


def open_fold(panel):
    QTest.mouseClick(panel.fold, Qt.MouseButton.LeftButton)
    assert panel.fold.isChecked() and panel._details_built


def test_basket_dispatch_uses_own_source_context_and_does_not_borrow_a_requested_source(native):
    sheet, controller, main, engine = native
    use_baskets(engine)
    controller.sync()
    main.finish()
    panel = controller.panel
    assert len(panel.proposals) == 1 and len(panel.proposals[0].groups) == 5
    assert "panier prévu de 2 rares : 70 t" in panel.groups[0].text()
    assert "Configuration du résultat" in panel.groups[4].text()
    assert "Synthetic ship" not in panel.groups[4].text()
    packet = controller._shown.packet
    before = deepcopy(packet)
    item = packet["plan"]["proposals"][0]
    assert _source_words(item) == _source_words({"source_context": item["basket"]["source_context"]})
    assert _source_words({**item, "circuit": {}, "source_context": item["basket"]["source_context"]}) == {}
    panel.receive_source("session")
    panel.render(packet, activation=controller._activation, state="pending")
    assert "Configuration du résultat" in panel.groups[4].text()
    assert "Ancien résultat" in panel.notice.text()
    assert packet == before


def test_basket_fold_preserves_two_structured_port_action_groups(native):
    sheet, controller, main, engine = native
    use_baskets(engine)
    controller.sync()
    main.finish()
    panel = controller.panel
    open_fold(panel)
    assert len(panel.proposals[0].ports) == 2 and len(panel.buttons) == 4
    for button in panel.buttons:
        button.click()
    assert main.opens == [
        (2, "Origin", {"facet": "markets", "allow_enrichment": False}),
        (1, "Target", {"facet": "markets", "allow_enrichment": False}),
    ]
    assert main.copies == ["Origin", "Target"]
    assert str(len(panel.proposals[0].details) + len(panel._coverage)) in panel.fold.text()


def test_warm_return_to_basket_schedules_no_worker_and_keeps_choice_fold_and_reading(native):
    sheet, controller, main, engine = native
    use_baskets(engine, alternatives=True)
    controller.sync()
    main.finish()
    panel = controller.panel
    open_fold(panel)
    QTest.mouseClick(panel.choice_buttons[1], Qt.MouseButton.LeftButton)
    assert panel._proposal_index == 1
    panel.details_scroll.verticalScrollBar().setValue(60)
    expected = panel.reading()
    sheet._facet = "markets"
    controller.sync()
    sheet._facet = "todo"
    controller.sync()
    assert len(engine.calls) == 1 and main.pending == []
    assert panel._proposal_index == 1 and panel.reading() == expected
    assert len(panel.choice_buttons) == 2 and panel.choice_buttons[1].isChecked()


def test_retained_basket_action_cannot_run_after_navigation_changes(native):
    sheet, controller, main, engine = native
    use_baskets(engine)
    controller.sync()
    main.finish()
    panel = controller.panel
    open_fold(panel)
    stale = panel.buttons[0]
    sheet.followed = (3, "Other")
    sheet._document_navigation += 1
    controller.sync()
    stale.click()
    assert main.opens == [] and main.copies == []
    main.finish()
    assert controller.panel.proposals[0].ports[1].address == 3


def test_basket_delayed_aba_result_is_rejected_and_cached_packet_remains_owned(native):
    sheet, controller, main, engine = native
    use_baskets(engine)
    controller.sync()
    first_request = main.pending.pop()
    sheet.followed = (3, "Other")
    sheet._document_navigation += 1
    controller.sync()
    sheet.followed = (1, "Target")
    sheet._document_navigation += 1
    controller.sync()
    main.finish(1)
    packet = controller._shown.packet
    first_request[2](first_request[1]())
    assert controller._shown.packet is packet
    assert controller.panel.proposals[0].ports[1].address == 1
    main.finish()
    assert controller._shown.packet is packet


def test_choice_keyboard_focus_does_not_reset_existing_basket_scroll_owner(native):
    sheet, controller, main, engine = native
    use_baskets(engine, alternatives=True)
    controller.sync()
    main.finish()
    panel = controller.panel
    open_fold(panel)
    QTest.mouseClick(panel.choice_buttons[0], Qt.MouseButton.LeftButton)
    assert panel.choice_buttons[0].hasFocus()
    QTest.keyClick(panel.choice_buttons[0], Qt.Key.Key_Space)
    assert panel.choice_buttons[0].hasFocus() and panel._proposal_index == 0
    panel.restore((True, 75))
    QTest.keyClick(panel.choice_buttons[0], Qt.Key.Key_Tab)
    assert panel._pending_scroll is None
