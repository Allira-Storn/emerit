"""Synthetic purchase/sale navigation preserves the selected received identity."""

from copy import deepcopy
from threading import Event

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from emerit import i18n, market_selection
from emerit.app import qt
from emerit.storage import db, repo
from tests.test_rare_nearby_qt import _names
from tests.test_rare_seller_batch_20261108 import engine_listing
from tests.test_rare_seller_ranking_panel_qt_20261108 import admit, offer
from tests.test_rare_seller_ranking_panel_qt_20261108 import panel as panel
from tests.test_ship_roles_engine import Frozen
from tests.test_ship_roles_engine import owner as owner


def prepared(panel, *, rates=None):
    widget, main, app = panel
    items = (offer("Purchase One", 101, 80), offer("Purchase Two", 102, 80))
    admit(widget, items)
    main.engine.rates = rates if rates is not None else {101: 5000.0, 102: 6000.0}
    widget.show()
    app.processEvents()
    widget._estimate_all()
    request, result = widget._worker.jobs[-1]()
    for row in result["rows"]:
        if row["best"]:
            number = row["key"][1]
            row["best"]["offer"]["port"].update(system_name=f"Sale {number}", system_address=number + 1000)
    return widget, main, app, request, result


def receive(widget, request, result):
    widget._receive("rare_nearby_estimate", (request, result))


def reestimate_selected(widget):
    widget._estimate_selected()
    request, result = widget._worker.jobs[-1]()
    for row in result["rows"]:
        if row["best"]:
            number = row["key"][1]
            row["best"]["offer"]["port"].update(system_name=f"Sale {number}", system_address=number + 1000)
    receive(widget, request, result)


def select(widget, name):
    table = widget.tables[0]
    table.selectRow(_names(table).index(name))


def click(button, app):
    assert button.isEnabled()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    app.processEvents()


def market_unverified_visible(widget):
    texts = [label.text() for label in widget.findChildren(QLabel) if label.isVisible()]
    texts.append(widget.detail.toPlainText())
    return any("marché" in text.casefold() and "vérifi" in text.casefold() for text in texts)


def test_distinct_purchase_and_sale_actions_follow_selected_offer(panel):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    click(widget.copy_button, app)
    click(widget.copy_sale_button, app)
    click(widget.open_button, app)
    click(widget.open_sale_button, app)
    assert main.copied == ["Purchase One", "Sale 101"]
    assert main.opened == [(101, "Purchase One", False), (1101, "Sale 101", False)]
    select(widget, "Purchase Two")
    click(widget.copy_sale_button, app)
    click(widget.open_sale_button, app)
    assert main.copied[-1] == "Sale 102" and main.opened[-1] == (1102, "Sale 102", False)


def test_no_selection_disables_actions_and_explains_next_step(panel):
    widget, _main, app, request, result = prepared(panel)
    receive(widget, request, result)
    widget.tables[0].clearSelection()
    widget.tables[0].setCurrentCell(-1, -1)
    app.processEvents()
    assert not widget.open_sale_button.isEnabled() and not widget.copy_sale_button.isEnabled()
    messages = [label.text() for label in widget.findChildren(QLabel)] + [widget.detail.toPlainText()]
    assert any("lectionne une offre" in text for text in messages)


@pytest.mark.parametrize("invalid_name", [None, "", "   ", "Bad\nSystem"])
def test_missing_or_invalid_sale_name_never_opens_or_copies(panel, invalid_name):
    widget, main, app, request, result = prepared(panel)
    result["rows"][0]["best"]["offer"]["port"]["system_name"] = invalid_name
    receive(widget, request, result)
    select(widget, "Purchase One")
    widget.open_sale()
    widget.copy_sale()
    app.processEvents()
    assert main.opened == [] and main.copied == []


@pytest.mark.parametrize("bad_address", [None, 0, -1, True, "1101"])
def test_sale_navigation_requires_positive_integer_address(panel, bad_address):
    widget, main, app, request, result = prepared(panel)
    result["rows"][0]["best"]["offer"]["port"]["system_address"] = bad_address
    receive(widget, request, result)
    select(widget, "Purchase One")
    widget.open_sale()
    app.processEvents()
    assert main.opened == []
    if widget.copy_sale_button.isEnabled():
        click(widget.copy_sale_button, app)
        assert main.copied == ["Sale 101"]


