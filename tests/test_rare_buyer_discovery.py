"""Buyer discovery on a synthetic catalogue and dated local quotes."""

from dataclasses import replace

import pytest

from emerit import market_selection, rare_buyer_discovery
from emerit.market_facts import MarketRarityEvidence, RarityBudget
from tests.test_rare_catalogue_plan import AT, NOW, RULES, SHIP, port, quote, setup
from tests.test_rare_ship_plan import NOW as NATIVE_NOW
from tests.test_rare_ship_plan import fixture as native_fixture
from tests.test_rare_ship_plan import selected as native_ship

POWER = "Arissa Lavigny-Duval"


@pytest.fixture
def buyer_db(conn):
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_market_latest_buyer_commodity_date "
        "ON market_observations(commodity, observed_at DESC, market_id ASC, obs_id DESC) "
        "WHERE is_latest = 1 AND sell_price > 0"
    )
    setup(conn)
    quote(conn, 10, stock=0, ask=0, bid=900, demand=100)
    conn.execute("UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=1", (POWER,))
    obs = conn.execute("SELECT obs_id FROM market_observations WHERE market_id=20 AND is_latest=1").fetchone()[0]
    return conn, {"market_id": 20, "system_address": 2, "commodity": "soontillrelics", "observation_id": obs}


def run(data, **kwargs):
    conn, purchase = data
    return rare_buyer_discovery.read(
        conn,
        RULES,
        now=NOW,
        power=POWER,
        purchase=kwargs.pop("purchase", purchase),
        selected=SHIP,
        **kwargs,
    )


def test_buyer_without_stock_uses_context_of_sale_system_and_keeps_distinct_dates(buyer_db):
    conn, _ = buyer_db
    conn.execute("UPDATE market_observations SET last_confirmed_at=? WHERE market_id=10", ("2026-11-06T07:30:00Z",))
    result = run(buyer_db)
    assert result["status"] == "conditional"
    assert result["power"] == POWER
    assert result["purchase"]["rarity_source"] == "catalogue"
    assert len(result["offers"]) == 1
    offer = result["offers"][0]
    assert offer["port"]["market_id"] == 10 and offer["distance_ly"] == 120
    assert offer["quote"]["sell_price"] == 900 and offer["quote"]["buy_price"] == offer["quote"]["supply"] == 0
    assert offer["quote"]["observed_at"] == AT
    assert offer["quote"]["last_confirmed_at"] == "2026-11-06T07:30:00Z"
    assert offer["candidate"]["controlling_power"] == POWER
    assert offer["powerplay_guard"] == {
        "system_address": 1,
        "power": POWER,
        "controlling_power": POWER,
        "powerplay_state": "Fortified",
        "powers": None,
        "conflict_progress": None,
        "pp_activity": "reinforcement",
        "rare_acquisition_power_present": None,
        "eligibility": "eligible",
    }


def test_purchase_is_kept_if_no_buyer_or_if_buyer_has_bad_date(buyer_db):
    conn, _ = buyer_db
    conn.execute("UPDATE market_observations SET last_confirmed_at='2026-11-07T00:00:00Z' WHERE market_id=10")
    result = run(buyer_db)
    assert result["purchase"] is not None and result["offers"] == [] and result["leads"] == []
    assert result["coverage"]["complete"] is False


@pytest.mark.parametrize("mutation", ["changed_id", "different_system", "bad_stock", "not_catalogue"])
def test_purchase_must_be_exact_and_positively_rare(buyer_db, mutation):
    conn, purchase = buyer_db
    purchase = dict(purchase)
    if mutation == "changed_id":
        purchase["observation_id"] += 1
    elif mutation == "different_system":
        purchase["system_address"] = 1
    elif mutation == "bad_stock":
        conn.execute("UPDATE market_observations SET supply=0 WHERE market_id=20")
    else:
        conn.execute("UPDATE market_observations SET commodity='waterpurifiers' WHERE market_id=20")
        purchase["commodity"] = "waterpurifiers"
    result = run(buyer_db, purchase=purchase)
    assert result["purchase"] is None and not result["offers"]


