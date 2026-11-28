# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Rare-loop admission and native actions use only synthetic received values."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from emerit import activity_scenario_present, i18n, rare_circuit_present, rare_ship_plan
from emerit.app.rare_circuit_qt import CACHE_LIMIT, RareCircuitController
from tests.test_rare_circuits import ASK, BID, CONTEXT, plan

_APP = None


def packet(request, stamp, address=1, *, context=CONTEXT, ask=ASK, bid=BID):
    value = plan(context=context, ask=ask, bid=bid).packet()
    value["base"]["system_address"] = address
    return {
        "address": address,
        "request": request,
        "context_stamp": stamp,
        "computed_at": "2026-09-14T18:00:00Z",
        "plan": {"proposals": [{"circuit": value}]},
        "fleet": {},
        "database_identity": (1, 2),
        "database_generation": 0,
    }


class Engine:
    rare_circuit_context_stamp = ("session", 0)
    estimate_ship_stamp = (None,)

    def __init__(self):
        self.calls = []
        self.ship = CONTEXT
        self.address = 1
        self.fail = False

    def activity_snapshot(self):
        return SimpleNamespace(context=SimpleNamespace(address=self.address))

    def rare_circuit_plan(self, address, *, request, context_stamp, cancelled=None):
        self.calls.append((address, request, context_stamp))
        if self.fail:
            raise ValueError("Synthetic refused source")
        return packet(request, context_stamp, address, context=self.ship)


class Main:
    def __init__(self):
        self.pending = []
        self.opens = []
        self.copies = []

    def _request_view(self, name, compute, receive):
        self.pending.append((name, compute, receive))

    def open_system(self, address, name, **kwargs):
        self.opens.append((address, name, kwargs))

    def _copy_name(self, name):
        self.copies.append(name)

    def finish(self, index=0):
        _name, compute, receive = self.pending.pop(index)
        result = compute()
        receive(result)
        return result


class Sheet(QWidget):
    def __init__(self):
        super().__init__()
        self.main, self.engine = Main(), Engine()
        self.follow_current = False
        self.followed = (1, "Target")
        self._document_navigation = 1
        self._facet = "todo"
        self.fleet_received = []
        self.fleet_selector = SimpleNamespace(receive=lambda *a, **k: self.fleet_received.append((a, k)))
        self.controller = RareCircuitController(self)
        self.column = QVBoxLayout(self)
        self.column.addWidget(self.controller.panel)

    def facet(self):
        return self._facet

    def _physical_target(self):
        return self.followed

    def _view(self, name):
        return "fixture:" + name


@pytest.fixture
def native(monkeypatch):
    global _APP
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_QPA_FONTDIR", "C:/Windows/Fonts")
    _APP = QApplication.instance() or QApplication([])
    _APP.setFont(QFont("Segoe UI", 9))
    assert _APP.platformName() == "offscreen"
    i18n.install("fr")
    sheet = Sheet()
    sheet.resize(900, 800)
    sheet.show()
    _APP.processEvents()
    yield sheet, sheet.controller, sheet.main, sheet.engine
    sheet.close()
    sheet.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()
    assert not shiboken6.isValid(sheet)


def test_received_five_groups_keep_two_loads_two_approaches_and_structured_actions(native):
    sheet, controller, main, engine = native
    controller.sync()
    assert len(main.pending) == 1 and engine.calls == []
    main.finish()
    assert len(engine.calls) == 1 and len(controller.panel.proposals) == 1
    assert len([label for label in controller.panel.groups if not label.isHidden()]) == 5
    groups = " ".join(label.text() for label in controller.panel.groups)
    assert "B → A → B" in groups and "Synthetic ship" in groups and "3 t" in groups
    assert "17 t" in groups and "1\u202f200 Cr" in groups and "net" in groups
    controller.panel.fold.setFocus()
    QTest.keyClick(controller.panel.fold, Qt.Key.Key_Space)
    assert controller.panel.fold.isChecked() and controller.panel._details_built
    details = " ".join(controller.panel.proposals[0].details)
    assert "charge : 17 t" in details and "charge : 20 t" in details
    assert "30,0 s.l." in details and "800,0 s.l." in details
    assert "Référence de rareté : 3." in details and "synthetic-sha" in details
    for button in controller.panel.buttons:
        button.click()
    assert main.opens == [
        (2, "Origin", {"facet": "markets", "allow_enrichment": False}),
        (1, "Target", {"facet": "markets", "allow_enrichment": False}),
    ]
    assert main.copies == ["Origin", "Target"]
    assert all("port" not in button.text().lower() for button in controller.panel.buttons)
    assert sheet.fleet_received


