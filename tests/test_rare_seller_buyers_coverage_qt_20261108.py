# SPDX-License-Identifier: GPL-3.0-or-later
"""Buyer and personal coverage stay scoped to the received seller calculation."""

from copy import deepcopy

import pytest

from tests.test_rare_seller_ranking_panel_qt_20261108 import AT, admit, offer
from tests.test_rare_seller_ranking_panel_qt_20261108 import panel as panel


def personal(*, total=6, requested=6, examined=6, complete=True, applicable="applicable"):
    return {
        "applicability": applicable,
        "requested_total": total,
        "requested": requested,
        "not_requested": total - requested,
        "examined": examined,
        "complete": complete,
        "reasons": [],
    }


def receive(widget, *, admitted=6, evaluated=6, examined=32, coverage=None, at=AT, mutate=None):
    request, packet = widget._worker.jobs[-1]()
    packet["at"] = at
    for row in packet["rows"]:
        row["coverage"] = {
            "eligible_admitted": admitted,
            "eligible_evaluated": evaluated,
            "examined": examined,
            "truncated": True,
        }
        row["batch_personal_coverage"] = deepcopy(coverage if coverage is not None else personal())
        row["batch_personal_coverage_at"] = at
    if mutate is not None:
        mutate(packet)
    widget._receive("rare_nearby_estimate", (request, packet))


def setup(widget, main, items):
    admit(widget, items)
    main.engine.rates = {item.market_id: 5000.0 + index for index, item in enumerate(items)}
    widget._estimate_all()


def test_six_buyers_and_personal_coverage_belong_to_selected_row(panel):
    widget, main, _app = panel
    item = offer("Seller", 1001, 80)
    setup(widget, main, (item,))
    receive(widget)
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert "Acheteurs admissibles évalués : 6 sur 6" in detail
    assert "Couverture locale partielle" in detail
    assert "Historique personnel examiné pour les systèmes de ce lot" in detail
    assert "Rendement estimé" in detail


@pytest.mark.parametrize("evaluated,admitted", [(0, 0), (0, 6), (5, 6)])
def test_known_counts_are_not_fabricated(evaluated, admitted, panel):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1002, 80),))
    receive(widget, admitted=admitted, evaluated=evaluated, coverage=personal(complete=False))
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert f"Acheteurs admissibles évalués : {evaluated} sur {admitted}" in detail
    assert "Couverture des mesures personnelles partielle pour ce lot" in detail


@pytest.mark.parametrize("admitted,evaluated", [(None, 0), (6, None), (5, 6), (33, 1), (True, 1), (6, -1)])
def test_missing_or_invalid_buyer_counts_remain_unknown(admitted, evaluated, panel):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1003, 80),))
    receive(widget, admitted=admitted, evaluated=evaluated)
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert "Couverture des acheteurs inconnue" in detail
    assert "Acheteurs admissibles évalués :" not in detail


@pytest.mark.parametrize("examined", [None, 5, 33, True])
def test_missing_or_contradictory_prefix_count_never_looks_like_six_admitted(examined, panel):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1009, 80),))
    receive(widget, admitted=6, evaluated=6, examined=examined)
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert "Couverture des acheteurs inconnue" in detail
    assert "Acheteurs admissibles évalués :" not in detail


@pytest.mark.parametrize(
    "coverage,at,expected",
    [
        (personal(complete=False), AT, "Couverture des mesures personnelles partielle"),
        (personal(applicable="not_applicable"), AT, "Mesures personnelles non utilisées"),
        (personal(), "2026-09-14T19:59:00Z", "Couverture des mesures personnelles inconnue"),
        ({"applicability": "applicable", "complete": True}, AT, "Couverture des mesures personnelles inconnue"),
        (personal(total=0, requested=0, examined=0), AT, "Couverture des mesures personnelles inconnue"),
        (
            personal(total=100, requested=80, examined=16, complete=True),
            AT,
            "Couverture des mesures personnelles inconnue",
        ),
    ],
)
def test_personal_status_is_scoped_and_validated(coverage, at, expected, panel):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1004, 80),))
    receive(widget, coverage=coverage, mutate=lambda packet: packet["rows"][0].update(batch_personal_coverage_at=at))
    widget.tables[0].selectRow(0)
    assert expected in widget.detail.toPlainText()


def test_unavailable_offer_keeps_coverage_without_inventing_a_rate(panel):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1005, 80),))

    def unavailable(packet):
        packet["rows"][0].update(
            status="unavailable", reason="no_admitted_buyer", rate=None, rank_key=None, rate_source=None
        )

    receive(widget, admitted=0, evaluated=0, coverage=personal(complete=False), mutate=unavailable)
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert "Aucune vente admissible parmi les données examinées" in detail
    assert "Acheteurs admissibles évalués : 0 sur 0" in detail
    assert "Rendement estimé" not in detail


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("buyer_evidence_incomplete", "preuves de rareté incomplètes"),
        ("buyer_eligibility_unknown", "Admissibilité de certaines ventes à confirmer"),
    ],
)
def test_unverified_buyer_evidence_is_not_an_assertion_of_absence(reason, expected, panel):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1008, 80),))

    def unavailable(packet):
        packet["rows"][0].update(status="unavailable", reason=reason, rate=None, rank_key=None, rate_source=None)

    receive(widget, admitted=0, evaluated=0, coverage=personal(complete=False), mutate=unavailable)
    widget.tables[0].selectRow(0)
    detail = widget.detail.toPlainText()
    assert expected in detail
    assert "Aucune vente admissible" not in detail


def test_targeted_update_preserves_each_rows_own_dated_personal_coverage(panel):
    widget, main, _app = panel
    items = (offer("Alpha", 1006, 80), offer("Beta", 1007, 50))
    setup(widget, main, items)
    receive(widget, coverage=personal(complete=False))
    table = widget.tables[0]
    table.selectRow(next(index for index in range(table.rowCount()) if table.item(index, 0).text() == "Beta"))
    widget._estimate_selected()
    receive(
        widget, admitted=3, evaluated=3, coverage=personal(total=3, requested=3, examined=3), at="2026-09-14T20:01:00Z"
    )
    by_market = {key[1]: value for key, value in widget._estimate_rows.items()}
    assert by_market[1006]["batch_personal_coverage_at"] == AT
    assert by_market[1007]["batch_personal_coverage_at"] == "2026-09-14T20:01:00Z"
    assert by_market[1006]["batch_personal_coverage"]["complete"] is False
    assert by_market[1007]["batch_personal_coverage"]["complete"] is True
