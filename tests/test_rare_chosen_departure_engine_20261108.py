# SPDX-License-Identifier: GPL-3.0-or-later
"""A chosen rare departure resolves on the plan's guarded snapshot."""

import pytest

from emerit import rare_nearby, rare_remote_search
from emerit.app import engine as engine_module
from emerit.storage import db
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import owner as owner


def chosen(engine, name, **options):
    return engine.rare_circuit_plan(
        None,
        request=("chosen", name, 7),
        context_stamp=engine.rare_circuit_context_stamp,
        chosen_departure=name,
        include_remote=True,
        **options,
    )


def test_chosen_name_and_search_share_the_transaction_and_echo_identity(owner, monkeypatch):
    engine, _settings, requests = _prepare(owner)
    original_resolver = rare_nearby._resolve_center
    opened = []

    def resolve(conn, name, *, checkpoint):
        opened.append((conn, conn.in_transaction))
        return original_resolver(conn, name, checkpoint=checkpoint)

    def remote(conn, _rules, **kwargs):
        assert conn is opened[0][0]
        assert conn.in_transaction and opened[0][1]
        assert kwargs["departure_address"] == 1
        assert kwargs["hypothetical_departure"] is True
        return {"status": "empty", "coverage": {"complete": False}}

    monkeypatch.setattr(rare_nearby, "_resolve_center", resolve)
    monkeypatch.setattr(rare_remote_search, "read", remote)
    before = tuple(requests)
    result = chosen(engine, " tArGeT ")
    assert result["address"] == 1
    assert result["chosen_departure"] == "Target"
    assert result["chosen_departure_coordinates"] == (0.0, 0.0, 0.0)
    assert result["buyer_name_unique"] is None
    assert result["request"] == ("chosen", " tArGeT ", 7)
    assert result["context_stamp"] == engine.rare_circuit_context_stamp
    assert result["remote_plan"]["status"] == "empty"
    assert tuple(requests) == before


def test_ordinary_sheet_does_not_pass_hypothetical_mode(owner, monkeypatch):
    engine, _settings, _requests = _prepare(owner)
    seen = []

    def remote(_conn, _rules, **kwargs):
        seen.append(kwargs)
        return {"status": "empty"}

    monkeypatch.setattr(rare_remote_search, "read", remote)
    result = engine.rare_circuit_plan(
        1, request=("sheet",), context_stamp=engine.rare_circuit_context_stamp, include_remote=True
    )
    assert "chosen_departure" not in result
    assert "hypothetical_departure" not in seen[0]


@pytest.mark.parametrize(
    ("base", "expected"),
    [
        ({"system_address": 1, "system_name": "Target"}, True),
        ({"system_address": 1, "system_name": "TARGET"}, False),
        ({"system_address": 2, "system_name": "Target"}, False),
        ({"system_address": 1}, None),
    ],
)
def test_buyer_copy_name_requires_canonical_unique_snapshot_identity(owner, monkeypatch, base, expected):
    engine, _settings, _requests = _prepare(owner)
    base = {**base, "market_id": 10}
    origin = {"market_id": 11, "system_address": 2}

    def port_quote(port):
        return {"port": port, "quote": {"market_id": port["market_id"], "obs_id": 1, "commodity": "synthetic"}}

    offer = {**port_quote(base), "powerplay_guard": {"system_address": base["system_address"]}}
    monkeypatch.setattr(
        rare_remote_search,
        "read",
        lambda *_args, **_kwargs: {
            "status": "conditional",
            "best": {
                "purchase": port_quote(origin),
                "offer": offer,
                "circuit": {"buy_port": origin, "base": base},
            },
        },
    )
    assert chosen(engine, "Target")["buyer_name_unique"] is expected


def test_unknown_and_ambiguous_names_remain_distinct_refusals(owner):
    engine, settings, _requests = _prepare(owner)
    with pytest.raises(rare_nearby.SearchFailure, match="^center_unknown$"):
        chosen(engine, "Not a system")
    conn = db.connect(settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "INSERT INTO systems(system_address,name,x,y,z,first_seen_at,last_seen_at) "
            "VALUES(999999,'TARGET',1,2,3,'2026-09-14T18:00:00Z','2026-09-14T18:00:00Z')"
        )
        conn.execute("COMMIT")
    finally:
        conn.close()
    with pytest.raises(rare_nearby.SearchFailure, match="^center_ambiguous$"):
        chosen(engine, "Target")


@pytest.mark.parametrize("name", ["", "   ", "x" * 257, True, 7])
def test_invalid_chosen_name_is_refused_before_read(owner, monkeypatch, name):
    engine, _settings, _requests = _prepare(owner)
    monkeypatch.setattr(engine, "_read", lambda: pytest.fail("invalid choice opened database"))
    with pytest.raises(ValueError, match="Invalid chosen departure"):
        chosen(engine, name)


def test_changed_center_while_reading_rejects_the_packet(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    original = rare_nearby._resolve_center

    def changed(conn, name, *, checkpoint):
        center = original(conn, name, checkpoint=checkpoint)
        writer = db.connect(settings.db_path)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE systems SET x=x+1 WHERE system_address=1")
            writer.execute("COMMIT")
        finally:
            writer.close()
        return center

    monkeypatch.setattr(rare_nearby, "_resolve_center", changed)
    with pytest.raises(engine_module.RareReadVersionChanged):
        chosen(engine, "Target")
