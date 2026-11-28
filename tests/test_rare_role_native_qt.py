# SPDX-License-Identifier: GPL-3.0-or-later
"""The optional future source never impersonates current cargo or a received role."""

from copy import deepcopy
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from emerit import activity_scenario_present, rare_circuit_present, rare_circuits
from emerit.app import rare_circuit_qt
from tests.test_rare_circuit_native_qt import Engine, packet
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_circuits import ASK, BID, CONTEXT, plan


def future_context(*, capacity=200, reserves=20, mode="custom"):
    proof = rare_circuits.BudgetEvidence
    budget = rare_circuits.FutureCargoBudget(
        proof(capacity, "user", "t", "2026-09-13T10:00:00Z", "declared-capacity"),
        proof(reserves, "legacy", "t", "2026-09-12T11:00:00Z", "preserved-reserves"),
        "long_range_cargo",
        mode,
        "synthetic-role-fingerprint",
        (("model", proof("python", "observed", at="2026-09-11T12:00:00Z", source="own-model")),),
    )
    return replace(
        CONTEXT,
        source_kind="role",
        scenario="future_configuration_budget",
        selection_key=None,
        loadout_ref=(),
        ship_name=None,
        ship_model=None,
        equipment_at=None,
        cargo_at=None,
        nominal_capacity=capacity,
        usable_space=None,
        retained_cargo=None,
        future_budget=budget,
    )


class SourceEngine(Engine):
    """A controllable received/pending role book with opaque admission epochs."""

    def __init__(self):
        super().__init__()
        self.mode = "session"
        self.epoch = 0
        self.revision = 0
        self.role_pending = False
        self.refusal = None
        self.future = future_context()
        self.tear = False

    @property
    def rare_plan_source(self):
        return self.mode

    @property
    def rare_circuit_semantic_key(self):
        if self.tear:
            self.epoch += 1
        if self.mode == "role" and self.role_pending:
            return None
        return (self.mode, self.revision)

    @property
    def rare_circuit_context_stamp(self):
        return ("opaque-admission", self.epoch, self.role_pending, self.mode)

    def select_rare_plan_source(self, mode):
        if mode != self.mode:
            self.epoch += 1
            self.mode = mode

    def rare_circuit_plan(self, address, *, request, context_stamp, cancelled=None):
        self.calls.append((address, request, context_stamp))
        if self.fail:
            raise ValueError("Synthetic source failure")
        result = packet(request, context_stamp, address, context=self.future if self.mode == "role" else self.ship)
        result.update(semantic_key=self.rare_circuit_semantic_key, source_mode=self.mode)
        if self.mode == "role":
            # Two real proposals exercise alternative state independently from admission.
            alternative = deepcopy(result["plan"]["proposals"][0])
            alternative["circuit"]["buy_port"]["station_name"] = "Alternative future port"
            result["plan"]["proposals"].append(alternative)
        if self.refusal:
            result["plan"] = {"proposals": [], "status": "unavailable", "reasons": (self.refusal,)}
        return result


@pytest.fixture
def source_native(native):
    sheet, controller, main, _engine = native
    engine = SourceEngine()
    sheet.engine = controller.engine = engine
    return sheet, controller, main, engine


def _settle():
    QApplication.instance().processEvents()


def test_source_menu_defaults_to_session_and_configure_uses_the_shared_editor(source_native):
    _sheet, controller, main, engine = source_native
    panel = controller.panel
    assert [panel.source_box.itemData(i) for i in range(panel.source_box.count())] == ["session", "role"]
    assert panel.source_box.currentData() == engine.rare_plan_source == "session"
    assert panel.source_label.buddy() is panel.source_box and panel.source_box.accessibleName()
    opened = []
    main.open_profile_editor = lambda **kwargs: opened.append(kwargs)
    panel.configure_button.setFocus()
    QTest.keyClick(panel.configure_button, Qt.Key.Key_Space)
    assert opened == [{"anchor": panel.configure_button, "roles": True}]
    assert main.pending == [] and engine.calls == []
    panel.source_box.setFocus()
    QTest.keyClick(panel.source_box, Qt.Key.Key_End)
    assert engine.rare_plan_source == "role" and len(main.pending) == 1
    assert panel.source_box.hasFocus()


