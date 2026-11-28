# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Whole factual views and native actions keep each recorded purchase identity."""

from copy import deepcopy
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import i18n, rare_circuit_present, rare_circuits, rare_ship_plan
from emerit.app.system_sheet import SystemSheet
from emerit.storage import db
from tests.test_d319_history_route_controller_qt import _Sheet
from tests.test_fleet import add, outfit
from tests.test_rare_history_two_origin_reader import expected_packet, fixture_three, seed
from tests.test_rare_observed_baskets import derive, received
from tests.test_rare_observed_multi_origins import received_two_origins
from tests.test_ship_roles_engine import owner as owner

_APP = None


@pytest.fixture(autouse=True)
def restore_language():
    i18n.install("fr")
    yield
    i18n.install("fr")


@pytest.mark.parametrize("language", ["fr", "en"])
def test_complete_view_uses_each_members_own_origin_and_recorded_order(conn, language):
    inputs = fixture_three(conn)
    draft = expected_packet(inputs)
    packet = {"history_draft": draft, "source_mode": "session", "computed_at": draft["at"]}
    before = deepcopy(packet)
    route = seed()
    i18n.install(language)
    ui = i18n.lang(language)
    historical = "12/09/2026" if language == "fr" else "12 Sep 2026"
    observation = "14/09/2026" if language == "fr" else "14 Sep 2026"
    at = observation + " 18:00:00 UTC"
    labels = (
        ("Premier achat", "Deuxième achat", "Vente")
        if language == "fr"
        else ("First purchase", "Second purchase", "Sale")
    )
    expected_groups = (
        ui.tr("Premier achat : {0} → deuxième achat : {1} → vente : {2}.").format(
            "Port 11 · First", "Port 12 · Second", "Port 10 · Sale"
        ),
        ui.tr("{0} · {1}").format(
            "2 marchandises" if language == "fr" else "2 commodities",
            ui.tr("Relevés examinés ; conditions à confirmer"),
        ),
        ui.tr("Panier source · dernière vente reçue : {0}.").format(historical + " 12:30:00 UTC"),
        ui.tr("Configuration du résultat : {0} · {1} · soute {2} t · équipement du {3}.").format(
            ui.tr("choix de session"), ui.tr("inconnu"), "20", at
        ),
        ui.tr(
            "Deux achats dans leur ordre historique, puis vente ; étapes intermédiaires non reconstituées, "
            "quantités et rendement non calculés."
        ),
    )
    # These complete rows use literal public fixture inputs, never target formatters.
    expected_details = [
        ui.tr("{0} : {1} · compatibilité de l'aire {2} · fermé {3} · station du {4}.").format(
            label, port, ui.tr("oui"), ui.tr("non"), at
        )
        for label, port in zip(labels, ("Port 11 · First", "Port 12 · Second", "Port 10 · Sale"), strict=True)
    ]
    for commodity, market, label, ask, stock, bid, demand in (
        ("Zsyntheticrare", 11, labels[0], "111", "32", "555", "70"),
        ("Asyntheticrare", 12, labels[1], "222", "47", "666", "80"),
    ):
        receipt = inputs["snapshots"][market]
        expected_details.extend(
            (
                commodity,
                ui.tr("{0} : {1} Cr/t · stock relevé {2} t · relevé du {3}.").format(label, ask, stock, at),
                ui.tr("{0} : {1} Cr/t · demande relevée {2} t · relevé du {3}.").format(labels[2], bid, demand, at),
                ui.ntr("Rareté relevée le {0} · {1} source.", "Rareté relevée le {0} · {1} sources.", 1).format(at, 1),
                ui.tr("Marché du relevé de rareté : {0}.").format(market),
                ui.tr("Référence de rareté : {0}.").format(receipt["snapshot_id"]),
                ui.tr("Empreinte de source de rareté : {0}").format(receipt["sha256"]),
            )
        )
    expected_ports = (
        ("buy", 2, 11, "First", "Port 11", "history_route_v2:0"),
        ("buy", 3, 12, "Second", "Port 12", "history_route_v2:1"),
        ("sell", 1, 10, "Sale", "Port 10", "history_route_v2:2"),
    )
    view = rare_circuit_present.present_history_route(packet, route)
    assert view.identity == ("history_route", 2, route)
    assert view.groups == expected_groups and view.details == tuple(expected_details)
    assert tuple((*asdict(port).values(), port.reference) for port in view.ports) == expected_ports
    assert packet == before