def test_known_hostile_sale_and_excluded_market_not_proposed(buyer_db):
    conn, _ = buyer_db
    conn.execute(
        "UPDATE systems SET controlling_power='Edmund Mahon',powerplay_state='Exploited' WHERE system_address=1"
    )
    assert run(buyer_db)["offers"] == []
    conn.execute("UPDATE systems SET controlling_power=? WHERE system_address=1", (POWER,))
    result = run(buyer_db, selection=market_selection.Snapshot({1: frozenset({10})}, revision=1))
    assert result["offers"] == [] and result["purchase"] is not None


def test_unknown_powerplay_is_a_lead_not_an_eligible_offer(buyer_db):
    conn, _ = buyer_db
    conn.execute("UPDATE systems SET controlling_power=NULL,powerplay_state=NULL WHERE system_address=1")
    result = run(buyer_db)
    assert not result["offers"] and result["leads"][0]["eligibility"] == "unknown"


def test_purchase_conflicting_latest_quotes_is_refused(buyer_db):
    conn, _ = buyer_db
    conn.execute(
        "INSERT INTO market_observations(market_id,commodity,buy_price,sell_price,supply,demand,"
        "observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "VALUES(20,'soontillrelics',1,0,1,0,?,?,'test',1,'first')",
        (AT, AT),
    )
    assert run(buyer_db)["purchase"] is None


def test_checkpoint_interrupts_without_closing_callers_connection(buyer_db):
    conn, _ = buyer_db

    def stop():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        run(buyer_db, checkpoint=stop)
    assert conn.execute("SELECT 1").fetchone()[0] == 1


def test_observed_non_catalogue_rarity_is_not_fabricated(conn):
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_market_latest_buyer_commodity_date "
        "ON market_observations(commodity, observed_at DESC, market_id ASC, obs_id DESC) "
        "WHERE is_latest = 1 AND sell_price > 0"
    )
    native_fixture(conn)
    conn.execute("UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=1", (POWER,))
    obs = conn.execute("SELECT obs_id FROM market_observations WHERE market_id=11 AND is_latest=1").fetchone()[0]
    result = rare_buyer_discovery.read(
        conn,
        RULES,
        now=NATIVE_NOW,
        power=POWER,
        purchase={"market_id": 11, "system_address": 2, "commodity": "syntheticrare", "observation_id": obs},
        selected=native_ship(),
    )
    assert result["purchase"]["rarity_source"] == "observed"
    assert result["purchase"]["rarity"]["snapshot_ids"]
    assert len(result["offers"]) == 1


def test_prefix_truncation_and_display_limit_are_explicit(buyer_db):
    conn, _ = buyer_db
    for market in range(100, 135):
        port(conn, market, 1)
        quote(conn, market, stock=0, ask=0, bid=900, demand=100)
    result = run(buyer_db)
    assert result["coverage"]["truncated"] is True
    assert result["coverage"]["examined"] <= 32
    assert len(result["offers"]) + len(result["leads"]) <= 5


@pytest.mark.parametrize("status", ["invalid", "budget_exhausted"])
def test_catalogue_identifies_the_good_and_keeps_incomplete_native_coverage(buyer_db, monkeypatch, status):
    original = rare_buyer_discovery.MarketRarityReader.resolve_many

    def exhausted(reader, *args, **kwargs):
        result = list(original(reader, *args, **kwargs))
        result[0] = replace(result[0], rarity=MarketRarityEvidence(status=status))
        return tuple(result)

    monkeypatch.setattr(rare_buyer_discovery.MarketRarityReader, "resolve_many", exhausted)
    result = run(buyer_db)
    assert result["purchase"]["commodity_identity"]["status"] == "catalogue"
    assert result["coverage"]["identity_search_limited"]