def test_warm_facet_return_and_native_fold_schedule_no_work_and_keep_reading(native):
    sheet, controller, main, engine = native
    controller.sync()
    main.finish()
    controller.panel.fold.setChecked(True)
    _APP.processEvents()
    controller.panel.details_scroll.verticalScrollBar().setValue(40)
    before = controller.panel.reading()
    assert before[0]
    for _ in range(5):
        sheet._facet = "markets"
        controller.sync()
        sheet._facet = "todo"
        controller.sync()
    assert len(engine.calls) == 1 and main.pending == []
    assert controller.panel.reading() == before


def test_changed_ship_pending_and_failure_keep_the_previous_ship_and_prices(native, monkeypatch):
    from emerit.app import rare_circuit_qt

    now = [100.0]
    monkeypatch.setattr(rare_circuit_qt, "monotonic", lambda: now[0])
    _sheet, controller, main, engine = native
    controller.sync()
    main.finish()
    old = deepcopy(controller._shown.packet)
    controller.panel.fold.setChecked(True)
    old_button = controller.panel.buttons[0]
    engine.ship = replace(
        CONTEXT,
        ship_name="Other future ship",
        scenario="empty_hold_plan",
        retained_cargo=0,
        usable_space=20,
        cargo_at=None,
    )
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    assert "Ancien résultat" in controller.panel.notice.text()
    assert controller._shown.packet == old
    assert "Synthetic ship" in controller.panel.groups[4].text()
    assert "Other future ship" not in " ".join(label.text() for label in controller.panel.groups)
    old_button.click()
    assert main.opens == []
    assert controller.panel.buttons and all(not button.isEnabled() for button in controller.panel.buttons)
    for button in controller.panel.buttons:
        button.click()
    assert main.opens == [] and main.copies == []
    engine.fail = True
    main.finish()
    assert "actualisation impossible" in controller.panel.notice.text()
    assert controller._shown.packet == old and len(engine.calls) == 2
    assert controller.panel.buttons and all(not button.isEnabled() for button in controller.panel.buttons)
    for button in controller.panel.buttons:
        button.click()
    assert main.opens == [] and main.copies == []
    controller.sync()
    assert main.pending == []
    engine.fail = False
    engine.rare_circuit_context_stamp = ("session", 2)
    now[0] += rare_circuit_qt.FAILURE_RETRY_SECONDS
    controller.sync()
    main.finish()
    assert "Other future ship" in controller.panel.groups[4].text()
    assert "scénario futur de soute vide" in controller.panel.groups[4].text()
    assert controller.panel.buttons and all(button.isEnabled() for button in controller.panel.buttons)


def test_other_base_and_aba_revoke_old_replies_and_callbacks(native):
    sheet, controller, main, engine = native
    controller.sync()
    main.finish()
    controller.panel.fold.setChecked(True)
    old_button = controller.panel.buttons[0]
    sheet.followed = (3, "Other base")
    sheet._document_navigation += 1
    controller.sync()
    assert controller._shown is None and controller.panel.proposals == ()
    _name, compute_b, receive_b = main.pending.pop()
    result_b = compute_b()
    sheet.followed = (1, "Target")
    sheet._document_navigation += 1
    controller.sync()
    assert controller._shown.packet["address"] == 1
    assert main.pending == []
    receive_b(result_b)
    old_button.click()
    assert controller._shown.packet["address"] == 1 and main.opens == []
    assert len(engine.calls) == 2