def test_known_zero_does_not_hide_received_sale_destination(panel):
    widget, main, app, request, result = prepared(panel, rates={101: 0.0, 102: 100.0})
    receive(widget, request, result)
    select(widget, "Purchase One")
    click(widget.copy_sale_button, app)
    assert main.copied == ["Sale 101"]


@pytest.mark.parametrize("finish", ["cancel", "error"])
def test_pending_and_failed_sale_estimate_keeps_purchase_actions(panel, finish):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    widget._estimate_selected()
    assert not widget.open_sale_button.isEnabled() and not widget.copy_sale_button.isEnabled()
    click(widget.copy_button, app)
    if finish == "cancel":
        widget._cancel_estimate()
    else:
        widget._receive("rare_nearby_estimate", (widget._estimate_pending, "deadline"))
    assert not widget.open_sale_button.isEnabled() and not widget.copy_sale_button.isEnabled()
    click(widget.open_button, app)
    assert main.copied == ["Purchase One"] and main.opened == [(101, "Purchase One", False)]


def test_late_result_and_selection_aba_cannot_revive_old_sale(panel):
    widget, main, app, old_request, old_result = prepared(panel)
    select(widget, "Purchase One")
    widget._cancel_estimate()
    widget._estimate_all()
    new_request, new_result = widget._worker.jobs[-1]()
    for row in new_result["rows"]:
        if row["best"]:
            number = row["key"][1]
            row["best"]["offer"]["port"].update(system_name=f"New {number}", system_address=number + 2000)
    receive(widget, old_request, old_result)
    assert not widget.copy_sale_button.isEnabled()
    receive(widget, new_request, new_result)
    select(widget, "Purchase Two")
    select(widget, "Purchase One")
    click(widget.copy_sale_button, app)
    assert main.copied == ["New 101"]


@pytest.mark.parametrize("change", ["ship", "market", "unknown_market", "strict_market", "database"])
def test_changed_context_revokes_sale_without_falling_back_to_purchase(panel, change):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    if change == "ship":
        main.engine.ship_revision += 1
    elif change == "market":
        main._market_selection_stamp = "other-market"
    elif change == "unknown_market":
        main._market_selection_stamp = None
    elif change == "strict_market":
        main._market_strict_verification_required = True
    else:
        main.engine.generation += 1
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert main.copied == [] and main.opened == []


def test_both_copy_actions_do_not_dispatch_fleet_or_open_database(panel, monkeypatch):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    before = len(widget._worker.jobs)
    monkeypatch.setattr(type(main.engine), "advice_fleet_context_stamp", property(lambda _self: ("unseen",)))
    monkeypatch.setattr(main.engine, "advice_fleet", lambda **_kwargs: pytest.fail("fleet read on copy"))
    monkeypatch.setattr(db, "connect_readonly", lambda *_args, **_kwargs: pytest.fail("database read on copy"))
    click(widget.copy_button, app)
    click(widget.copy_sale_button, app)
    assert len(widget._worker.jobs) == before and main.copied == ["Purchase One", "Sale 101"]


def test_mutated_row_after_admission_cannot_redirect_sale(panel):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    original = deepcopy(result["rows"][0]["best"]["offer"]["port"])
    result["rows"][0]["best"]["offer"]["port"].update(system_name="Other", system_address=9999)
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert "Other" not in main.copied and all(item[0] != 9999 for item in main.opened)
    assert original["system_name"] == "Sale 101"


def test_unknown_market_does_not_mutate_main_and_still_rechecks_context(panel, monkeypatch):
    widget, main, app, request, result = prepared(panel)
    main._market_selection_stamp = None

    def receive_stamp(_stamp):
        pytest.fail("descriptive sale reference must not mutate the shared market stamp")

    monkeypatch.setattr(main, "_receive_market_selection_stamp", receive_stamp, raising=False)
    receive(widget, request, result)
    select(widget, "Purchase One")
    assert main._market_selection_stamp is None
    main.engine.ship_revision += 1
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert main.copied == [] and main.opened == []