def test_shared_rarity_budget_is_debited_across_purchases(buyer_db):
    shared = rare_buyer_discovery.SharedRarityBudget(RarityBudget(anchors=2))
    first = run(buyer_db, rarity_budget=shared)
    assert first["purchase"] is not None
    assert shared.anchors_used == 1
    second = run(buyer_db, rarity_budget=shared)
    assert second["purchase"]["commodity_identity"]["status"] == "catalogue"
    assert shared.anchors_used == 2
    limited = run(buyer_db, rarity_budget=shared)
    assert limited["purchase"]["commodity_identity"]["status"] == "catalogue"
    assert limited["coverage"]["identity_search_limited"] and shared.anchors_used == 2


def test_shared_budget_is_charged_even_if_rarity_read_raises(buyer_db, monkeypatch):
    shared = rare_buyer_discovery.SharedRarityBudget(RarityBudget(anchors=2))

    def interrupted(reader, *args, **kwargs):
        reader.usage.anchors = 1
        raise RuntimeError("interrupted")

    monkeypatch.setattr(rare_buyer_discovery.MarketRarityReader, "resolve_many", interrupted)
    with pytest.raises(RuntimeError, match="interrupted"):
        run(buyer_db, rarity_budget=shared)
    assert shared.anchors_used == 1


@pytest.mark.parametrize(
    "column,value",
    [
        ("observed_at", "2026-11-06T07:00:00"),
        ("observed_at", "2026-11-07T00:00:00Z"),
        ("last_confirmed_at", "2026-11-06T06:00:00Z"),
        ("last_confirmed_at", "2026-11-06T07:00:00"),
    ],
)
def test_bad_or_timezone_free_quote_dates_are_refused(buyer_db, column, value):
    conn, _ = buyer_db
    conn.execute(f"UPDATE market_observations SET {column}=? WHERE market_id=10", (value,))
    result = run(buyer_db)
    assert result["purchase"] is not None and not result["offers"]


@pytest.mark.parametrize("field", ["station_name", "system_name"])
def test_oversized_port_names_do_not_enter_result(buyer_db, field):
    conn, _ = buyer_db
    if field == "station_name":
        conn.execute("UPDATE stations SET station_name=? WHERE market_id=10", ("X" * 257,))
    else:
        conn.execute("UPDATE systems SET name=? WHERE system_address=1", ("X" * 257,))
    result = run(buyer_db)
    assert result["purchase"] is not None and not result["offers"]


def test_conflicting_current_buyer_quotes_are_refused(buyer_db):
    conn, _ = buyer_db
    conn.execute(
        "INSERT INTO market_observations(market_id,commodity,buy_price,sell_price,supply,demand,"
        "observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "VALUES(10,'soontillrelics',0,800,0,1,?,?,'test',1,'first')",
        (AT, AT),
    )
    result = run(buyer_db)
    assert result["purchase"] is not None and not result["offers"]


def test_disjoint_buyer_queues_share_the_physical_proof_budget(conn):
    from emerit import rare_identity
    from emerit.records import MarketItem
    from emerit.storage import repo
    from tests.test_rare_origin_window_20261104 import _snapshot

    purchases = [(100 + n, f"rare{n:02d}") for n in range(16)]
    for index, (_seller, symbol) in enumerate(purchases):
        for n in range(5):
            market = 1000 + index * 5 + n
            repo.upsert_market(conn, market, "Buyer", f"Port {market}", False, AT, "synthetic")
            repo.record_public_market_observations(
                conn, market, AT, None, "eddn", [MarketItem(symbol, 500, 0, 0, 0)], None
            )
            _snapshot(conn, market, AT, entries=[{"Name": symbol, "Rare": n == 0}], nonce=n)
    for order in (purchases, reversed(purchases)):
        budget = rare_buyer_discovery.SharedRarityBudget().share(2)
        batch = rare_buyer_discovery.read_identities(conn, order, NOW, budget, lambda: None)
        assert all(rare_identity.resolve(symbol, batch.evidence) is not None for _, symbol in purchases)
        assert budget.payloads_used <= budget.limit.payloads