def test_relevant_source_change_between_worker_and_admission_refuses_without_io(native, monkeypatch):
    sheet, controller, main, engine = native
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    engine.rare_circuit_context_stamp = ("session", "new distant-origin quote")
    monkeypatch.setattr(sheet, "_physical_target", lambda: pytest.fail("admission must not resolve or read target"))
    receive(result)
    assert controller._shown is None and controller._cache == {}


def test_coalesced_view_late_result_cannot_fail_or_consume_the_new_request(native):
    _sheet, controller, main, engine = native
    controller.sync()
    _name, old_compute, _old_receive = main.pending.pop()
    old_result = old_compute()
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    _name, new_compute, new_receive = main.pending.pop()
    new_receive(old_result)
    assert controller._pending is not None and controller._failed is None
    new_receive(new_compute())
    assert controller._shown.packet["context_stamp"] == engine.rare_circuit_context_stamp


def test_hidden_sheet_defers_work_and_late_current_position_is_not_admitted(native):
    sheet, controller, main, engine = native
    sheet.hide()
    controller.sync()
    assert main.pending == [] and engine.calls == []
    sheet.follow_current = True
    sheet.show()
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    engine.address = 99
    receive(result)
    assert controller._shown is None


def test_same_named_ports_keep_distinct_ids_and_only_displayed_alternative_can_act(native):
    _sheet, controller, main, _engine = native
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    original = result["plan"]["proposals"][0]
    alternative = deepcopy(original)
    for proposal in (original, alternative):
        proposal["circuit"]["buy_port"]["station_name"] = "Same port name"
        proposal["circuit"]["base"]["station_name"] = "Same port name"
    alternative["circuit"]["buy_port"]["market_id"] = 999
    result["plan"]["proposals"].append(alternative)
    receive(result)
    controller.panel.fold.setChecked(True)
    first = controller.panel.proposals[0]
    second = controller.panel.proposals[1]
    assert first.identity != second.identity
    assert first.ports[0].market_id == 11 and second.ports[0].market_id == 999
    button = controller.panel.buttons[0]
    controller.panel._choose(1)
    button.click()
    assert main.opens == []
    controller.panel.buttons[0].click()
    assert main.opens == [(2, "Origin", {"facet": "markets", "allow_enrichment": False})]


def test_cache_is_bounded_and_sold_or_missing_facts_are_not_invented(native):
    sheet, controller, main, _engine = native
    for address in range(1, CACHE_LIMIT + 4):
        sheet.followed = (address, "Synthetic base")
        sheet._document_navigation += 1
        controller.sync()
        main.finish()
    assert len(controller._cache) == CACHE_LIMIT
    assert all(key[0] >= 4 for key in controller._cache)


def test_presentation_keeps_unknown_zero_loss_and_unqualified_current_separate():
    i18n.install("fr")
    unknown = plan(context=replace(CONTEXT, retained_cargo=None, usable_space=None, scenario="unknown_current_hold"))
    zero = plan(ask=replace(ASK, quantity=0))
    loss = plan(bid=replace(BID, price=0))
    before = unknown.packet()
    a = rare_circuit_present.present({"circuit": before})
    b = rare_circuit_present.present({"circuit": zero.packet()})
    c = rare_circuit_present.present({"circuit": loss.packet()})
    assert before == unknown.packet()
    assert "lot prévu : inconnu t" in a.groups[0]
    assert "Chargement actuel inconnu" in a.groups[4]
    assert "lot prévu : 0 t" in b.groups[0] and "impossible" in b.groups[0]
    assert "-300 Cr" in c.groups[0] and "net" in c.groups[0]


def test_noncurrent_native_planning_context_remains_a_future_assumption_and_jump_plurals_are_native():
    from tests.test_rare_ship_plan import selected

    i18n.install("fr")
    context = rare_ship_plan.planning_context(selected(is_current=False))
    assert context.scenario == "empty_hold_assumption" and context.cargo_at is None
    native = plan(context=context).packet()
    native["legs"][0]["minimum_standard_jumps"] = 1
    presented = rare_circuit_present.present({"circuit": native})
    assert "scénario futur de soute vide" in presented.groups[4]
    assert "Chargement reçu" not in presented.groups[4]
    assert "minimum géométrique : 1 saut." in presented.details[6]
    assert "1 sauts" not in " ".join(presented.details)