def test_initially_unknown_market_promotes_matching_stamp_and_refuses_later_loss(panel):
    widget, main, app, request, result = prepared(panel)
    main._market_selection_stamp = None
    receive(widget, request, result)
    select(widget, "Purchase One")
    main._market_selection_stamp = "synthetic-market"
    widget.copy_sale()
    assert main.copied == []
    reestimate_selected(widget)
    widget.copy_sale()
    app.processEvents()
    assert main.copied == ["Sale 101"]
    main._market_selection_stamp = None
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert main.copied == ["Sale 101"] and main.opened == []


@pytest.mark.parametrize("lost_stamp", [None, "other-market"])
def test_lost_or_divergent_market_stamp_never_revives_old_admission(panel, lost_stamp):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    main._market_selection_stamp = lost_stamp
    widget.copy_sale()
    assert main.copied == []
    main._market_selection_stamp = "synthetic-market"
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert main.copied == [] and main.opened == []


def test_market_stamp_promoted_on_one_row_then_lost_revokes_other_row(panel):
    widget, main, app, request, result = prepared(panel)
    main._market_selection_stamp = None
    receive(widget, request, result)
    select(widget, "Purchase One")
    main._market_selection_stamp = "synthetic-market"
    reestimate_selected(widget)
    widget.copy_sale()
    assert main.copied == ["Sale 101"]
    main._market_selection_stamp = None
    widget.copy_sale()
    main._market_selection_stamp = "synthetic-market"
    select(widget, "Purchase Two")
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert main.copied == ["Sale 101"] and main.opened == []


def test_strict_market_failure_then_recovery_does_not_revive_other_row(panel):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    main._market_strict_verification_required = True
    widget.copy_sale()
    main._market_strict_verification_required = False
    select(widget, "Purchase Two")
    widget.copy_sale()
    widget.open_sale()
    app.processEvents()
    assert main.copied == [] and main.opened == []


@pytest.mark.parametrize("action", ["copy", "open"])
def test_reentrant_selection_change_refuses_the_click(panel, monkeypatch, action):
    widget, main, app, request, result = prepared(panel)
    receive(widget, request, result)
    select(widget, "Purchase One")
    original_update = widget._update_sale_actions
    changed = [False]

    def reentrant_update():
        original_update()
        if not changed[0]:
            changed[0] = True
            select(widget, "Purchase Two")

    monkeypatch.setattr(widget, "_update_sale_actions", reentrant_update)
    if action == "copy":
        widget.copy_sale()
    else:
        widget.open_sale()
    app.processEvents()
    assert changed[0] and widget._selected().system == "Purchase Two"
    assert main.copied == [] and main.opened == []


