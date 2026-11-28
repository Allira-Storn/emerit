# SPDX-License-Identifier: GPL-3.0-or-later
"""Dated fleet display remains usable independently of unrelated database writes."""

from copy import deepcopy

import pytest

from emerit import activity_scenario_present, fleet, rare_local, ship_activity_estimates
from emerit.app import engine as engine_module
from emerit.storage import db
from tests.test_advice_fleet_reader import read
from tests.test_advice_fleet_readmission_qt import _commit_after_release
from tests.test_advice_fleet_readmission_qt import pending as pending
from tests.test_fleet import NOW, add, base, outfit
from tests.test_rare_circuit_reader import _prepare
from tests.test_ship_roles_engine import owner as owner


def test_unrelated_commit_keeps_coherent_dated_inventory(owner, monkeypatch):
    engine, settings, _requests = _prepare(owner)
    opened, closed = _commit_after_release(engine, settings, monkeypatch, every=True)
    result = read(engine)
    assert result["fleet"]["selected"]["capacity"] == 20
    assert opened == closed == [1]
    with monkeypatch.context() as guard:
        guard.setattr(engine, "_read", lambda: pytest.fail("cached inventory opened SQLite"))
        cached = engine.advice_fleet(request=("other-sheet",), context_stamp=engine.advice_fleet_context_stamp)
    assert cached["request"] == ("other-sheet",)
    assert cached["fleet"] == result["fleet"] and cached["computed_at"] == result["computed_at"]
    cached["fleet"]["ships"].clear()
    assert read(engine)["fleet"]["ships"]


def test_committed_fleet_revision_reloads_updated_equipment(owner):
    engine, settings, _requests = _prepare(owner)
    before = read(engine)
    connection = db.connect(settings.db_path)
    try:
        rows = add(connection, [("Loadout", outfit(capacity=456))], start=20, line_start=20)
    finally:
        connection.close()
    engine._on_fleet_committed(rows)
    after = read(engine)
    assert before["fleet"]["selected"]["capacity"] == 20
    assert after["fleet"]["selected"]["capacity"] == 456
    assert before["context_stamp"] != after["context_stamp"]


def test_light_inventory_does_not_decode_reference_history(conn, monkeypatch):
    add(conn, base() + [("Loadout", outfit(capacity=100 + i)) for i in range(300)])
    from emerit.rules import load_rules

    normal = fleet.load(conn, load_rules(), NOW)
    assert len(normal["selected"]["admissible_loadout_ids"]) == 256
    monkeypatch.setattr(fleet, "MAX_READ_BYTES", 5000)
    assert fleet.load(conn, load_rules(), NOW)["reasons"] == ["read_budget_exceeded"]
    light = fleet.load(conn, load_rules(), NOW, reference_history=False)
    assert light["status"] == "received" and light["selected"]["capacity"] == 399
    assert len(light["selected"]["admissible_loadout_ids"]) == 1
    assert light["ships"] == normal["ships"]


def test_initial_transient_failure_recovers_without_another_fleet_event(pending, monkeypatch):
    engine, _settings, main, _app, compute, receive = pending
    sheet = main.consulted
    original = engine.advice_fleet
    calls = []

    def temporary(**kwargs):
        calls.append(kwargs)
        raise engine_module.AdviceFleetReadInvalidated("Synthetic writer wait")

    monkeypatch.setattr(engine, "advice_fleet", temporary)
    receive(compute())
    assert len(calls) == 2 and sheet._fleet_retry_timer.isActive()
    notice = sheet.fleet_selector.notice.text()
    for _ in range(4):
        sheet.sync_advice_fleet()
    assert main.fleet_requests == []
    monkeypatch.setattr(engine, "advice_fleet", original)
    sheet._fleet_retry_timer.stop()
    sheet._retry_advice_fleet()
    assert sheet.fleet_selector.notice.text() == notice
    _name, retry, receive_retry = main.fleet_requests.pop()
    receive_retry(retry())
    assert sheet.fleet_selector.combo.count() == 2
    assert sheet._fleet_failed is None and sheet._fleet_retry_count == 0


def test_transient_retries_are_bounded_and_keep_received_choices(pending, monkeypatch):
    engine, _settings, main, _app, compute, receive = pending
    sheet = main.consulted
    receive(compute())
    snapshot = deepcopy(sheet._fleet_snapshot)
    engine.select_estimate_ship(tuple(snapshot["ships"][0]["key"]))
    sheet.sync_advice_fleet()
    _name, compute, receive = main.fleet_requests.pop()

    def temporary(**_kwargs):
        raise engine_module.AdviceFleetReadInvalidated("Synthetic writer wait")

    monkeypatch.setattr(engine, "advice_fleet", temporary)
    receive(compute())
    for _ in range(3):
        assert sheet._fleet_retry_timer.isActive()
        sheet._fleet_retry_timer.stop()
        sheet._retry_advice_fleet()
        _name, compute, receive = main.fleet_requests.pop()
        receive(compute())
        assert sheet._fleet_snapshot == snapshot
    assert sheet._fleet_retry_count == 3 and not sheet._fleet_retry_timer.isActive()
    sheet.sync_advice_fleet()
    assert main.fleet_requests == []


def test_historical_name_is_from_its_loadout_and_not_part_of_travel_signature():
    payload = outfit(37, name="Recorded ship") | {"ShipIdent": "REC-37"}
    profile = rare_local._profile(payload, 17, "2026-11-04T22:55:18+00:00")
    renamed = rare_local._profile(payload | {"ShipName": "Other name"}, 18, "2026-11-05T00:00:00+00:00")
    assert profile["travel_signature"] == renamed["travel_signature"]
    facts = {
        "proposal": {"group_id": "group"},
        "groups": [
            {
                "group_id": "group",
                "context": profile,
                "ship_id": 37,
                "commodity": "soontillrelics",
                "quantity": 80,
                "first_at": "2026-11-04T22:55:18+00:00",
                "last_at": "2026-11-04T22:55:18+00:00",
                "source_loadout_ids": [17],
            }
        ],
    }
    reference = ship_activity_estimates._rare_personal_reference(facts)
    text = activity_scenario_present._personal_reference_source({"personal_reference": reference})
    assert "Recorded ship" in text and "REC-37" in text
    assert "vaisseau 37" not in text and "→" not in text
    assert "80" in text
