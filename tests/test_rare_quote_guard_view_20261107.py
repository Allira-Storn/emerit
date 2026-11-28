"""Exact remote quote guards share the synthetic guide's read snapshot."""

import sqlite3
from pathlib import Path

import pytest

from emerit.app import views
from emerit.storage import db
from tests.test_rare_buyer_discovery import POWER
from tests.test_rare_buyer_discovery import buyer_db as buyer_db
from tests.test_rare_buyer_discovery import run as discover_buyers
from tests.test_rare_catalogue_plan import AT, NOW, RULES, quote, setup
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import owner as owner


@pytest.fixture
def quotes(conn):
    setup(conn)
    quote(conn, 10, stock=0, ask=0, bid=900, demand=100)
    rows = conn.execute(
        "SELECT obs_id,market_id,commodity,buy_price,sell_price,supply,demand,observed_at,last_confirmed_at,source "
        "FROM market_observations WHERE is_latest=1 ORDER BY market_id"
    ).fetchall()
    return conn, dict(rows[1]), dict(rows[0])


def _guide(conn, monkeypatch, guard=None, **options):
    monkeypatch.setattr(views, "_guide_view", lambda *_args, **_kwargs: {})
    return views.guide_view(
        conn,
        None,
        None,
        1,
        "Synthetic",
        NOW,
        local_context={},
        **({"remote_purchase_guard": guard} if guard is not None else {}),
        **options,
    )


def test_guard_checks_both_exact_quotes(quotes, monkeypatch):
    conn, purchase, sale = quotes
    result = _guide(conn, monkeypatch, {"purchase": purchase, "sale": sale})["remote_purchase_guard"]
    assert result["purchase"] == {
        "status": "unchanged",
        "identity": {"market_id": 20, "commodity": "soontillrelics", "obs_id": purchase["obs_id"]},
    }
    assert result["sale"]["status"] == "unchanged" and result["sale"]["identity"]["market_id"] == 10


@pytest.mark.parametrize("field,value", [("supply", 0), ("buy_price", 101), ("source", "new-source")])
def test_conflicting_fresh_values_change_only_the_matching_quote(quotes, monkeypatch, field, value):
    conn, purchase, sale = quotes
    conn.execute(f"UPDATE market_observations SET {field}=? WHERE obs_id=?", (value, purchase["obs_id"]))
    result = _guide(conn, monkeypatch, {"purchase": purchase, "sale": sale})["remote_purchase_guard"]
    assert result["purchase"]["status"] == "changed" and result["sale"]["status"] == "unchanged"


def test_new_observation_identity_counts_as_changed(quotes, monkeypatch):
    conn, purchase, _ = quotes
    quote(conn, 20, stock=0, ask=100, at="2026-11-06T07:30:00Z")
    result = _guide(conn, monkeypatch, {"purchase": purchase})["remote_purchase_guard"]
    assert result["purchase"]["status"] == "changed" and "sale" not in result


def test_duplicate_and_missing_current_quotes_are_unknown(quotes, monkeypatch):
    conn, purchase, sale = quotes
    conn.execute(
        "INSERT INTO market_observations(market_id,commodity,buy_price,sell_price,supply,demand,"
        "observed_at,last_confirmed_at,source,is_latest,change_kind) "
        "VALUES(20,'soontillrelics',100,0,1,0,?,?,'test',1,'first')",
        (AT, AT),
    )
    conn.execute("UPDATE market_observations SET is_latest=0 WHERE market_id=10")
    result = _guide(conn, monkeypatch, {"purchase": purchase, "sale": sale})["remote_purchase_guard"]
    assert result["purchase"]["status"] == result["sale"]["status"] == "unknown"


def test_sql_error_and_bad_identity_fail_closed():
    class Broken:
        def execute(self, *_args):
            raise sqlite3.OperationalError("synthetic error")

    quote_data = {
        "obs_id": 1,
        "market_id": 2,
        "commodity": "synthetic",
        "buy_price": 1,
        "sell_price": 1,
        "supply": 1,
        "demand": 1,
        "observed_at": AT,
        "last_confirmed_at": AT,
        "source": "synthetic",
    }
    assert views._remote_quote_guard(Broken(), quote_data, NOW)["status"] == "unknown"
    assert views._remote_quote_guard(Broken(), {**quote_data, "market_id": True}, NOW) == {
        "status": "unknown",
        "identity": None,
    }
    assert views._remote_quote_guard(Broken(), {**quote_data, "market_id": 1 << 63}, NOW) == {
        "status": "unknown",
        "identity": None,
    }


