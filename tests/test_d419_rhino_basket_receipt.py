"""Synthetic Rhino basket witnesses; no personal journals or database."""

import dataclasses
import json
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest

from emerit import candidates, i18n, score, sheet, trials
from emerit.records import MarketItem, StationSighting
from emerit.storage import db, repo
from tests.test_d419_mining_basket_receipt import _option
from tests.test_rhino import AMBER, RULES, START, SUPPORT, TARGET, _derive, _rounds_sortie


def _ground_option(commodity, station, market_id, value, *, rearm=False):
    return {**_option(commodity, station, market_id, value, rearm=rearm), "method": "planetary", "site": "Rocher"}


@pytest.mark.parametrize(
    "refined,include_second,expected",
    [
        ({"thortveitite": 100}, True, {"thortveitite"}),
        ({"thortveitite": 100, "monazite": 20}, True, {"thortveitite", "monazite"}),
        ({"thortveitite": 100, "monazite": 20}, False, {"thortveitite"}),
        ({"monazite": 20}, True, {"monazite"}),
        ({}, True, set()),
    ],
)
def test_ground_selection_records_only_its_real_valuation_plan(refined, include_second, expected, monkeypatch):
    chosen = _ground_option("thortveitite", "First", 101, 60.0)
    other = _ground_option("monazite", "Second", 102, 30.0, rearm=True)
    options = [chosen] + ([other] if include_second else [])
    summary = trials.TrialSummary(sessions=1, refined=refined) if refined else None
    receipt, calls = [], []
    loop = score.Factor(0.5, "synthetic", "synthetic journey")

    def observed_loop(*args, **kwargs):
        calls.append(kwargs)
        return loop

    monkeypatch.setattr(candidates, "acquisition_loop", observed_loop)
    result = candidates._rearm_sale(
        [chosen],
        100.0,
        100,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        None,
        RULES,
        0.0,
        summary,
        options,
        "thortveitite",
        receipt=receipt,
    )
    assert result == (chosen, loop, 1.0, chosen)
    assert len(calls) == 1 and calls[0]["sale"] is chosen and calls[0]["method"] == "planetary"
    assert set(receipt[0]["plan"]) == expected
    assert receipt[0]["selected"] == receipt[0]["rebuy"] == candidates._basket_option_receipt(chosen)


def test_ground_changed_buyer_stays_unlinked(monkeypatch):
    selected = _ground_option("thortveitite", "First", 101, 60.0)
    old_other = _ground_option("monazite", "Old", 102, 30.0)
    new_other = _ground_option("monazite", "New", 103, 50.0)
    summary = trials.TrialSummary(sessions=1, refined={"thortveitite": 100, "monazite": 20})
    received = []
    monkeypatch.setattr(candidates, "acquisition_loop", lambda *a, **k: score.Factor(0.5, "synthetic", "journey"))
    candidates._rearm_sale(
        [selected],
        100.0,
        100,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        None,
        RULES,
        0.0,
        summary,
        [selected, old_other],
        "thortveitite",
        receipt=received,
    )
    basket = []
    candidates._basket(summary, [selected, old_other, new_other], receipt=basket)
    source = SimpleNamespace(
        place=SimpleNamespace(address=1),
        selection_receipt={"source_address": 1, "summary_scope": "commodity", "outcome": received[0]},
    )
    proof = candidates._final_basket_receipt(
        "historical",
        basket[0],
        selected,
        [selected, old_other, new_other],
        source,
        {},
        source_address=1,
        summary_scope="commodity",
    )
    assert proof["state"] == "unlinked" and proof["reason"] == "plan_changed"


def test_ground_real_synthetic_sortie_ranks_its_historical_basket(settings, monkeypatch):
    events, _docked = _rounds_sortie()
    now = START + timedelta(hours=3)
    monkeypatch.setattr(repo, "now_iso", lambda: now.isoformat())
    monkeypatch.setattr(candidates, "now_iso", lambda: now.isoformat())
    _derive(settings, events)
    conn = db.connect(settings.db_path)
    try:
        repo.upsert_body(
            conn, SUPPORT, "Appui", 6, "Rocher", "Rocky body", "rocky", True, 295.0, 0.32, now.isoformat(), "journal"
        )
        repo.upsert_station(
            conn,
            StationSighting(
                AMBER["MarketID"],
                TARGET,
                "Cible",
                AMBER["StationName"],
                "Outpost",
                None,
                1600.0,
                None,
                ["dock"],
                False,
                False,
                now.isoformat(),
                "synthetic",
                max_pad="L",
            ),
        )
        repo.record_market_observations(
            conn,
            AMBER["MarketID"],
            now.isoformat(),
            None,
            "synthetic",
            [MarketItem("thortveitite", 340_000, 0, 9000, 0)],
            None,
        )
        repo.save_ground_spot(
            conn,
            None,
            SUPPORT,
            "Rocher",
            4,
            -12.5,
            33.25,
            json.dumps([{"commodity": "thortveitite", "count": 3}]),
            None,
            None,
            now.isoformat(),
        )
        conn.commit()
        methods = frozenset({"planetary"})
        ground = dataclasses.replace(settings, mining_methods=methods)
        actual = candidates.evaluate_one(conn, TARGET, "Cible", ground, RULES, now=now, methods=methods)
    finally:
        conn.close()
    receipt = actual.evidence["mining_basket_receipt"]
    assert actual.best_method == "planetary" and actual.best_commodity == "thortveitite"
    assert receipt["branch"] == "historical" and receipt["state"] == "complete"
    assert [(r["commodity"], r["tons"], r["option"]["market_id"]) for r in receipt["rows"]] == [
        ("thortveitite", 180, AMBER["MarketID"])
    ]
    assert actual.best_activity == "sell_mined_resources" and actual.merits_per_hour_est is not None
    assert not actual.evidence["acquisition_source"].get("restock_station")
    assert not receipt.get("rearm", {}).get("rebuy")
    # Even an old receipt carrying the sale under "rebuy" must never claim
    # that the ground vehicle replenishes limpets at that station.
    for polluted in (False, True):
        evidence = deepcopy(actual.evidence)
        if polluted:
            evidence["mining_basket_receipt"]["rearm"] = {"rebuy": deepcopy(receipt["selected"])}
        for ui in ("fr", "en"):
            for client in ("fr", "en"):
                section = sheet._score_section(
                    actual.merit_score,
                    activities=actual.activity_scores,
                    ticked=actual.chosen_activities,
                    candidate={"evidence": evidence},
                    lang=i18n.lang(ui),
                    terms_code=client,
                )
                doc = sheet.Document("Synthetic", "", [], [section])
                for rendered in (sheet.render_text(doc), sheet.render_html_doc(doc)):
                    assert "Point de réapprovisionnement retenu" not in rendered
                    assert "Selected restock location" not in rendered
