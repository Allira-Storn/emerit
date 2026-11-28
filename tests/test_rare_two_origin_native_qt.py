# SPDX-License-Identifier: GPL-3.0-or-later
"""A sequence choice is RAM-only and never revives detached native callbacks."""

from copy import deepcopy
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import rare_circuits as core
from emerit.app.rare_circuit_qt import _source_words
from tests.test_rare_basket_native_qt import open_fold
from tests.test_rare_basket_present import received_basket
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_two_origin_basket import context, row, tour


def use_tours(engine, *, future=True, alternatives=False):
    """Transport real core DTO packets across the existing native test boundary."""
    mode = "role" if future else "session"
    engine.rare_plan_source = mode
    engine.rare_circuit_context_stamp = (mode, 1)

    def received(address, *, request, context_stamp, cancelled=None):
        engine.calls.append((address, request, context_stamp))
        if engine.fail:
            raise ValueError("Synthetic unavailable source")
        if address == 1:
            result = tour(future=future)
        else:
            ctx = context(future=future)
            rows = (row(ctx=ctx), row("rare_b", 40, origin=3, ctx=ctx))
            rows = tuple(
                core.plan_two_port(
                    ctx,
                    item.buy_port,
                    replace(item.base, system_address=address, system_name=f"Target {address}"),
                    item.evidence.purchase_quote,
                    item.evidence.sale_quote,
                    item.evidence.rarity,
                    demand_limits_sale=False,
                )
                for item in rows
            )
            result, issues = core.two_origin_basket(rows[:1], rows[1:], demand_limits_sale=False)
            assert issues == ()
        proposals = [{"tour": result.packet()}]
        if alternatives:
            proposals.append({"basket": received_basket().packet()})
        return {
            "address": address,
            "request": request,
            "context_stamp": context_stamp,
            "source_mode": mode,
            "computed_at": "2026-09-14T18:00:00Z",
            "plan": {"proposals": proposals},
        }

    engine.rare_circuit_plan = received


def admit(controller, main, engine, **kwargs):
    use_tours(engine, **kwargs)
    controller.sync()
    main.finish()
    open_fold(controller.panel)
    QApplication.instance().processEvents()
    return controller.panel


def test_three_structured_ports_have_six_native_actions_and_source_is_not_borrowed(native):
    _sheet, controller, main, engine = native
    panel = admit(controller, main, engine)
    assert len(panel.groups) == 5 and len(panel.proposals) == 1
    assert len(panel.order_buttons) == 2 and len(panel.buttons) == 6
    assert panel.layout().spacing() == 3 and panel.order_buttons[0].isChecked()
    assert "A1" in panel.buttons[0].text() and "A2" in panel.buttons[2].text()
    for button in panel.buttons:
        button.click()
    assert main.opens == [
        (2, "Origin 2", {"facet": "markets", "allow_enrichment": False}),
        (3, "Origin 3", {"facet": "markets", "allow_enrichment": False}),
        (1, "Target", {"facet": "markets", "allow_enrichment": False}),
    ]
    assert main.copies == ["Origin 2", "Origin 3", "Target"]
    packet = controller._shown.packet
    before = deepcopy(packet)
    item = packet["plan"]["proposals"][0]
    assert _source_words(item) == _source_words({"source_context": item["tour"]["source_context"]})
    assert _source_words({**item, "circuit": {}, "source_context": item["tour"]["source_context"]}) == {}
    panel.receive_source("session")
    panel.render(packet, activation=controller._activation, state="pending")
    assert "Configuration du résultat" in panel.groups[4].text()
    assert "Ancien résultat" in panel.notice.text() and packet == before


def test_real_sequence_click_keeps_selector_objects_focus_budget_and_single_worker(native):
    _sheet, controller, main, engine = native
    panel = admit(controller, main, engine)
    before = panel.proposals[0]
    selectors = tuple(panel.order_buttons)
    QTest.mouseClick(selectors[1], Qt.MouseButton.LeftButton)
    assert tuple(panel.order_buttons) == selectors and selectors[1].hasFocus()
    assert selectors[1].isChecked() and not selectors[0].isChecked()
    after = panel.proposals[0]
    assert after.common_identity == before.common_identity and after.identity != before.identity
    assert after.groups[0] == before.groups[0] and after.groups[3] == before.groups[3]
    assert "A2 : Purchase 3 → A1 : Purchase 2" in after.groups[1]
    assert len(engine.calls) == 1 and main.pending == []
    assert controller._shown.order_keys == {after.common_identity: ((3, 12), (2, 11))}
    assert "3 tronçons" in panel.fold.text() and "0 alternatives reçues" in panel.fold.text()
    assert f"{len(after.details) + len(panel._coverage)} lignes de détail" in panel.fold.text()
    QTest.keyClick(selectors[1], Qt.Key.Key_Space)
    assert panel.proposals[0].identity == after.identity and selectors[1].hasFocus()
    assert selectors[1].isChecked()