def test_no_option_invokes_no_guard(quotes, monkeypatch):
    conn, _purchase, _sale = quotes
    monkeypatch.setattr(views, "_remote_quote_guard", lambda *_: pytest.fail("unexpected guard read"))
    monkeypatch.setattr(views, "_remote_powerplay_guard", lambda *_: pytest.fail("unexpected Powerplay guard read"))
    assert _guide(conn, monkeypatch) == {}


def test_quote_guard_uses_same_wal_snapshot_as_guide(quotes, monkeypatch):
    conn, purchase, _ = quotes
    conn.commit()
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    writer = db.connect(Path(db_path))

    def guide_with_concurrent_commit(*_args, **_kwargs):
        assert (
            conn.execute("SELECT supply FROM market_observations WHERE obs_id=?", (purchase["obs_id"],)).fetchone()[0]
            == 600
        )
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE market_observations SET supply=0 WHERE obs_id=?", (purchase["obs_id"],))
        writer.execute("COMMIT")
        return {}

    monkeypatch.setattr(views, "_guide_view", guide_with_concurrent_commit)
    try:
        result = views.guide_view(
            conn, None, None, 1, "Synthetic", NOW, local_context={}, remote_purchase_guard={"purchase": purchase}
        )
        assert result["remote_purchase_guard"]["purchase"]["status"] == "unchanged"
        assert (
            conn.execute("SELECT supply FROM market_observations WHERE obs_id=?", (purchase["obs_id"],)).fetchone()[0]
            == 0
        )
    finally:
        writer.close()


@pytest.mark.parametrize(
    "confirmed,expected",
    [
        ("2026-11-06T07:30:00Z", "unchanged"),
        ("2026-11-06T06:30:00Z", "unknown"),
        ("2026-11-07T07:30:00Z", "unknown"),
        ("2026-11-06T07:30:00", "unknown"),
    ],
)
def test_confirmation_advance_is_not_quote_change(quotes, monkeypatch, confirmed, expected):
    conn, purchase, _ = quotes
    conn.execute("UPDATE market_observations SET last_confirmed_at=? WHERE market_id=20", (confirmed,))
    assert _guide(conn, monkeypatch, {"purchase": purchase})["remote_purchase_guard"]["purchase"]["status"] == expected


