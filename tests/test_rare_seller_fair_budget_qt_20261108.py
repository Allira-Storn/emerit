# SPDX-License-Identifier: GPL-3.0-or-later
"""Budget-limited buyer coverage stays explicit in the synthetic Qt panel."""

import pytest

from emerit import i18n
from tests.test_rare_seller_buyers_coverage_qt_20261108 import receive, setup
from tests.test_rare_seller_ranking_panel_qt_20261108 import offer
from tests.test_rare_seller_ranking_panel_qt_20261108 import panel as panel


def show(panel, budget, *, admitted=6, evaluated=6, examined=8):
    widget, main, _app = panel
    setup(widget, main, (offer("Seller", 1001, 80),))

    def mutate(packet):
        packet["rows"][0]["coverage"]["buyer_budget_unverified"] = budget

    receive(widget, admitted=admitted, evaluated=evaluated, examined=examined, mutate=mutate)
    widget.tables[0].selectRow(0)
    return widget.detail.toPlainText()


@pytest.mark.parametrize("budget", [None, -1, True, 3, "1"])
def test_missing_or_invalid_budget_counts_are_unknown_not_zero(panel, budget):
    detail = show(panel, budget)
    assert "Nombre d’acheteurs non vérifiés à cause de la limite de calcul : inconnu" in detail
    assert "Acheteurs non vérifiés : 0" not in detail


def test_conflicting_admitted_and_budget_counts_are_unknown(panel):
    detail = show(panel, 2, admitted=7, evaluated=6, examined=8)
    assert "Nombre d’acheteurs non vérifiés à cause de la limite de calcul : inconnu" in detail
    assert "Acheteurs non vérifiés : 2" not in detail


def test_zero_is_known_without_claiming_a_budget_refusal(panel):
    detail = show(panel, 0)
    assert "Nombre d’acheteurs non vérifiés à cause de la limite de calcul : inconnu" not in detail
    assert "Acheteurs non vérifiés :" not in detail
    assert "Couverture locale partielle" in detail


def test_positive_budget_and_partial_local_coverage_remain_distinct(panel):
    detail = show(panel, 2)
    assert "Acheteurs non vérifiés : 2 (limite de calcul)" in detail
    assert "Acheteurs admissibles évalués : 6 sur 6" in detail
    assert "Couverture locale partielle" in detail


@pytest.mark.parametrize("budget", [2, None])
def test_english_budget_coverage_is_translated_and_partial(panel, budget):
    previous = i18n.interface().code
    try:
        assert i18n.install("en") == "en"
        panel[0].retranslate()
        detail = show(panel, budget)
        source = (
            "Acheteurs non vérifiés : {0} (limite de calcul)."
            if budget is not None
            else "Nombre d’acheteurs non vérifiés à cause de la limite de calcul : inconnu."
        )
        translated = i18n.tr(source)
        assert translated != source
        assert translated.format(budget) in detail
        partial = i18n.tr("Couverture locale partielle : d’autres acheteurs peuvent exister.")
        assert partial in detail
    finally:
        i18n.install(previous)
