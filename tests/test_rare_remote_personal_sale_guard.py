"""A personal price remains separate from a community market observation."""

import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from emerit import trials
from emerit.app import views
from emerit.storage import repo
from tests.test_rare_local import ADDRESS, NOW, POWER
from tests.test_rare_local_multi_b_20261107 import _prepare, _read


@pytest.fixture
def personal(conn):
    _prepare(conn)
    facts = _read(conn, addresses=(ADDRESS,))["facts_by_system"][ADDRESS]
    lot = next(item for item in facts["lots"] if item.get("native_sale_quote"))
    quote = lot["native_sale_quote"]
    proof = facts["forecast_sale_proofs"][quote["sale_event_id"]]
    path = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    stat = Path(path).stat()
    current = {"source_revision": 12, "personal_revision": 34, "ready": True}
    return conn, {
        "quote": quote,
        "scope": facts["forecast_sale_scopes"][quote["sale_event_id"]],
        "system_address": ADDRESS,
        "proof": proof,
        "current_personal": current,
        "receipt": {
            "version": "rare_personal_1",
            "database_identity": (stat.st_dev, stat.st_ino),
            "database_generation": conn.execute("PRAGMA data_version").fetchone()[0],
            "source_revision": current["source_revision"],
            "personal_revision": current["personal_revision"],
            "fingerprint": repo.get_meta(conn, trials.META_KEY),
            "power": POWER,
            "ship_key": ("ship", proof["scope"], 1, 2),
            "observed_at": NOW.isoformat(),
        },
    }


def test_exact_native_sale_is_guarded_without_exposing_scope(personal):
    conn, guard = personal
    result = views._remote_native_sale_guard(conn, guard, NOW, power=POWER)
    assert result == {
        "status": "unchanged",
        "identity": {key: guard["quote"][key] for key in ("sale_event_id", "market_id", "commodity")},
    }
    assert guard["scope"] not in str(result)


@pytest.mark.parametrize("field", ["scope", "market", "price", "timestamp", "system"])
def test_changed_personal_price_identity_is_not_confirmed(personal, field):
    conn, original = personal
    guard = deepcopy(original)
    if field == "scope":
        guard["scope"] = "b" * 64
    elif field == "market":
        guard["quote"]["market_id"] += 1
    elif field == "price":
        guard["quote"]["price"] += 1
    elif field == "timestamp":
        guard["quote"]["observed_at"] = "2026-09-14T01:00:00+00:00"
    else:
        guard["system_address"] += 1
    assert views._remote_native_sale_guard(conn, guard, NOW, power=POWER)["status"] == "unknown"


def test_missing_or_unavailable_native_sale_is_unknown(personal):
    conn, original = personal
    guard = deepcopy(original)
    guard["quote"]["sale_event_id"] += 1_000_000
    assert views._remote_native_sale_guard(conn, guard, NOW, power=POWER)["status"] == "unknown"
    guard["scope"] = None
    assert views._remote_native_sale_guard(conn, guard, NOW, power=POWER)["status"] == "unknown"


@pytest.mark.parametrize("mutation", ["duplicate", "nonfinite", "stolen", "blackmarket", "dock", "generation"])
def test_partial_price_guard_never_confirms_unread_context(personal, mutation):
    conn, guard = personal
    sale_id = guard["quote"]["sale_event_id"]
    if mutation == "generation":
        guard["current_personal"]["ready"] = False
    elif mutation == "dock":
        row = conn.execute(
            "SELECT event_id,payload FROM journal_events WHERE event='Docked' AND event_id < ? "
            "ORDER BY event_id DESC LIMIT 1",
            (sale_id,),
        ).fetchone()
        assert row is not None
        body = json.loads(row["payload"])
        assert body.get("MarketID") == guard["quote"]["market_id"]
        body["StationType"] = "FleetCarrier"
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(body), row["event_id"]))
        conn.commit()
    else:
        row = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (sale_id,)).fetchone()
        body = json.loads(row["payload"])
        if mutation == "stolen":
            body["StolenGoods"] = True
        elif mutation == "blackmarket":
            body["BlackMarket"] = True
        elif mutation == "nonfinite":
            body["UnrelatedField"] = float("nan")
        raw = json.dumps(body)
        if mutation == "duplicate":
            raw = raw.replace('"SellPrice":', '"SellPrice": 1, "SellPrice":', 1)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (raw, sale_id))
        conn.commit()
    # This reader has no complete docking, legality or derived-generation proof.
    assert views._remote_native_sale_guard(conn, guard, NOW, power=POWER)["status"] == "unknown"


