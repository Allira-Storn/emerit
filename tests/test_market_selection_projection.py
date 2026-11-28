# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local displays identify their market choice and never promote an earlier ranking as current."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import candidates, i18n, market_selection, sheet
from emerit.app import destinations_view, present
from emerit.rules import load_rules

NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)
RULES = load_rules()
FACTS = {
    "system_address": 100,
    "stamp": "choice-b",
    "revision": 1,
    "signature": "synthetic",
    "ids": [9001, 9002],
    "names": ["A very long excluded market name"],
    "unknown_count": 1,
}


@pytest.fixture(autouse=True)
def french_projection():
    before = i18n.current()
    i18n.install("fr")
    yield
    i18n.install(before)


def _row(*, pending=False):
    return {
        "system_address": 100,
        "system_name": "Target",
        "status": "à vérifier",
        "merits_per_hour_est": 1000.0,
        "score_confidence": "B",
        "best_commodity": "platinum",
        "best_station": "Remaining Port",
        "best_sell_price": 50000,
        "evidence": {"market_selection": FACTS},
        "market_selection_pending": pending,
    }


def test_local_restriction_counts_unknown_markets_without_publishing_their_ids():
    words = sheet.market_selection_words(FACTS)
    assert words["text"] == "sans 2 marchés"
    assert FACTS["names"][0] in words["tip"]
    assert "1 marché écarté sans nom connu" in words["tip"]
    assert "9001" not in words["tip"] and "9002" not in words["tip"]
    assert sheet.market_selection_words({"ids": []}) is None


def test_selected_sale_keeps_its_restriction_visible_before_the_long_station_name():
    assert "mining_basket_receipt" not in _row()["evidence"] and _row()["merits_per_hour_est"] == 1000.0
    sale = present.retained_sale(_row())
    assert sale["text"].startswith("sans 2 marchés · Vente indicative")
    assert "Remaining Port" in sale["text"]
    assert FACTS["names"][0] in sale["tip"]
    row = present.candidate_row(_row(), NOW, visible_columns=frozenset({"score", "station"}))
    assert row[present.COLUMN_INDEX["score"]].startswith("sans 2 marchés · ")
    assert row[present.COLUMN_INDEX["price"]] == "50\u202f000"
    assert row[present.COLUMN_INDEX["station"]] == "Remaining Port"
    priced = present.candidate_row(_row(), NOW)
    assert priced[present.COLUMN_INDEX["price"]] == "sans 2 marchés · 50\u202f000"
    assert "sans 2 marchés" not in priced[present.COLUMN_INDEX["score"]]
    assert _row()["best_sell_price"] == 50000


def test_an_old_rank_is_explicitly_before_choice_even_when_its_old_restriction_exists():
    row = _row(pending=True)
    cells = present.candidate_row(row, NOW, visible_columns=frozenset({"score"}))
    assert cells[present.COLUMN_INDEX["score"]].startswith("avant choix · ")
    assert "sans 2 marchés" not in cells[present.COLUMN_INDEX["score"]]
    detail = destinations_view.detail_html(destinations_view.candidate_detail(row, RULES, NOW))
    assert "avant le choix de marché enregistré" in detail
    assert "précède le choix" in present.table_note(row, row)


def test_all_excluded_is_distinct_from_no_station_compatible_with_the_ship():
    plan = {
        "items": [{"commodity": "platinum", "tons": 10, "best": None}],
        "stations": [],
        "unavailable": "excluded",
        "market_selection": FACTS,
    }
    sale = present.sale_summary(plan)
    assert "aucun acheteur parmi les marchés conservés" in sale["text"]
    assert "aucun acheteur accessible" not in sale["text"]
    assert sale["text"].startswith("sans 2 marchés · ")


@pytest.mark.parametrize("stored", [None, "choice-a", "choice-b"])
def test_ranking_freshness_checks_the_committed_choice_even_when_the_prices_happen_to_match(stored):
    run = {"generated_at": NOW.isoformat(), "candidate_count": 1, "parameters": {market_selection.PARAMETER: stored}}
    state = present.ranking_freshness(
        run,
        NOW,
        power=None,
        activities=[],
        methods=[],
        pad=None,
        selection_stamp="choice-b",
    )
    assert ("avant le choix" in state["text"]) == (stored != "choice-b")


def test_better_elsewhere_waits_for_the_correct_ranking_and_rejects_late_fresh_evaluation():
    from emerit.app.system_sheet import SystemSheet

    calls = []
    engine = SimpleNamespace(
        candidates_page=lambda *args: {"market_selection_pending": True, "rows": [_row()]},
        fresh_candidate=lambda *args: calls.append(args),
    )
    proxy = SimpleNamespace(engine=engine)
    assert SystemSheet._top_candidate(proxy, None) is None
    assert calls == []
    engine.candidates_page = lambda *args: {"rows": [_row()]}

    def late(*args):
        raise candidates.CandidateSelectionChanged("synthetic late calculation")

    engine.fresh_candidate = late
    assert SystemSheet._top_candidate(proxy, None) is None