@pytest.mark.parametrize("language", ["fr", "en"])
def test_action_labels_distinguish_purchase_and_sale(panel, language):
    widget, _main, _app = panel
    previous = i18n.interface().code
    try:
        assert i18n.install(language) == language
        widget.retranslate()
        if language == "fr":
            expected = (
                "Ouvrir le système d'achat",
                "Copier le système d'achat",
                "Ouvrir le système de vente",
                "Copier le système de vente",
            )
        else:
            expected = ("Open purchase system", "Copy purchase system", "Open sale system", "Copy sale system")
        assert (
            tuple(
                button.text()
                for button in (widget.open_button, widget.copy_button, widget.open_sale_button, widget.copy_sale_button)
            )
            == expected
        )
    finally:
        i18n.install(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
def test_strict_market_explains_disabled_estimation_in_both_languages(panel, language):
    previous = i18n.interface().code
    try:
        assert i18n.install(language) == language
        widget, main, app, request, result = prepared(panel)
        receive(widget, request, result)
        select(widget, "Purchase One")
        main._market_strict_verification_required = True
        widget.check_generation()
        app.processEvents()
        expected = (
            "Choix de marché indisponible pour l'estimation."
            if language == "fr"
            else "Market selection unavailable for estimation."
        )
        assert widget.estimate_message.text() == expected
        assert not widget.estimate_all_button.isEnabled()
        assert not widget.estimate_selected_button.isEnabled()
        assert not widget.copy_sale_button.isEnabled()
        assert not widget.open_sale_button.isEnabled()
    finally:
        i18n.install(previous)


def test_real_main_can_use_sale_after_search_without_prior_sheet(owner, monkeypatch):
    engine, settings, _ = engine_listing(owner)
    monkeypatch.setattr(qt, "datetime", Frozen)
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    copied = []
    monkeypatch.setattr(main, "_copy_name", copied.append)
    events = {"rare_nearby": Event(), "rare_nearby_estimate": Event()}
    try:
        assert getattr(main, "_market_selection_stamp", None) is None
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
        QTest.mouseClick(panel.estimate_all_button, Qt.MouseButton.LeftButton)
        assert events["rare_nearby_estimate"].wait(12), "Synthetic estimate did not complete"
        app.processEvents()
        table = panel.tables[0]
        for index in range(table.rowCount()):
            table.selectRow(index)
            if panel._selected() is not None and panel._selected().market_id == 11:
                break
        else:
            pytest.fail("Synthetic seller not shown")
        assert panel._estimate_rows[panel._offer_identity(panel._selected())]["status"] == "estimated"
        assert main._market_selection_stamp == panel._estimate_market_stamp
        assert panel.copy_sale_button.isEnabled() and panel.open_sale_button.isEnabled()
        assert not market_unverified_visible(panel)
        expected = panel._estimate_rows[panel._offer_identity(panel._selected())]["best"]["offer"]["port"]
        opened = []
        monkeypatch.setattr(main, "open_system", lambda address, name, **kwargs: opened.append((address, name, kwargs)))
        QTest.mouseClick(panel.copy_sale_button, Qt.MouseButton.LeftButton)
        assert copied == [expected["system_name"]]
        QTest.mouseClick(panel.open_sale_button, Qt.MouseButton.LeftButton)
        assert opened == [(expected["system_address"], expected["system_name"], {"allow_enrichment": False})]
    finally:
        main.quitting = True
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.close()
        app.processEvents()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not shiboken6.isValid(main)


def test_real_main_treats_malformed_unverified_market_as_descriptive_only(owner, monkeypatch):
    engine, settings, _ = engine_listing(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_meta(conn, market_selection.META_KEY, "{invalid synthetic JSON")
        conn.execute("COMMIT")
    finally:
        conn.close()
    monkeypatch.setattr(qt, "datetime", Frozen)
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app.platformName() == "offscreen"
    main = qt.MainWindow(engine, settings, background_views=True)
    main.timer.stop()
    copied = []
    monkeypatch.setattr(main, "_copy_name", copied.append)
    events = {"rare_nearby": Event(), "rare_nearby_estimate": Event()}
    try:
        assert getattr(main, "_market_selection_stamp", None) is None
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
        assert events["rare_nearby"].wait(12)
        app.processEvents()
        QTest.mouseClick(panel.estimate_all_button, Qt.MouseButton.LeftButton)
        assert events["rare_nearby_estimate"].wait(12)
        app.processEvents()
        assert getattr(main, "_market_selection_stamp", None) is None
        table = panel.tables[0]
        for index in range(table.rowCount()):
            table.selectRow(index)
            if panel._selected() is not None and panel._selected().market_id == 11:
                break
        else:
            pytest.fail("Synthetic seller not shown")
        assert not panel.copy_sale_button.isEnabled() and not panel.open_sale_button.isEnabled()
        assert market_unverified_visible(panel)
        assert panel._estimate_rows[panel._offer_identity(panel._selected())]["status"] == "estimated"
        assert getattr(main, "_market_selection_stamp", None) is None
        main._market_strict_verification_required = True
        opened = []
        monkeypatch.setattr(main, "open_system", lambda *args, **kwargs: opened.append((args, kwargs)))
        panel.copy_sale()
        panel.open_sale()
        assert copied == [] and opened == []
    finally:
        main.quitting = True
        main.stop_views()
        engine.unsubscribe(main.listener)
        main.close()
        app.processEvents()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not shiboken6.isValid(main)