def test_boolean_native_price_never_confirms(personal):
    conn, original = personal
    guard = deepcopy(original)
    guard["quote"]["price"] = 1
    guard["proof"]["price"] = 1

    class Cursor:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

        def fetchmany(self, size):
            assert size == 2
            return [self.row]

    class BooleanPrice:
        def execute(self, query, params=()):
            if not query.startswith("SELECT j.event,j.timestamp"):
                return conn.execute(query, params)
            row = dict(conn.execute(query, params).fetchone())
            body = json.loads(row["payload"])
            body["SellPrice"] = True
            body["TotalSale"] = body["Count"]
            row["total_sale"] = body["Count"]
            row["payload"] = json.dumps(body)
            return Cursor(row)

    assert views._remote_native_sale_guard(BooleanPrice(), guard, NOW, power=POWER)["status"] == "unknown"


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_proof",
        "wrong_proof_sale",
        "boolean_proof_sale",
        "wrong_proof_scope",
        "wrong_database",
        "wrong_fingerprint",
        "source_revision",
        "personal_revision",
        "boolean_revision",
        "wrong_ship_scope",
        "wrong_power",
        "future_receipt",
        "missing_ready",
    ],
)
def test_personal_receipt_must_match_its_current_owner(personal, mutation):
    conn, original = personal
    guard = deepcopy(original)
    if mutation == "missing_proof":
        del guard["proof"]
    elif mutation == "wrong_proof_sale":
        guard["proof"]["sale_event_id"] += 1
    elif mutation == "boolean_proof_sale":
        guard["proof"]["sale_event_id"] = True
    elif mutation == "wrong_proof_scope":
        guard["proof"]["scope"] = "b" * 64
    elif mutation == "wrong_database":
        dev, ino = guard["receipt"]["database_identity"]
        guard["receipt"]["database_identity"] = (dev, ino + 1)
    elif mutation == "wrong_fingerprint":
        guard["receipt"]["fingerprint"] += "changed"
    elif mutation in {"source_revision", "personal_revision"}:
        guard["current_personal"][mutation] += 1
    elif mutation == "boolean_revision":
        guard["current_personal"]["source_revision"] = True
    elif mutation == "wrong_ship_scope":
        guard["receipt"]["ship_key"] = ("ship", "b" * 64, 1, 2)
    elif mutation == "wrong_power":
        guard["receipt"]["power"] = "Other Power"
    elif mutation == "future_receipt":
        guard["receipt"]["observed_at"] = "2099-01-01T00:00:00Z"
    else:
        del guard["current_personal"]["ready"]
    assert views._remote_native_sale_guard(conn, guard, NOW, power=POWER)["status"] == "unknown"


@pytest.mark.parametrize("kind", ["duplicate", "nonfinite", "unknown_station", "mobile_station", "wrong_scope"])
def test_personal_dock_proof_must_remain_admissible(personal, kind):
    conn, guard = personal
    dock = guard["proof"]["dock_event_id"]
    row = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (dock,)).fetchone()
    body = json.loads(row["payload"])
    if kind == "unknown_station":
        body["StationType"] = "UnrecognisedSyntheticStation"
    elif kind == "mobile_station":
        body["StationType"] = "StationMegaShip"
    elif kind == "nonfinite":
        body["Unused"] = float("nan")
    raw = json.dumps(body)
    if kind == "duplicate":
        raw = raw.replace('"MarketID":', '"MarketID": 1, "MarketID":', 1)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (raw, dock))
    if kind == "wrong_scope":
        conn.execute("UPDATE journal_events SET commander_scope=? WHERE event_id=?", ("b" * 64, dock))
    conn.commit()
    assert views._remote_native_sale_guard(conn, guard, NOW, power=POWER)["status"] == "unknown"


def test_personal_sale_changed_is_reported_only_with_matching_receipt(personal):
    conn, guard = personal
    sale = guard["quote"]["sale_event_id"]
    row = conn.execute("SELECT payload FROM journal_events WHERE event_id=?", (sale,)).fetchone()
    body = json.loads(row["payload"])
    body["SellPrice"] += 1
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE journal_events SET payload=? WHERE event_id=?", (json.dumps(body), sale))
    conn.commit()
    result = views._remote_native_sale_guard(conn, guard, NOW, power=POWER)
    assert result["status"] == "changed"
    assert result["identity"] == {key: guard["quote"][key] for key in ("sale_event_id", "market_id", "commodity")}


def test_duplicate_derived_sales_never_confirm_personal_quote(personal):
    conn, guard = personal

    class DuplicateCursor:
        def __init__(self, cursor):
            self.row = dict(cursor.fetchone())

        def fetchone(self):
            return self.row

        def fetchmany(self, size):
            assert size == 2
            other = dict(self.row)
            other["total_sale"] += 1
            return [self.row, other]

    class DuplicateSale:
        def execute(self, query, params=()):
            cursor = conn.execute(query, params)
            return DuplicateCursor(cursor) if query.startswith("SELECT j.event,j.timestamp") else cursor

    # The proxy substitutes only the join result; no derived table is written.
    assert views._remote_native_sale_guard(DuplicateSale(), guard, NOW, power=POWER)["status"] == "unknown"


def test_other_connection_does_not_compare_unrelated_data_version_numbers(personal):
    conn, guard = personal
    path = next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")
    with sqlite3.connect(path) as other:
        other.row_factory = sqlite3.Row
        before = other.execute("PRAGMA data_version").fetchone()[0]
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE systems SET name='Synthetic unrelated change' WHERE system_address=?", (ADDRESS,))
        conn.commit()
        after = other.execute("PRAGMA data_version").fetchone()[0]
        assert after != before
        guard["receipt"]["database_generation"] = 987654321
        assert views._remote_native_sale_guard(other, guard, NOW, power=POWER)["status"] == "unchanged"
