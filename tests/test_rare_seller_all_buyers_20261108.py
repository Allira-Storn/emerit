"""The seller forecast compares each already admitted buyer under bounded coverage."""

from dataclasses import replace

import pytest

from emerit import market_selection, rare_buyer_discovery, rare_seller_batch
from emerit.storage import repo
from tests.test_rare_buyer_discovery import POWER, run
from tests.test_rare_buyer_discovery import buyer_db as buyer_db
from tests.test_rare_catalogue_plan import AT, NOW, RULES, port, quote
from tests.test_rare_forecast import evidence
from tests.test_rare_seller_batch_20261108 import listing, read, request


def six_buyers(conn):
    """Five near systems and a more valuable sixth already in the fixture."""
    for number in range(5):
        address, market = 100 + number, 1000 + number
        repo.upsert_system(conn, address, f"Buyer {number}", 130 + number, 0, 0, AT)
        conn.execute(
            "UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=?",
            (POWER, address),
        )
        port(conn, market, address)
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=?", (market,))
        quote(conn, market, stock=0, ask=0, bid=900, demand=100)
    conn.execute("UPDATE market_observations SET sell_price=900000 WHERE market_id=10 AND is_latest=1")


def test_sixth_admitted_buyer_can_win_and_default_discovery_stays_at_five(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    six_buyers(conn)
    prior = run(buyer_db)
    extended = run(buyer_db, include_all_admitted=True)
    assert len(prior["offers"]) == 5 and len(extended["offers"]) == 6
    assert [item["port"]["market_id"] for item in extended["offers"][:5]] == [
        item["port"]["market_id"] for item in prior["offers"]
    ]
    assert extended["offers"][5]["port"]["market_id"] == 10
    row = read(conn, request(near, [item], mode="selected_row"))["rows"][0]
    assert row["best"]["offer"]["port"]["market_id"] == 10
    assert row["coverage"]["eligible_admitted"] == row["coverage"]["eligible_evaluated"] == 6
    assert row["batch_personal_coverage_at"] == NOW.isoformat().replace("+00:00", "Z")


def test_sixth_buyer_uses_compatible_personal_measurement(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    six_buyers(conn)
    facts, selected, _ = evidence()
    selected.update(required_pad="L", capacity=456)
    facts.update(system_address=1, power=POWER, at=NOW.isoformat(), forecast_sale_scopes={})
    context = {"effect": "reinforcement", "state": "Fortified", "target_power": POWER, "player_power": POWER}
    facts["current"] = context
    facts["groups"][0].update(context=context, source_market_id=20, sale_market_id=10, observed_merits_per_ton=1000)
    received = []

    def personal(addresses, _budget):
        received.extend(addresses)
        return {
            "facts_by_system": {1: facts},
            "coverage": {"complete": True, "requested": len(addresses), "examined": len(addresses), "reasons": []},
        }

    result = rare_seller_batch.read(
        conn,
        request(near, [item]),
        RULES,
        now=NOW,
        power=POWER,
        selected=selected,
        selection=market_selection.load(conn),
        checkpoint=lambda: None,
        facts_for_bs=personal,
    )
    row = result["rows"][0]
    assert received[-1] == 1 and row["rate_source"] == "measured"
    assert row["best"]["offer"]["port"]["market_id"] == 10


def test_equal_buyers_keep_deterministic_owner_order(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    six_buyers(conn)
    conn.execute("UPDATE systems SET x=0 WHERE system_address BETWEEN 100 AND 104")
    conn.execute("UPDATE market_observations SET sell_price=900 WHERE market_id=10 AND is_latest=1")
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["coverage"]["eligible_evaluated"] == 6
    assert row["best"]["offer"]["port"]["market_id"] == 10


def test_unknown_eligibility_does_not_become_an_evaluated_buyer(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    six_buyers(conn)
    conn.execute("UPDATE systems SET controlling_power=NULL,powerplay_state=NULL WHERE system_address=1")
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["coverage"]["eligible_admitted"] == row["coverage"]["eligible_evaluated"] == 5
    assert row["best"]["offer"]["port"]["market_id"] != 10


def test_only_unknown_eligibility_leads_are_not_reported_as_absent(buyer_db):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    conn.execute("UPDATE systems SET controlling_power=NULL,powerplay_state=NULL WHERE system_address=1")
    row = read(conn, request(near, [item]))["rows"][0]
    assert row["reason"] == "buyer_eligibility_unknown"
    assert row["best"] is None and row["rate"] is None
    assert row["coverage"]["eligible_admitted"] == row["coverage"]["eligible_evaluated"] == 0


def test_expansion_does_not_cross_the_existing_32_row_prefix(buyer_db):
    conn, _ = buyer_db
    for market in range(200, 234):
        port(conn, market, 1)
        quote(conn, market, stock=0, ask=0, bid=900, demand=100)
    result = run(buyer_db, include_all_admitted=True)
    assert result["coverage"]["truncated"] is True
    assert result["coverage"]["examined"] == 32
    assert len(result["offers"]) <= 32


@pytest.mark.parametrize("invalid", [0, 1, None, "yes"])
def test_expanded_discovery_requires_an_explicit_boolean(buyer_db, invalid):
    with pytest.raises(ValueError, match="scope"):
        run(buyer_db, include_all_admitted=invalid)


def test_personal_address_input_is_bounded_and_historical_order_is_preserved(buyer_db, monkeypatch):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)
    sellers = tuple(replace(item, market_id=3000 + index) for index in range(4))
    near = replace(near, seller_offers=sellers)
    budgets, captured = [], []

    def quoted(_conn, market, _symbol, _now):
        return {
            "obs_id": market,
            "buy_price": item.price,
            "supply": item.stock,
            "observed_at": item.quote_at,
            "source": item.quote_source,
            "last_confirmed_at": item.confirmed_at,
        }

    def buyers(_conn, _rules, *, purchase, **kwargs):
        assert kwargs["include_all_admitted"] is True
        budgets.append((kwargs["rarity_budget"], kwargs["identifications"]))
        base = (purchase["market_id"] - 3000) * 100
        return {
            "offers": [{"port": {"system_address": base + i + 1}} for i in range(32)],
            "coverage": {},
            "purchase": {},
        }

    def personal(addresses, budget):
        captured.append((addresses, budget))
        return {
            "facts_by_system": {},
            "coverage": {"complete": False, "requested": len(addresses), "examined": 16, "reasons": ["system_limit"]},
        }

    monkeypatch.setattr(rare_buyer_discovery, "_quote", quoted)
    monkeypatch.setattr(rare_buyer_discovery, "read", buyers)
    monkeypatch.setattr(rare_seller_batch.rare_remote_forecast, "estimate", lambda *args, **kwargs: {"best": None})
    result = read(conn, request(near), facts_for_bs=personal)
    assert len(captured) == 1 and len(captured[0][0]) == 80
    parent = captured[0][1]
    assert parent.strict_probe is True
    assert len(budgets) == 4
    shared = budgets[0][1]
    assert all(value is parent and proofs is shared for value, proofs in budgets)
    usage = shared.usage
    assert (parent.anchors_used, parent.payloads_used, parent.compressed_used, parent.decompressed_used) == (
        usage.anchors,
        usage.payloads,
        usage.compressed_reserved,
        usage.decompressed_bytes,
    )
    assert parent.remaining().payloads >= parent.limit.payloads // 2
    assert captured[0][0][:20] == tuple(base + i + 1 for base in (0, 100, 200, 300) for i in range(5))
    coverage = result["coverage"]["personal"]
    assert coverage["requested_total"] == 128 and coverage["not_requested"] == 48
    assert coverage["examined"] == 16 and coverage["complete"] is False
    assert coverage["reasons"] == ["system_limit", "address_input_limit"]
    for row in result["rows"]:
        assert row["coverage"]["eligible_admitted"] == row["coverage"]["eligible_evaluated"] == 32
        assert row["batch_personal_coverage"] == coverage and row["batch_personal_coverage"] is not coverage


@pytest.mark.parametrize("missing_purchase", [False, True])
def test_unverified_rarity_is_not_reported_as_an_absent_buyer(buyer_db, monkeypatch, missing_purchase):
    conn, _ = buyer_db
    near = listing(conn)
    item = next(item for item in near.seller_offers if item.market_id == 20)

    def buyers(*_args, **_kwargs):
        return {
            "offers": [],
            "purchase": None if missing_purchase else {},
            "reasons": ["purchase_rarity_unverified"] if missing_purchase else [],
            "coverage": {"refusals": {"buyer_rarity_unverified": 1}},
        }

    monkeypatch.setattr(rare_buyer_discovery, "read", buyers)
    row = read(conn, request(near, [item]))["rows"][0]
    if missing_purchase:
        assert row["reason"] == "purchase_rarity_unverified"
        assert "eligible_admitted" not in row["coverage"] and "batch_personal_coverage" not in row
    else:
        assert row["reason"] == "buyer_evidence_incomplete"
        assert row["coverage"]["eligible_evaluated"] == 0
