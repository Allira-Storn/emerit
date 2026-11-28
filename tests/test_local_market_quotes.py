# SPDX-License-Identifier: GPL-3.0-or-later
"""Only a validated local snapshot opts into first priced zero-activity quotes."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from emerit import markets
from emerit.journal.market_snapshot import snapshot_ops
from emerit.records import MarketItem
from emerit.storage import repo

AT = "2026-10-19T11:00:00Z"
NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


def snapshot(at=AT, *, price=110_000, demand=0, stock=0):
    return {
        "timestamp": at,
        "event": "Market",
        "MarketID": 341,
        "StarSystem": "Synthetic",
        "StationName": "Synthetic refinery",
        "StationType": "Coriolis",
        "Items": [
            {
                "Name": "$thortveitite_name;",
                "SellPrice": price,
                "BuyPrice": 140_000,
                "Demand": demand,
                "Stock": stock,
                "DemandBracket": 0,
                "StockBracket": 0,
            }
        ],
    }


def apply_snapshot(conn, data):
    raw = json.dumps(data).encode()
    repo.apply_many(conn, snapshot_ops(raw, data, "journal:Market", None))


def test_first_trusted_zero_quote_is_payable_before_and_after_loading(conn):
    apply_snapshot(conn, snapshot())
    row = conn.execute("SELECT * FROM market_observations").fetchone()
    assert (row["commodity"], row["sell_price"], row["demand"], row["supply"], row["source"]) == (
        "thortveitite",
        110_000,
        0,
        0,
        "local",
    )
    assert row["observed_at"] == row["last_confirmed_at"] == AT and row["change_kind"] == "first"
    stations, listings, _silent = markets.system_markets(conn, 341, snapshot()["StarSystem"])
    empty = markets.board(stations, listings, now=NOW, max_age_hours=720, required_pad="L")
    held = markets.board(stations, listings, now=NOW, max_age_hours=720, required_pad="L", hold={"thortveitite": 5})
    assert len(empty) == 1 and empty[0].hold == 0 and empty[0].sell == held[0].sell
    assert len(held) == 1 and held[0].hold == 5
    assert held[0].sell.price == 110_000 and held[0].sell.no_demand is True
    assert held[0].sell.seen_at == AT and held[0].buy is None


@pytest.mark.parametrize("source", ["local", "spansh", "eddn", "ardent"])
def test_all_direct_defaults_still_skip_initial_zero_activity(conn, source):
    item = MarketItem("thortveitite", 110_000, 140_000, 0, 0)
    assert repo.record_market_observations(conn, 341, AT, None, source, [item], None) == (0, 0)
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 0


@pytest.mark.parametrize("source", ["spansh", "eddn", "ardent"])
def test_nonlocal_opt_in_refuses_before_any_sql_mutation(conn, source):
    item = MarketItem("thortveitite", 110_000, 140_000, 0, 0, mean_price=50_000)
    with pytest.raises(ValueError, match="trusted local"):
        repo.record_market_observations(conn, 341, AT, None, source, [item], None, retain_initial_quotes=True)
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM commodity_means").fetchone()[0] == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("price", None),
        ("price", 0),
        ("price", -1),
        ("price", True),
        ("price", False),
        ("demand", None),
        ("demand", True),
        ("demand", False),
        ("stock", None),
        ("stock", True),
        ("stock", False),
    ],
)
def test_invalid_or_missing_local_values_do_not_become_zero_quote(conn, field, value):
    apply_snapshot(conn, snapshot(**{field: value}))
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 0


@pytest.mark.parametrize("field", ["sell_price", "demand", "supply"])
@pytest.mark.parametrize("value", [True, False])
def test_storage_opt_in_also_rejects_boolean_fields_before_any_mutation(conn, field, value):
    item = MarketItem("thortveitite", 110_000, 140_000, 0, 0, mean_price=50_000)
    setattr(item, field, value)
    assert repo.record_local_market_observations(conn, 341, AT, [item]) == (0, 0)
    assert conn.execute("SELECT count(*) FROM market_observations").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM commodity_means").fetchone()[0] == 0


def test_local_confirmations_changes_and_late_quotes_keep_one_latest(conn):
    apply_snapshot(conn, snapshot())
    apply_snapshot(conn, snapshot())
    apply_snapshot(conn, snapshot("2026-10-19T11:30:00Z"))
    row = conn.execute("SELECT * FROM market_observations").fetchone()
    assert row["observed_at"] == AT and row["last_confirmed_at"] == "2026-10-19T11:30:00Z"
    apply_snapshot(conn, snapshot("2026-10-19T12:00:00Z", demand=20))
    apply_snapshot(conn, snapshot("2026-10-19T12:10:00Z"))
    apply_snapshot(conn, snapshot("2026-10-19T10:00:00Z", price=999_999))
    rows = conn.execute(
        "SELECT sell_price, demand, is_latest, change_kind FROM market_observations ORDER BY obs_id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        (110_000, 0, 0, "first"),
        (110_000, 20, 0, "change"),
        (110_000, 0, 1, "change"),
        (999_999, 0, 0, "late"),
    ]
    assert conn.execute("SELECT count(*) FROM market_snapshots").fetchone()[0] == 5