def test_waiting_and_unavailable_sources_keep_all_three_stops_without_inventing_actions():
    route = seed()
    waiting = rare_circuit_present.present_history_route({}, route)
    assert len(waiting.groups) == 5 and waiting.ports == ()
    assert waiting.groups[0] == (
        "Premier achat : Port inconnu · Système inconnu → deuxième achat : Port inconnu · "
        "Système inconnu → vente : Port inconnu · Système inconnu."
    )
    assert len(waiting.details) == 13
    draft = rare_ship_plan.unavailable_history_draft(
        route, reasons=("rare_role_assignment_unavailable",), source_kind="role"
    )
    view = rare_circuit_present.present_history_route({"history_draft": draft, "source_mode": "role"}, route)
    assert view.ports == () and "configuration future" in view.groups[3]
    assert "choix de session" not in view.groups[3]
    assert any("Aucune configuration rare reçue" in line for line in view.details)


@pytest.fixture
def native(owner, monkeypatch, request):
    global _APP
    i18n.install(getattr(request, "param", "fr"))
    engine, settings, requests = owner
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        fixture_three(conn)
        conn.execute(
            "UPDATE systems SET controlling_power=?,powerplay_state='Fortified' WHERE system_address=1",
            (settings.power,),
        )
        conn.execute("COMMIT")
        rows = add(
            conn,
            [
                ("LoadGame", {"ShipID": 1}),
                ("GameModeChange", {"GameMode": "MainGame"}),
                ("Loadout", outfit(capacity=20)),
                ("Location", {"StarSystem": "Sale", "SystemAddress": 1}),
                ("Cargo", {"Vessel": "Ship", "Count": 17, "Inventory": [{"Name": "gold", "Count": 17}]}),
            ],
        )
    finally:
        conn.close()
    engine.live.feed_rows(rows)
    engine._on_fleet_committed(rows)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    assert _APP.platformName() == "offscreen"
    panel = _Sheet(engine)
    panel.followed = (1, "Sale")
    panel.resize(944, 800)
    panel.show()
    _APP.processEvents()
    panel.controller.sync()
    automatic = panel.main.finish()
    assert automatic["plan"]["proposals"]
    actions = []
    panel.main.open_system = lambda *args, **kwargs: actions.append(("open", args, kwargs))
    panel.main._copy_name = lambda name: actions.append(("copy", name))
    try:
        yield panel, panel.controller, engine, actions, requests
    finally:
        panel.close()
        _APP.processEvents()
        panel.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _APP.processEvents()
        assert not shiboken6.isValid(panel)


@pytest.mark.parametrize("native", ["fr", "en"], indirect=True)
def test_six_native_actions_keep_the_three_port_identities_and_return_without_recalculation(native):
    panel, controller, _engine, actions, requests = native
    automatic = controller._shown
    before = rare_circuits._typed_fact_key(automatic.packet)
    before_requests = tuple(requests)
    route = seed()
    controller.prepare_history(route)
    revision = controller._history_revision
    result = panel.main.finish()
    assert result["history_draft"]["version"] == 2 and result["history_draft"]["seed"] == route.packet()
    assert [stop["index"] for stop in result["history_draft"]["stops"]] == [0, 1, 2]
    assert [line["origin_key"] for line in result["history_draft"]["lines"]] == [[2, 11], [3, 12]]
    controller.panel.fold.setChecked(True)
    _APP.processEvents()
    assert len(controller.panel.buttons) == 6
    for button in controller.panel.buttons:
        controller.panel.details_scroll.ensureWidgetVisible(button)
        _APP.processEvents()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert actions == [
        ("open", (2, "First"), {"facet": "markets", "allow_enrichment": False}),
        ("copy", "First"),
        ("open", (3, "Second"), {"facet": "markets", "allow_enrichment": False}),
        ("copy", "Second"),
        ("open", (1, "Sale"), {"facet": "markets", "allow_enrichment": False}),
        ("copy", "Sale"),
    ]
    assert tuple(requests) == before_requests
    old_button = controller.panel.buttons[0]
    controller.prepare_history(route)
    assert controller._history_revision == revision and panel.main.pending == []
    controller.discard_history(revision)
    assert controller._shown is automatic and rare_circuits._typed_fact_key(automatic.packet) == before
    assert panel.main.pending == []
    old_button.clicked.emit()
    assert len(actions) == 6


