# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic Main callbacks keep rare estimation controls and admissions current."""

from threading import Event

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, market_selection
from emerit.app import qt
from tests.test_rare_seller_batch_20261108 import engine_listing
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


@pytest.fixture
def running_main(owner, monkeypatch, request):
    previous = i18n.interface().code
    assert i18n.install(getattr(request, "param", "fr")) in ("fr", "en")
    # The owner fixture freezes the Engine clock before construction.
    engine, settings, _ = engine_listing(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    events = {"rare_nearby": Event(), "rare_nearby_estimate": Event()}
    try:
        main.show()
        main.tabs.setCurrentWidget(main.candidates_page)
        main.open_rare_nearby()
        panel = main.rare_nearby_panel
        panel._bridge.completed.connect(
            lambda name, _value: events[name].set() if name in events else None,
            Qt.ConnectionType.DirectConnection,
        )
        panel.center.setText("Target")
        panel.radius.setValue(300)
        QTest.mouseClick(panel.search, Qt.MouseButton.LeftButton)
        assert events["rare_nearby"].wait(12), "Synthetic search did not complete"
        app.processEvents()
        assert panel.result is not None and not panel._running
        for index in range(panel.tables[0].rowCount()):
            panel.tables[0].selectRow(index)
            if panel._selected() is not None and panel._selected().market_id == 11:
                break
        else:
            pytest.fail("Synthetic seller not shown")
        yield main, panel, app, events
    finally:
        main.quitting = True
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.close()
        app.processEvents()
        i18n.install(previous)


def isolate_notifications(main, panel, monkeypatch):
    """Do not start existing sheet work when exercising its actual owner callbacks."""
    for sheet in main.sheets:
        monkeypatch.setattr(sheet, "_market_verification_pending", lambda: None)
        monkeypatch.setattr(sheet, "_market_verification_failed", lambda: None)
        monkeypatch.setattr(sheet, "projection_context_changed", lambda: None)
        monkeypatch.setattr(sheet.ground_panel, "projection_context_changed", lambda: None)
    monkeypatch.setattr(main.here, "_refresh_guide", lambda **_kwargs: None)
    calls = []
    monkeypatch.setattr(panel._worker, "request", lambda *args: calls.append(args))
    return calls


def strict_on(main):
    # Exercise the actual SystemSheet owner callback, not the panel helper.
    main.here._market_origin_refresh_requested()
    assert main._market_strict_verification_required is True


def strict_off(main, monkeypatch, *, stamp=None):
    # Deliver a real guide-origin callback with a synthetic, current read.
    sheet = main.here
    intent = ("synthetic-intent",)
    monkeypatch.setattr(sheet, "_guide_origin_intent", lambda: intent)
    sheet._guide_origin_pending = (777, intent)
    sheet._guide_origin_market = None
    seq = main._market_strict_last_receipt + 1
    sheet._receive_guide_origin((777, True, "received", stamp or market_selection.Snapshot({}).stamp, seq))
    assert main._market_strict_verification_required is False


@pytest.mark.parametrize(("running_main", "language"), [("fr", "fr"), ("en", "en")], indirect=["running_main"])
def test_real_owner_callback_updates_controls_without_estimate_or_click(running_main, monkeypatch, language):
    main, panel, _app, _events = running_main
    calls = isolate_notifications(main, panel, monkeypatch)
    assert panel.estimate_all_button.isEnabled() and panel.estimate_selected_button.isEnabled()
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()
    strict_on(main)
    expected = (
        "Choix de marché indisponible pour l'estimation."
        if language == "fr"
        else "Market selection unavailable for estimation."
    )
    assert panel.estimate_message.text() == expected
    assert not panel.estimate_all_button.isEnabled() and not panel.estimate_selected_button.isEnabled()
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()
    assert calls == []
    strict_off(main, monkeypatch)
    assert panel.estimate_all_button.isEnabled() and panel.estimate_selected_button.isEnabled()
    assert calls == []


def test_pending_estimate_is_cancelled_and_old_result_cannot_return_after_recovery(running_main, monkeypatch):
    main, panel, _app, _events = running_main
    calls = isolate_notifications(main, panel, monkeypatch)
    panel._estimate_selected()
    assert len(calls) == 1 and panel._estimate_pending is not None
    request, result = calls[0][1]()
    strict_on(main)
    assert panel._estimate_pending is None
    strict_off(main, monkeypatch)
    panel._receive("rare_nearby_estimate", (request, result))
    assert panel._estimate_rows == {} and not panel.copy_sale_button.isEnabled()
    assert len(calls) == 1
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()


def test_new_stamp_cancels_pending_before_first_estimated_row(running_main, monkeypatch):
    main, panel, _app, _events = running_main
    calls = isolate_notifications(main, panel, monkeypatch)
    assert main._receive_market_selection_stamp(market_selection.Snapshot({}).stamp)
    panel._estimate_selected()
    assert len(calls) == 1 and panel._estimate_pending is not None and not panel._estimate_rows
    request, result = calls[0][1]()
    assert main._receive_market_selection_stamp(market_selection.Snapshot({1: {2}}, revision=999).stamp)
    assert panel._estimate_pending is None
    panel._receive("rare_nearby_estimate", (request, result))
    assert panel._estimate_rows == {} and not panel.copy_sale_button.isEnabled()
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()
    assert len(calls) == 1


def test_new_market_stamp_revokes_existing_sale_without_changing_purchase(running_main, monkeypatch):
    main, panel, app, events = running_main
    QTest.mouseClick(panel.estimate_selected_button, Qt.MouseButton.LeftButton)
    assert events["rare_nearby_estimate"].wait(12)
    app.processEvents()
    assert panel.copy_sale_button.isEnabled() and panel.open_sale_button.isEnabled()
    calls = isolate_notifications(main, panel, monkeypatch)
    # The first receipt may establish Main's stamp; a newer one invalidates B.
    initial = panel._estimate_market_stamp
    assert main._receive_market_selection_stamp(initial)
    changed = market_selection.Snapshot({1: {2}}, revision=999).stamp
    assert main._receive_market_selection_stamp(changed)
    assert not panel.copy_sale_button.isEnabled() and not panel.open_sale_button.isEnabled()
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()
    assert calls == []


def test_matching_stamp_promotion_updates_unverified_label_before_click(running_main, monkeypatch):
    """A strict first receipt now promotes the stamp before the action is enabled."""
    main, panel, app, events = running_main
    assert getattr(main, "_market_selection_stamp", None) is None
    QTest.mouseClick(panel.estimate_selected_button, Qt.MouseButton.LeftButton)
    assert events["rare_nearby_estimate"].wait(12)
    app.processEvents()
    assert panel.copy_sale_button.isEnabled()
    assert getattr(main, "_market_selection_stamp", None) == panel._estimate_market_stamp
    assert "non vérifié" not in panel.sale_action_status.text()
    calls = isolate_notifications(main, panel, monkeypatch)
    assert main._receive_market_selection_stamp(panel._estimate_market_stamp)
    assert panel.copy_sale_button.isEnabled()
    assert "non vérifié" not in panel.sale_action_status.text()
    assert "estimation datée" in panel.sale_action_status.text()
    assert main._receive_market_selection_stamp(market_selection.Snapshot({1: {2}}, revision=999).stamp)
    assert not panel.copy_sale_button.isEnabled() and not panel.open_sale_button.isEnabled()
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()
    assert calls == []


def test_owner_notifications_do_not_read_or_dispatch(running_main, monkeypatch):
    main, panel, _app, _events = running_main
    calls = isolate_notifications(main, panel, monkeypatch)

    def unexpected(*_args, **_kwargs):
        pytest.fail("Notification started an I/O, fleet sync or view job")

    with monkeypatch.context() as guard:
        guard.setattr(panel, "_sync_fleet", unexpected)
        guard.setattr(main, "_request_view", unexpected)
        guard.setattr(main.engine, "_read", unexpected)
        strict_on(main)
        strict_off(main, monkeypatch)
        assert main._receive_market_selection_stamp(market_selection.Snapshot({1: {2}}, revision=999).stamp)
        assert calls == []


def test_real_view_event_notifies_panel_with_real_sheet_projections(running_main, monkeypatch):
    main, panel, _app, _events = running_main
    calls = []
    monkeypatch.setattr(panel._worker, "request", lambda *args: calls.append(args))
    sheet = main.here
    sheet._market_origin_refresh_requested()
    assert main._market_strict_verification_required
    assert not panel.estimate_all_button.isEnabled()
    intent = ("synthetic-view-intent",)
    monkeypatch.setattr(sheet, "_guide_origin_intent", lambda: intent)
    # Avoid unrelated guide acquisition; keep all market projections real.
    monkeypatch.setattr(sheet, "_refresh_guide", lambda **_kwargs: None)
    sheet._guide_origin_pending = (888, intent)
    sheet._guide_origin_market = None
    main._appliers["synthetic_guide_origin"] = sheet._receive_guide_origin
    seq = main._market_strict_last_receipt + 1
    stamp = market_selection.Snapshot({}).stamp
    main.on_engine_event("view:synthetic_guide_origin", (888, True, "received", stamp, seq))
    assert not main._market_strict_verification_required
    assert panel.estimate_all_button.isEnabled() and panel.estimate_selected_button.isEnabled()
    assert panel.copy_button.isEnabled() and panel.open_button.isEnabled()
    assert calls == []


def test_repeated_strict_callback_does_not_dispatch_work(running_main, monkeypatch):
    main, panel, _app, _events = running_main
    calls = isolate_notifications(main, panel, monkeypatch)
    strict_on(main)
    strict_on(main)
    assert not panel.estimate_all_button.isEnabled() and calls == []
    strict_off(main, monkeypatch)
    strict_off(main, monkeypatch)
    assert panel.estimate_all_button.isEnabled() and calls == []
