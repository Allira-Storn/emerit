# SPDX-License-Identifier: GPL-3.0-or-later
"""Selection limits stay understandable in automatic and historical results."""

from copy import deepcopy

import pytest
from PySide6.QtWidgets import QApplication, QLabel

from emerit import i18n, rare_circuit_present, rare_circuits, terms
from emerit.app.rare_circuit_qt import RareCircuitPanel

_APP = None


@pytest.mark.parametrize(
    ("language", "code", "expected"),
    [
        (
            "fr",
            "buyer_prefilter_incomplete",
            "La recherche des marchés de vente est incomplète ; certaines pistes peuvent manquer.",
        ),
        (
            "en",
            "buyer_prefilter_incomplete",
            "The search for markets to sell at is incomplete; some leads may be missing.",
        ),
        (
            "fr",
            "commodity_encoding_invalid",
            "Une marchandise n'a pas pu être recherchée ; cette piste reste inconnue.",
        ),
        (
            "en",
            "commodity_encoding_invalid",
            "One commodity could not be looked up; the result for this lead remains unknown.",
        ),
    ],
)
def test_coverage_and_history_explain_incomplete_search_without_changing_received_facts(language, code, expected):
    previous = i18n.capture_interface()
    try:
        assert i18n.install(language) == language
        plan = {"coverage": {"complete": False, "buyers": 0, "origins": 0}, "reasons": [code]}
        saved_plan = deepcopy(plan)
        coverage = rare_circuit_present.coverage_lines(plan, returned=0)
        assert expected in coverage
        assert plan == saved_plan

        seed = rare_circuits.HistoryRouteSeed(
            basket_id="synthetic",
            origin_key=(1, 10),
            sale_key=(2, 20),
            commodity_keys=("syntheticrare",),
            purchase_event_ids=(1,),
            sale_event_ids=(2,),
            last_sale_at="2026-11-05T00:00:00Z",
        )
        packet = {"history_draft": {"status": "partial", "reasons": [code]}, "source_mode": "session"}
        saved_packet = deepcopy(packet)
        detail = rare_circuit_present.present_history_route(packet, seed).details
        assert expected in detail
        assert packet == saved_packet
        assert not any(code in line for line in (*coverage, *detail))
    finally:
        i18n.restore_interface(previous)


def test_unreported_selection_limits_do_not_appear():
    plan = {"coverage": {"complete": False, "buyers": 0, "origins": 0}, "reasons": []}
    lines = rare_circuit_present.coverage_lines(plan, returned=0)
    assert all("recherche des marchés de vente est incomplète" not in line for line in lines)
    assert all("marchandise n'a pas pu être recherchée" not in line for line in lines)


def test_long_history_keys_keep_valid_text_and_original_identity(monkeypatch):
    valid = "a" * 200_000 + "\U0001f680"
    invalid = "b" * 200_000 + "\udfff"
    seed = rare_circuits.HistoryRouteSeed(
        basket_id="synthetic",
        origin_key=(1, 10),
        sale_key=(2, 20),
        commodity_keys=(valid, invalid),
        purchase_event_ids=(1,),
        sale_event_ids=(2,),
        last_sale_at="2026-11-05T00:00:00Z",
    )
    seen = []

    def received_term(kind, key):
        seen.append((kind, key))
        return "Received commodity"

    monkeypatch.setattr(terms, "term", received_term)
    view = rare_circuit_present.present_history_route({}, seed)
    assert seen == [("commodity", valid)] and seen[0][1] is valid
    assert "Received commodity" in view.details and "Marchandise inconnue" in view.details
    assert view.identity[-1] == (valid, invalid) and seed.commodity_keys[1] is invalid


@pytest.mark.parametrize(("language", "fallback"), [("fr", "Marchandise inconnue"), ("en", "Unknown commodity")])
def test_native_history_renders_invalid_key_safely_without_changing_identity(language, fallback):
    global _APP
    previous = i18n.capture_interface()
    panel = None
    try:
        assert i18n.install(language) == language
        _APP = QApplication.instance() or QApplication([])
        assert _APP.platformName() == "offscreen"
        invalid = "synthetic\ud800"
        seed = rare_circuits.HistoryRouteSeed(
            basket_id="synthetic",
            origin_key=(1, 10),
            sale_key=(2, 20),
            commodity_keys=(invalid, "gold"),
            purchase_event_ids=(1,),
            sale_event_ids=(2,),
            last_sale_at="2026-11-05T00:00:00Z",
        )
        packet = {
            "computed_at": "2026-11-05T00:00:00Z",
            "history_draft": {
                "status": "partial",
                "lines": [{"commodity": invalid, "reasons": ["commodity_encoding_invalid"]}],
            },
            "source_mode": "session",
        }
        before = deepcopy(packet)
        view = rare_circuit_present.present_history_route(packet, seed)
        assert fallback in view.details and terms.term("commodity", "gold") in view.details
        assert view.identity[-1] == (invalid, "gold") and packet == before
        assert all("\ud800" not in detail for detail in view.details)

        panel = RareCircuitPanel(lambda *_: None)
        panel.resize(944, 600)
        panel.render_history(seed, packet, revision=1, activation=1, state="received")
        panel.fold.setChecked(True)
        panel.show()
        _APP.processEvents()
        labels = [label.text() for label in panel.details_body.findChildren(QLabel)]
        assert fallback in labels and terms.term("commodity", "gold") in labels
        assert all("\ud800" not in label for label in labels)
        assert seed.commodity_keys == (invalid, "gold") and packet == before
    finally:
        if panel is not None:
            panel.close()
        i18n.restore_interface(previous)