def test_explicit_delegation_keeps_legacy_summary_canonical_and_has_no_duplicate_plan():
    i18n.install("fr")
    evaluation = {
        "activity_key": "sell_rare_goods",
        "conditions": {"status": "verify", "reason_codes": [], "rare_eligibility": "eligible"},
        "automatic": {"plan": {"proposals": [{"profit_credits": 1200}]}, "capacity": 20},
    }
    legacy = activity_scenario_present.summary(evaluation)
    delegated = activity_scenario_present.summary({**evaluation, "rare_plan_owner": "native_circuit"})
    assert "1\u202f200" in legacy[0] and "Capacité" in legacy[2]
    assert delegated[0] == "Circuit détaillé plus bas"
    assert all("Capacité" not in part and "1\u202f200" not in part for part in delegated)
    assert activity_scenario_present.summary(evaluation) == legacy


def test_delegation_preserves_qualified_personal_rate_and_its_native_dated_lot():
    from emerit import local_activity_present

    evaluation = {
        "activity_key": "sell_rare_goods",
        "rare_plan_owner": "native_circuit",
        "conditions": {"status": "verify", "reason_codes": [], "rare_eligibility": "eligible"},
        "automatic": {"merits_per_hour": 420, "equipment_at": "2026-09-14T18:00:00Z"},
    }
    native = {
        "activity_key": "sell_rare_goods",
        "eligibility": {"status": "conditional", "effect_eligibility": "eligible"},
        "proposal": {"group_id": "received", "merits_per_hour": 420},
        "groups": [
            {
                "group_id": "received",
                "commodity": "syntheticrare",
                "last_at": "2026-09-14T18:00:00Z",
                "quantity": 3,
                "observed_merits_per_hour": 400,
                "observed_merits_per_lot": 70,
                "lot_count": 2,
                "cycle_count": 1,
                "complete_seconds": 600,
            }
        ],
    }
    combat = {"activity_key": "powerplay_cz"}
    summary = activity_scenario_present.summary(evaluation)
    assert "420 mérites/h" in summary[0] and "conditionnel" in summary[0]
    row = local_activity_present.rows([native, combat], evaluations=[evaluation])[0]
    assert "420 mérites/h" in row[1]
    assert "Lot observé : 3 t" in row[3] and "2026" in row[3]
    details = local_activity_present.details([native, combat])
    from emerit import sheet as documents

    text = documents.render_text(documents.Document("Fixture", "", [], sections=details))
    assert "vente à vente" in text