def test_engine_guide_receives_only_opted_in_guard(owner, monkeypatch):
    from emerit.app import engine as engine_module

    engine, settings, _requests = _prepare(owner)
    conn = db.connect(settings.db_path)
    try:
        conn.execute(
            "UPDATE systems SET powerplay_state='Fortified',controlling_power=? WHERE system_address=1", (POWER,)
        )
        row = conn.execute(
            "SELECT obs_id,market_id,commodity,buy_price,sell_price,supply,demand,observed_at,last_confirmed_at,source "
            "FROM market_observations WHERE market_id=11 AND is_latest=1"
        ).fetchone()
        purchase = dict(row)
    finally:
        conn.close()
    guarded = engine.guide(1, "Target", allow_enrichment=False, remote_purchase_guard={"purchase": purchase})
    assert guarded["remote_purchase_guard"]["purchase"]["status"] == "unchanged"
    ordinary = engine.guide(1, "Target", allow_enrichment=False)
    assert "remote_purchase_guard" not in ordinary
    tokens = iter((1, 2))
    monkeypatch.setattr(engine_module, "_effort_read_token", lambda _conn: next(tokens))
    pp_guard = {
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
    changed = engine.guide(
        1,
        "Target",
        allow_enrichment=False,
        remote_purchase_guard={"purchase": purchase, "powerplay": pp_guard},
    )
    assert changed["remote_purchase_guard"]["purchase"]["status"] == "unknown"
    assert changed["remote_purchase_guard"]["powerplay"]["status"] == "unknown"


def test_powerplay_change_is_detected_without_quote_change(buyer_db, monkeypatch):
    conn, _purchase = buyer_db
    original = discover_buyers(buyer_db)
    proof = original["offers"][0]["powerplay_guard"]
    quote_a = original["purchase"]["quote"]
    quote_b = original["offers"][0]["quote"]
    monkeypatch.setattr(views, "_guide_view", lambda *_args, **_kwargs: {})

    def check():
        return views.guide_view(
            conn,
            None,
            RULES,
            1,
            "Synthetic",
            NOW,
            local_context={"power": POWER},
            remote_purchase_guard={"purchase": quote_a, "sale": quote_b, "powerplay": proof},
        )["remote_purchase_guard"]

    assert check()["powerplay"] == {"status": "unchanged", "identity": proof}
    conn.execute(
        "UPDATE systems SET controlling_power='Edmund Mahon',powerplay_state='Exploited' WHERE system_address=1"
    )
    result = check()
    assert result["powerplay"] == {"status": "changed", "identity": proof}
    assert result["purchase"]["status"] == result["sale"]["status"] == "unchanged"


def test_powerplay_guard_refuses_mismatched_power_and_fabricated_admission(buyer_db):
    conn, _purchase = buyer_db
    proof = discover_buyers(buyer_db)["offers"][0]["powerplay_guard"]
    assert views._remote_powerplay_guard(conn, proof, RULES, "Other power")["status"] == "unknown"
    fabricated = {**proof, "eligibility": "ineligible"}
    assert views._remote_powerplay_guard(conn, fabricated, RULES, POWER)["status"] == "unknown"


def test_powerplay_progress_points_do_not_invalidate_identical_admission(buyer_db):
    conn, _purchase = buyer_db
    conn.execute(
        "UPDATE systems SET conflict_progress=? WHERE system_address=1",
        ('[{"Power":"Arissa Lavigny-Duval","Progress":10}]',),
    )
    proof = discover_buyers(buyer_db)["offers"][0]["powerplay_guard"]
    conn.execute(
        "UPDATE systems SET conflict_progress=? WHERE system_address=1",
        ('[{"Power":"Arissa Lavigny-Duval","Progress":42}]',),
    )
    assert views._remote_powerplay_guard(conn, proof, RULES, POWER)["status"] == "unchanged"
    conn.execute("UPDATE systems SET powerplay_state='Stronghold' WHERE system_address=1")
    assert views._remote_powerplay_guard(conn, proof, RULES, POWER)["status"] == "changed"


def test_powerplay_presence_change_and_invalid_json_are_not_unchanged(buyer_db):
    conn, _purchase = buyer_db
    conn.execute(
        "UPDATE systems SET controlling_power=NULL,powerplay_state='Unoccupied',powers=?,conflict_progress=NULL "
        "WHERE system_address=1",
        ('["Arissa Lavigny-Duval"]',),
    )
    proof = discover_buyers(buyer_db)["offers"][0]["powerplay_guard"]
    conn.execute("UPDATE systems SET powers=? WHERE system_address=1", ('["Edmund Mahon"]',))
    assert views._remote_powerplay_guard(conn, proof, RULES, POWER)["status"] == "changed"
    conn.execute("UPDATE systems SET powers='{' WHERE system_address=1")
    assert views._remote_powerplay_guard(conn, proof, RULES, POWER)["status"] == "unknown"
    assert views._remote_powerplay_guard(conn, {**proof, "powers": "{"}, RULES, POWER)["status"] == "unknown"


def test_powerplay_guard_shares_wal_snapshot(buyer_db, monkeypatch):
    conn, _purchase = buyer_db
    proof = discover_buyers(buyer_db)["offers"][0]["powerplay_guard"]
    conn.commit()
    writer = db.connect(Path(conn.execute("PRAGMA database_list").fetchone()[2]))

    def guide_with_concurrent_powerplay(*_args, **_kwargs):
        conn.execute("SELECT powerplay_state FROM systems WHERE system_address=1").fetchone()
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE systems SET controlling_power='Edmund Mahon' WHERE system_address=1")
        writer.execute("COMMIT")
        return {}

    monkeypatch.setattr(views, "_guide_view", guide_with_concurrent_powerplay)
    try:
        result = views.guide_view(
            conn,
            None,
            RULES,
            1,
            "Synthetic",
            NOW,
            local_context={"power": POWER},
            remote_purchase_guard={"powerplay": proof},
        )
        assert result["remote_purchase_guard"]["powerplay"]["status"] == "unchanged"
        assert views._remote_powerplay_guard(conn, proof, RULES, POWER)["status"] == "changed"
    finally:
        writer.close()