def test_future_budget_is_not_current_free_space_or_a_retained_load(source_native):
    sheet, controller, main, engine = source_native
    engine.select_rare_plan_source("role")
    controller.sync()
    result = main.finish()
    value = result["plan"]["proposals"][0]["circuit"]
    assert value["quantity"] == 30 and value["limits"]["future_purchase_budget"] == 180
    assert value["limits"]["free_space"] is None and value["closing_load"] is None
    assert all(leg["cargo_load"] is None for leg in value["legs"])
    groups = controller.panel.groups
    assert "lot prévu : 30 t" in groups[0].text()
    assert "Avant achat : au plus 20 t d'autres marchandises" in groups[0].text()
    assert "180 t" in groups[3].text() and "actuelles inconnues" in groups[3].text()
    assert "Configuration du résultat" in groups[4].text() and "scénario futur" in groups[4].text()
    assert "Synthetic ship" not in " ".join(label.text() for label in groups)
    details = " ".join(controller.panel.proposals[0].details)
    assert "R à l'aller" in details and "R + lot au retour" in details
    assert "declared-capacity" in details and "preserved-reserves" in details and "own-model" in details
    assert "13/09/2026" in details and "12/09/2026" in details and "11/09/2026" in details
    assert "charge : 20 t" not in details and "charge : 50 t" not in details
    # A role packet cannot clear or replace the combat selector's received fleet.
    assert not any(args and isinstance(args[0], dict) for args, _kwargs in sheet.fleet_received)


@pytest.mark.parametrize("reserves,lot,budget", [(0, 30, 200), (None, None, None), (201, None, None)])
def test_future_zero_unknown_and_invalid_reserves_keep_distinct_received_meanings(reserves, lot, budget):
    result = plan(context=future_context(reserves=reserves))
    view = rare_circuit_present.present({"circuit": result.packet()})
    assert result.quantity == lot and result.limits.future_purchase_budget == budget
    assert result.closing_load is None and all(leg.cargo_load is None for leg in result.legs)
    if reserves == 0:
        assert "au plus 0 t" in view.groups[0] and "200 t" in view.groups[3]
    elif reserves is None:
        assert "Préparation avant achat inconnue" in view.groups[0]
    else:
        assert result.status == "impossible" and "budget futur refusé" in view.groups[4]


@pytest.mark.parametrize("price,expected", [(100, "0 Cr"), (0, "-3\u202f000 Cr"), (None, "inconnu Cr")])
def test_future_commercial_zero_loss_and_unknown_do_not_acquire_a_net_or_merit_rate(price, expected):
    result = plan(context=future_context(), ask=ASK, bid=replace(BID, price=price))
    view = rare_circuit_present.present({"circuit": result.packet()})
    assert expected in view.groups[0] and "non net" in view.groups[0]
    assert result.merits_per_hour is None and result.commercial.net_profit_credits is None


def test_pending_is_admitted_before_semantic_cache_and_equivalent_reception_keeps_reading(source_native):
    _sheet, controller, main, engine = source_native
    engine.select_rare_plan_source("role")
    controller.sync()
    main.finish()
    reading = controller._shown
    controller.panel.fold.setChecked(True)
    controller.panel._choose(1)
    _settle()
    controller.panel.details_scroll.verticalScrollBar().setValue(35)
    before = controller.panel.reading()
    old_button = controller.panel.buttons[0]
    engine.role_pending = True
    engine.epoch += 1
    controller.sync()
    assert controller._shown is reading and "non actualisé" in controller.panel.notice.text()
    assert controller.panel._proposal_index == 1 and controller.panel.reading() == before
    assert main.pending == [] and len(engine.calls) == 1
    old_button.click()
    assert main.opens == []
    engine.role_pending = False
    engine.epoch += 1
    controller.sync()
    assert controller._shown is reading and "Calcul du" in controller.panel.notice.text()
    assert controller.panel._proposal_index == 1 and controller.panel.reading() == before
    assert main.pending == [] and len(engine.calls) == 1
    assert controller.panel.choice_buttons[1].isChecked()