@pytest.mark.parametrize(
    "status,reasons,coverage,expected,forbidden",
    [
        (
            "unknown",
            ["no_admitted_local_rare_offer"],
            {"origins": 0, "buyers": 3},
            "Aucun circuit détaillé",
            "indisponible",
        ),
        (
            "unknown",
            ["no_admitted_local_rare_offer"],
            {"origins": 2, "buyers": 3, "stock_zero_count": 2},
            "Aucun circuit détaillé",
            "indisponible",
        ),
        (
            "unknown",
            ["local_market_read_unavailable"],
            {"complete": False},
            "Lecture des marchés locaux indisponible",
            "Aucun circuit détaillé",
        ),
        ("unknown", [], {}, "Données insuffisantes", "indisponible"),
        ("unavailable", ["no_cargo_capacity"], {}, "Soute reçue nulle", "équipement sélectionné indisponible"),
        (
            "unavailable",
            ["selected_equipment_unavailable"],
            {},
            "équipement sélectionné indisponible",
            "Soute reçue nulle",
        ),
        ("unavailable", ["selected_dataset_changed"], {}, "source de flotte a changé", "Soute reçue nulle"),
        ("ineligible", ["rare_activity_ineligible"], {}, "Activité incompatible", "Lecture des marchés"),
    ],
)
def test_empty_received_causes_have_counted_coverage_without_fake_legs(
    native, status, reasons, coverage, expected, forbidden
):
    _sheet, controller, main, _engine = native
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    result["plan"] = {"status": status, "reasons": reasons, "coverage": coverage, "proposals": []}
    receive(result)
    panel = controller.panel
    assert expected in panel.groups[0].text() and forbidden not in panel.groups[0].text()
    assert not panel.fold.isHidden() and "tronçons" not in panel.fold.text()
    assert str(len(panel._coverage)) in panel.fold.text()
    panel.fold.setFocus()
    QTest.keyClick(panel.fold, Qt.Key.Key_Space)
    assert panel.fold.isChecked() and panel.details_scroll.isVisible()
    assert panel.buttons == [] and panel.choice_buttons == []
    text = " ".join(panel._coverage)
    if "origins" not in coverage and "buyers" not in coverage:
        assert "Parcours des marchés non établi" in text
        assert "stock nul 0" not in text and "cotes d'achat : 0" not in text
    else:
        assert "pas des ports uniques" in text
    assert main.pending == []


def test_partial_coverage_and_rarity_refusal_are_visible_beside_successful_proposals(native):
    _sheet, controller, main, _engine = native
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    result["plan"].update(
        reasons=["snapshot_menu_limit", "latest_quote_conflict"],
        coverage={
            "complete": False,
            "origins": 7,
            "buyers": 8,
            "stock_unknown_count": 2,
            "rarity_refused_count": 4,
            "proposal_count": 9,
        },
    )
    receive(result)
    panel = controller.panel
    panel.fold.setChecked(True)
    text = " ".join(panel._coverage)
    assert "Couverture locale partielle" in text and "limite de relevés de rareté" in text
    assert "Refus de qualification de rareté : 4" in text and "stock inconnu 2" in text
    assert "Propositions calculées : 9 · propositions consultables : 1" in text
    assert "se contredisent" in text and "pas des ports uniques" in text
    assert str(len(panel.proposals[0].details) + len(panel._coverage)) in panel.fold.text()


def test_same_packet_keeps_alternative_focus_and_scroll_across_pending_error_and_cache_activation(native):
    sheet, controller, main, engine = native
    controller.sync()
    _name, compute, receive = main.pending.pop()
    result = compute()
    other = deepcopy(result["plan"]["proposals"][0])
    other["circuit"]["base"]["market_id"] = 999
    result["plan"]["proposals"].append(other)
    receive(result)
    panel = controller.panel
    panel.fold.setChecked(True)
    _APP.processEvents()
    choice = panel.choice_buttons[1]
    sheet.activateWindow()
    _APP.processEvents()
    choice.setFocus()
    assert choice.hasFocus()
    QTest.keyClick(choice, Qt.Key.Key_Space)
    _APP.processEvents()
    assert panel._proposal_index == 1 and choice.hasFocus(), (
        QApplication.focusWidget(),
        choice.isVisible(),
        choice.isEnabled(),
        panel.choice_buttons[1] is choice,
    )
    assert panel.choice_buttons[1] is choice
    panel.details_scroll.verticalScrollBar().setValue(45)
    before = panel.reading()
    old_action = panel.buttons[0]
    packet_before = controller._shown.packet
    sheet._document_navigation += 1
    controller.sync()
    _APP.processEvents()
    assert panel._proposal_index == 1 and panel.reading() == before and panel.choice_buttons[1] is choice
    assert controller._shown.packet is packet_before and main.pending == []
    old_action.click()
    assert main.opens == []
    engine.rare_circuit_context_stamp = ("session", "new source")
    controller.sync()
    _APP.processEvents()
    assert "Ancien résultat" in panel.notice.text()
    assert panel._proposal_index == 1 and panel.reading() == before and panel.choice_buttons[1] is choice
    engine.fail = True
    main.finish()
    _APP.processEvents()
    assert "actualisation impossible" in panel.notice.text()
    assert panel._proposal_index == 1 and panel.reading() == before
    assert panel.choice_buttons[1] is choice and choice.hasFocus()
    panel.buttons[1].click()
    assert main.copies == [] and not panel.buttons[1].isEnabled()