def test_old_action_callback_is_revoked_even_after_sequence_zero_one_zero(native):
    _sheet, controller, main, engine = native
    panel = admit(controller, main, engine)
    stale = panel.buttons[1]
    original = panel.proposals[0].identity
    panel.order_buttons[1].click()
    panel.order_buttons[0].click()
    assert panel.proposals[0].identity == original
    stale.click()
    assert main.opens == main.copies == []
    panel.buttons[1].click()
    assert main.copies == ["Origin 2"]


def test_old_sequence_selector_is_revoked_after_proposal_zero_one_zero(native):
    _sheet, controller, main, engine = native
    panel = admit(controller, main, engine, alternatives=True)
    stale = panel.order_buttons[1]
    identity = panel.proposals[0].identity
    panel.choice_buttons[1].click()
    assert panel.layout().spacing() == 3 and panel.order_buttons == []
    panel.choice_buttons[0].click()
    assert panel.proposals[0].identity == identity
    stale.click()
    assert panel.proposals[0].identity == identity
    panel.order_buttons[1].click()
    assert panel.proposals[0].identity != identity and len(engine.calls) == 1


def test_warm_reading_preserves_sequence_fold_scroll_and_adds_no_worker(native):
    sheet, controller, main, engine = native
    panel = admit(controller, main, engine)
    panel.order_buttons[1].click()
    QApplication.instance().processEvents()
    panel.details_scroll.verticalScrollBar().setValue(60)
    expected = panel.reading()
    assert expected == (True, 60)
    identity = panel.proposals[0].identity
    for _index in range(3):
        sheet._facet = "markets"
        controller.sync()
        sheet._facet = "todo"
        controller.sync()
    QApplication.instance().processEvents()
    assert panel.reading() == expected
    assert panel.proposals[0].identity == identity and panel.order_buttons[1].isChecked()
    assert len(engine.calls) == 1 and main.pending == []


def test_pending_failure_and_source_change_retain_only_the_shown_packets_order(native):
    _sheet, controller, main, engine = native
    panel = admit(controller, main, engine)
    panel.order_buttons[1].click()
    identity = panel.proposals[0].identity
    packet = deepcopy(controller._shown.packet)
    engine.rare_circuit_context_stamp = ("role", 2)
    controller.sync()
    assert panel.proposals[0].identity == identity and panel.order_buttons[1].isChecked()
    engine.fail = True
    main.finish()
    assert panel.proposals[0].identity == identity and "actualisation impossible" in panel.notice.text()
    assert controller._shown.packet == packet
    panel.buttons[1].click()
    assert main.copies == [] and not panel.buttons[1].isEnabled()


def test_navigation_revokes_actions_and_sequence_choices_before_new_result(native):
    sheet, controller, main, engine = native
    panel = admit(controller, main, engine)
    action, selector = panel.buttons[1], panel.order_buttons[1]
    sheet.followed = (4, "Other")
    sheet._document_navigation += 1
    controller.sync()
    action.click()
    selector.click()
    assert main.opens == main.copies == []
    main.finish()
    open_fold(panel)
    assert panel.proposals[0].ports[-1].address == 4
    assert panel.order_buttons[0].isChecked()


def test_delayed_aba_result_never_replaces_the_new_reading_or_its_local_sequence(native):
    sheet, controller, main, engine = native
    use_tours(engine)
    controller.sync()
    old = main.pending.pop()
    sheet.followed = (4, "Other")
    sheet._document_navigation += 1
    controller.sync()
    sheet.followed = (1, "Target")
    sheet._document_navigation += 1
    controller.sync()
    main.finish(1)
    open_fold(controller.panel)
    controller.panel.order_buttons[1].click()
    before = controller._shown
    identity = controller.panel.proposals[0].identity
    old[2](old[1]())
    assert controller._shown is before and controller.panel.proposals[0].identity == identity
    main.finish()
    assert controller._shown is before and controller.panel.order_buttons[1].isChecked()


def test_session_default_uses_same_native_sequence_control_without_future_provenance(native):
    _sheet, controller, main, engine = native
    panel = admit(controller, main, engine, future=False)
    assert panel.source_box.currentData() == "session"
    panel.order_buttons[1].click()
    assert "session" in panel.groups[4].text() and "Configuration du résultat" not in panel.groups[4].text()
    assert panel.proposals[0].selected_order_key == ((3, 12), (2, 11))
    assert len(engine.calls) == 1