def test_source_aba_rejects_late_worker_and_keeps_own_packet_provenance(source_native):
    _sheet, controller, main, engine = source_native
    controller.sync()
    main.finish()
    session = controller._shown
    engine.select_rare_plan_source("role")
    controller.sync()
    _name, compute, receive = main.pending.pop()
    role_result = compute()
    assert "Synthetic ship" in controller.panel.groups[4].text()
    engine.select_rare_plan_source("session")
    controller.sync()
    assert controller._shown is session and main.pending == []
    engine.select_rare_plan_source("role")
    controller.sync()
    receive(role_result)
    assert controller._shown is session and len(main.pending) == 1
    main.finish()
    assert "Configuration du résultat" in controller.panel.groups[4].text()
    assert len(engine.calls) == 3


def test_refused_role_never_silently_falls_back_and_failure_keeps_dated_future_packet(source_native, monkeypatch):
    _sheet, controller, main, engine = source_native
    now = [100.0]
    monkeypatch.setattr(rare_circuit_qt, "monotonic", lambda: now[0])
    engine.select_rare_plan_source("role")
    controller.sync()
    main.finish()
    previous = controller._shown
    engine.revision += 1
    engine.epoch += 1
    engine.fail = True
    controller.sync()
    main.finish()
    assert controller._shown is previous and "actualisation impossible" in controller.panel.notice.text()
    assert "Configuration du résultat" in controller.panel.groups[4].text()
    failed_semantic = engine.rare_circuit_semantic_key
    engine.fail = False
    engine.refusal = "role_document_unavailable"
    engine.revision += 1
    engine.epoch += 1
    assert engine.rare_circuit_semantic_key != failed_semantic
    controller.sync()
    assert main.pending == [] and controller._shown is previous
    assert "actualisation impossible" in controller.panel.notice.text()
    now[0] += rare_circuit_qt.FAILURE_RETRY_SECONDS
    controller.sync()
    assert len(main.pending) == 1
    main.finish()
    assert engine.rare_plan_source == "role" and not controller.panel.proposals
    assert "aucun choix de session n'est substitué" in controller.panel.groups[0].text()
    assert controller.panel.fold.isVisible()
    assert all(kwargs.get("rare_source") == "role" for _args, kwargs in controller.sheet.fleet_received)


def test_incoherent_ram_capture_defers_without_a_worker_or_a_timer(source_native):
    _sheet, controller, main, engine = source_native
    engine.tear = True
    controller.sync()
    assert main.pending == [] and engine.calls == [] and controller._capture is None
    engine.tear = False
    controller.sync()
    assert len(main.pending) == 1
    main.finish()
    assert len(engine.calls) == 1


def test_role_semantics_ignore_foreign_session_ship_but_changed_rare_assignment_recalculates(source_native):
    _sheet, controller, main, engine = source_native
    engine.select_rare_plan_source("role")
    controller.sync()
    main.finish()
    previous = controller._shown
    engine.ship = replace(CONTEXT, ship_name="Foreign combat ship", retained_cargo=19, usable_space=1)
    engine.epoch += 1
    controller.sync()
    assert main.pending == [] and controller._shown is previous
    engine.revision += 1
    engine.epoch += 1
    controller.sync()
    assert len(main.pending) == 1
    main.finish()
    assert len(engine.calls) == 2 and controller._shown is not previous


def test_native_historical_reference_keeps_its_own_ship_period_and_explicit_unknowns():
    automatic = {
        "merits_per_hour": 123,
        "ship_name": "Foreign current nickname",
        "equipment_at": "2099-01-01T00:00:00Z",
        "personal_reference": {
            "group_id": "own-group",
            "ship": "python",
            "ship_id": 77,
            "first_at": "2026-09-10T09:00:00Z",
            "last_at": "2026-09-10T10:00:00Z",
            "quantity": 48,
        },
    }
    item = {
        "activity_key": "sell_rare_goods",
        "rare_plan_owner": "native_circuit",
        "conditions": {"rare_eligibility": "eligible"},
        "automatic": automatic,
    }
    figure, source, _decision = activity_scenario_present.summary(item)
    assert "123" in figure and "Python" in source and "48 t" in source
    assert "10/09/2026 09:00:00 UTC" in source and "10/09/2026 10:00:00 UTC" in source
    assert all(value not in source for value in ("77", "Foreign", "2099"))
    automatic["personal_reference"] = {"ship_id": 77}
    _figure, source, _decision = activity_scenario_present.summary(item)
    assert "vaisseau inconnu" in source and source.count("date inconnue") == 1 and "→" not in source
    assert all(value not in source for value in ("77", "Foreign", "2099"))