def test_source_change_before_sync_cannot_act_as_if_the_old_packet_were_current(native):
    _sheet, controller, main, engine = native
    controller.sync()
    main.finish()
    controller.panel.fold.setChecked(True)
    button = controller.panel.buttons[0]
    engine.rare_circuit_context_stamp = ("session", "changed before notification")
    button.click()
    assert main.opens == []
    controller.sync()
    assert "Ancien résultat" in controller.panel.notice.text()
    controller.panel.buttons[0].click()
    assert main.opens == [] and not controller.panel.buttons[0].isEnabled()
    main.finish()
    controller.panel.buttons[0].click()
    assert main.opens == [(2, "Origin", {"facet": "markets", "allow_enrichment": False})]


@pytest.mark.parametrize("scenario", ["stock_zero", "no_rare_origin", "no_cargo_capacity"])
def test_empty_presentation_uses_real_reader_reasons_and_preserves_early_return_coverage(conn, scenario):
    from tests.test_rare_ship_plan import fixture, run, selected

    i18n.install("fr")
    fixture(conn, stock=0 if scenario == "stock_zero" else 30, rare=scenario != "no_rare_origin")
    result = run(conn, selected(capacity=0) if scenario == "no_cargo_capacity" else selected())
    assert result["proposals"] == []
    summary = rare_circuit_present.empty_summary(result)
    coverage = " ".join(rare_circuit_present.coverage_lines(result, returned=0))
    if scenario == "no_cargo_capacity":
        assert "Soute reçue nulle" in summary
        assert "Parcours des marchés non établi" in coverage and "stock nul 0" not in coverage
    else:
        assert result["status"] == "unknown" and "no_admitted_local_rare_offer" in result["reasons"]
        assert "Aucun circuit détaillé" in summary and "indisponible" not in summary
        if scenario == "stock_zero":
            assert "stock nul 1" in coverage
        else:
            assert result["coverage"]["origins"] == 0 and "cotes d'achat : 0" in coverage


def test_first_glance_keeps_decision_effort_and_source_with_full_dated_facts_in_details():
    from emerit.combat_present import _stamp
    from tests.test_rare_circuits import BUY

    i18n.install("fr")
    circuit = plan(buy=replace(BUY, closed=True)).packet()
    before = deepcopy(circuit)
    received = rare_circuit_present.present({"circuit": circuit})
    assert circuit == before
    assert len(received.groups) == 5
    assert "impossible" in received.groups[0] and "1\u202f200 Cr, non net" in received.groups[0]
    assert "lot prévu : 3 t" in received.groups[0]
    assert "B → A → B" in received.groups[1] and "base B" in received.groups[1]
    assert "Origin port · Origin" in received.groups[1] and "Sale port · Target" in received.groups[1]
    assert "240,0 AL géométriques" in received.groups[2]
    assert "minimum géométrique : 6 sauts" in received.groups[2] and "durée inconnue" in received.groups[2]
    assert "Charge conservée : 17 t" in received.groups[3] and "stock daté, non garanti" in received.groups[3]
    assert "Synthetic ship" in received.groups[4] and "port incompatible" in received.groups[4]
    assert "accès à confirmer" not in received.groups[4], "A known blocker precedes a weaker unknown"
    detail = " ".join(received.details)
    assert _stamp(CONTEXT.equipment_at) in detail and _stamp(CONTEXT.cargo_at) in detail
    assert "Chargement relevé le" in detail and "allocation, disponibilité et répétition non garanties" in detail
    assert "Portée chargée, trajet, carburant et durée complète inconnus" in detail
    assert "mérites et mérites/h inconnus" in detail and "Rejoindre la base depuis ailleurs n'est pas inclus" in detail
    assert "L'accès aux deux ports reste à confirmer" in detail