def test_pending_history_keeps_keyboard_reading_when_port_action_loses_admission(native):
    _sheet, controller, _engine, actions, _requests = native
    route = seed()
    controller.prepare_history(route)
    controller.main.finish()
    panel = controller.panel
    panel.fold.setChecked(True)
    _APP.processEvents()
    assert panel.buttons
    panel.buttons[0].setFocus(Qt.FocusReason.OtherFocusReason)
    assert panel.buttons[0].hasFocus()
    panel.restore((True, 10))
    remembered = panel.details_scroll.verticalScrollBar().value()
    panel.render_history(
        route,
        controller._history_shown.packet,
        revision=controller._history_revision,
        activation=panel.activation,
        state="pending",
    )
    _APP.processEvents()
    assert panel.details_scroll.hasFocus()
    assert panel.details_scroll.accessibleName() == panel.fold.text()
    assert all(not button.isEnabled() for button in panel.buttons)
    assert panel.details_scroll.verticalScrollBar().value() == remembered
    QTest.keyClick(panel.details_scroll, Qt.Key.Key_PageDown)
    assert panel._pending_scroll is None and actions == []


@pytest.mark.parametrize("reference", [None, "A", "history_route_v2:1", "history_route_v2:3"])
def test_reference_metadata_cannot_be_replaced_despite_equal_dataclass_fields(native, reference):
    panel, controller, _engine, actions, _requests = native
    controller.prepare_history(seed())
    panel.main.finish()
    proposal = controller.panel.proposals[0]
    port = proposal.ports[0]
    forged = rare_circuit_present.PortAction(**asdict(port), reference=reference)
    assert forged == port and forged in proposal.ports
    assert forged.reference != port.reference
    controller.activate(controller._history_activation, proposal.identity, forged, "copy")
    assert actions == []
    controller.activate(controller._history_activation, proposal.identity, port, "copy")
    assert actions == [("copy", "First")]


def test_boolean_identity_and_stale_replaced_draft_cannot_act(native):
    panel, controller, _engine, actions, _requests = native
    first = seed()
    controller.prepare_history(first)
    panel.main.finish()
    proposal = controller.panel.proposals[0]
    sale = proposal.ports[2]
    forged = rare_circuit_present.PortAction("sell", True, 10, "Sale", "Port 10", "history_route_v2:2")
    assert forged == sale
    controller.activate(controller._history_activation, proposal.identity, forged, "copy")
    assert actions == []
    token = controller._history_activation
    controller.prepare_history(replace(first, basket_id="second-source-basket"))
    controller.activate(token, proposal.identity, sale, "open")
    assert actions == []


@pytest.mark.parametrize("two_origins", [False, True])
def test_sheet_extracts_the_received_family_without_mutating_its_historical_ledger(two_origins):
    packet = derive(received_two_origins() if two_origins else received())["basket_observations"]
    before = deepcopy(packet)
    basket = packet["baskets"][0]
    panel = SimpleNamespace(
        _local_activity_data=[{"activity_key": "sell_rare_goods", "basket_observations": packet}],
        _local_basket_id=basket["basket_id"],
    )
    result = SystemSheet._history_route_seed(panel)
    assert result.admitted
    assert isinstance(
        result.seed, rare_circuits.HistoryTwoOriginRouteSeed if two_origins else rare_circuits.HistoryRouteSeed
    )
    assert packet == before


@pytest.mark.parametrize("change", ["missing_origin", "third_member", "unknown_purchase", "same_port"])
def test_other_shapes_keep_the_existing_v1_refusal_instead_of_trying_a_new_family(change, monkeypatch):
    packet = derive(received_two_origins())["basket_observations"]
    basket = packet["baskets"][0]
    if change == "missing_origin":
        basket["lines"][1]["origin_key"] = None
    elif change == "third_member":
        basket["lines"].append(deepcopy(basket["lines"][0]))
    elif change == "unknown_purchase":
        basket["purchase_event_ids"] = []
    else:
        basket["lines"][1]["origin_key"] = list(basket["lines"][0]["origin_key"])
    from emerit import rare_local

    membership = rare_local.history_route_membership(packet, basket["basket_id"])
    expected = rare_circuits.history_route_seed(basket, membership_admitted=membership.admitted)
    monkeypatch.setattr(
        rare_local, "history_two_origin_route_membership", lambda *_args: pytest.fail("Other family tried v2")
    )
    panel = SimpleNamespace(
        _local_activity_data=[{"activity_key": "sell_rare_goods", "basket_observations": packet}],
        _local_basket_id=basket["basket_id"],
    )
    assert SystemSheet._history_route_seed(panel) == expected
