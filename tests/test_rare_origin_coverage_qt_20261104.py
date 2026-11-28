# SPDX-License-Identifier: GPL-3.0-or-later
"""Visible rare-loop coverage uses only synthetic received plans."""

from copy import deepcopy

import pytest
from PySide6.QtWidgets import QApplication

from emerit import i18n
from tests.test_rare_circuit_native_qt import native as native
from tests.test_rare_circuit_native_qt import packet

NOTE = {
    "fr": "couverture locale partielle.",
    "en": "partial local coverage.",
}
BUYER_LIMIT = {
    "fr": "Vente : contrôle de rareté incomplet (limite de lecture).",
    "en": "Sale: rarity check incomplete (read limit).",
}
OLD_PARTIAL = {
    "fr": "Sa couverture locale est partielle.",
    "en": "Its local coverage is partial.",
}
EMPTY = {
    "fr": "Aucun circuit détaillé trouvé dans les données locales examinées pour ce vaisseau et cette base.",
    "en": "No detailed circuit was found in the local data examined for this ship and sale location.",
}


@pytest.fixture(autouse=True)
def restore_interface_language():
    previous = i18n.capture_interface()
    try:
        yield
    finally:
        i18n.restore_interface(previous)


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("has_proposal", [False, True])
def test_received_scanned_plan_discloses_partial_scope_even_when_folded(native, language, has_proposal):
    _sheet, controller, _main, _engine = native
    i18n.install(language)
    received = packet((1, 1, 1), ("session", 0))
    received["plan"]["coverage"] = {"buyers": 1, "origins": 1, "complete": False}
    if not has_proposal:
        received["plan"]["proposals"] = []
        received["plan"]["reasons"] = ["no_admitted_local_rare_offer"]
    panel = controller.panel
    panel.render(received, activation=1, state="received")
    QApplication.instance().processEvents()
    assert not panel.fold.isChecked() and not panel.details_scroll.isVisible()
    assert panel.notice.isVisible() and NOTE[language] in panel.notice.text()
    if not has_proposal:
        assert panel.groups[0].isVisible() and panel.groups[0].text() == EMPTY[language]
    else:
        assert panel.proposals


@pytest.mark.parametrize("language", ["fr", "en"])
def test_complete_local_read_does_not_claim_a_limit_was_reached(native, language):
    _sheet, controller, _main, _engine = native
    i18n.install(language)
    received = packet((1, 1, 1), ("session", 0))
    received["plan"]["coverage"] = {"buyers": 1, "origins": 1, "complete": True}
    controller.panel.render(received, activation=1, state="received")
    notice = controller.panel.notice.text()
    assert ("données locales." if language == "fr" else "local data.") in notice
    assert NOTE[language] not in notice


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("complete", [True, None])
def test_inconsistent_old_buyer_limit_does_not_invent_partial_coverage(native, language, complete):
    _sheet, controller, _main, _engine = native
    i18n.install(language)
    received = packet((1, 1, 1), ("session", 0))
    received["plan"]["coverage"] = {"buyers": 1, "origins": 1, "complete": complete}
    received["plan"]["reasons"] = ["buyer_rarity_budget_exhausted"]
    controller.panel.render(received, activation=1, state="received")
    notice = controller.panel.notice.text()
    assert NOTE[language].rstrip(".") not in notice
    assert BUYER_LIMIT[language] in notice


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize("state", ["pending", "delayed", "error"])
def test_old_partial_coverage_remains_visible_in_each_non_received_state(native, language, state):
    _sheet, controller, _main, _engine = native
    i18n.install(language)
    received = packet((1, 1, 1), ("session", 0))
    received["plan"]["coverage"] = {"buyers": 1, "origins": 1, "complete": False}
    controller.panel.render(received, activation=1, state=state)
    assert OLD_PARTIAL[language] in controller.panel.notice.text()
    received["plan"]["coverage"]["complete"] = None
    controller.panel.render(received, activation=2, state=state)
    assert OLD_PARTIAL[language] not in controller.panel.notice.text()


@pytest.mark.parametrize("language", ["fr", "en"])
@pytest.mark.parametrize(
    ("reason", "status", "expected_fr", "expected_en"),
    [
        (
            "selected_equipment_unavailable",
            "unavailable",
            "Vaisseau ou équipement sélectionné indisponible",
            "The selected ship or loadout is unavailable",
        ),
        ("no_cargo_capacity", "unavailable", "Soute reçue nulle", "Recorded cargo capacity is zero"),
        (
            "rare_activity_ineligible",
            "ineligible",
            "Activité incompatible avec les conditions reçues",
            "This activity is incompatible with the conditions recorded",
        ),
    ],
)
def test_early_return_does_not_claim_markets_were_searched(native, language, reason, status, expected_fr, expected_en):
    _sheet, controller, _main, _engine = native
    i18n.install(language)
    received = packet((1, 1, 1), ("session", 0))
    received["plan"].update(status=status, reasons=[reason], proposals=[], coverage={"complete": True})
    panel = controller.panel
    panel.render(received, activation=1, state="received")
    QApplication.instance().processEvents()
    assert NOTE[language] not in panel.notice.text()
    assert (expected_fr if language == "fr" else expected_en) in panel.groups[0].text()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_buyer_budget_limit_stays_visible_for_old_packet_without_enabling_actions(native, monkeypatch, language):
    _sheet, controller, main, engine = native
    i18n.install(language)
    original = engine.rare_circuit_plan

    def scanned(*args, **kwargs):
        received = original(*args, **kwargs)
        received["plan"]["coverage"] = {"buyers": 1, "origins": 1, "complete": False}
        received["plan"]["reasons"] = ["buyer_rarity_budget_exhausted", "snapshot_window_limit"]
        return received

    monkeypatch.setattr(engine, "rare_circuit_plan", scanned)
    controller.sync()
    main.finish()
    panel = controller.panel
    assert ("vente : contrôle de rareté limité" if language == "fr" else "sale: rarity check limited") in (
        panel.notice.text()
    )
    assert NOTE[language].rstrip(".") in panel.notice.text()
    assert not panel.fold.isChecked()
    panel.fold.setChecked(True)
    QApplication.instance().processEvents()
    assert panel.buttons and any(button.isEnabled() for button in panel.buttons)
    old = deepcopy(controller._shown.packet)
    engine.rare_circuit_context_stamp = ("session", 1)
    controller.sync()
    QApplication.instance().processEvents()
    assert controller._shown.packet == old and not controller._automatic_received
    assert OLD_PARTIAL[language] in panel.notice.text() and BUYER_LIMIT[language] in panel.notice.text()
    assert panel.buttons and all(not button.isEnabled() for button in panel.buttons)
    for button in panel.buttons:
        button.click()
    assert not main.opens and not main.copies
    panel.fold.setChecked(False)
    assert not panel.details_scroll.isVisible()
    assert OLD_PARTIAL[language] in panel.notice.text() and BUYER_LIMIT[language] in panel.notice.text()
