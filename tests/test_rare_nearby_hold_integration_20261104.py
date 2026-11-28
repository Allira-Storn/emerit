# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic local-market, presentation and Qt witnesses for one cargo owner."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from emerit import activity_scenario_present, i18n, powerplay, rare_circuit_present, rare_ship_plan, sheet
from emerit.rare_plan_hint import OriginHint
from emerit.storage import db, repo
from tests.test_rare_basket_present import received_basket
from tests.test_rare_dedicated_lane_20261104 import pump_until
from tests.test_rare_dedicated_lane_20261104 import running as running
from tests.test_rare_nearby_plan_domain_20261104 import _hint, _hint_only_origin, _mask_with_recent_captures
from tests.test_rare_role_reader import context as role_context
from tests.test_rare_ship_plan import CANDIDATE, NOW, RULES, fixture, selected
from tests.test_ship_roles_engine import owner as owner


@pytest.fixture(autouse=True)
def frozen_business_time(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            moment = datetime(2026, 9, 14, 20, tzinfo=UTC)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(repo, "datetime", FixedDatetime)
    monkeypatch.setattr(repo, "now_iso", lambda: "2026-09-14T20:00:00Z")
    monkeypatch.setattr(powerplay, "datetime", FixedDatetime)
    monkeypatch.setattr(powerplay, "now_iso", lambda: "2026-09-14T20:00:00Z")


@pytest.fixture
def local_markets(conn):
    fixture(conn)
    _hint_only_origin(conn)
    _mask_with_recent_captures(conn)
    return conn


def _plan(conn, *, ship=None, nearby=False, role=None):
    arguments = (
        {"planning_context": role.planning, "source_dataset_id": role.source_dataset_id}
        if role is not None
        else {"selected": ship}
    )
    if nearby:
        arguments["nearby_hint"] = _hint(OriginHint(12, "hintrare", 3))
    return rare_ship_plan.load(conn, RULES, now=NOW, system_address=1, candidate=CANDIDATE, **arguments)


def _canonical(proposal, quantity):
    circuit = proposal["circuit"]
    assert proposal["quantity"] == circuit["quantity"] == quantity
    for key in ("purchase_credits", "sale_credits", "profit_credits"):
        assert proposal[key] == circuit["commercial"][key]
    assert proposal["status"] == circuit["status"]
    assert len(proposal["reasons"]) == len(set(proposal["reasons"]))
    if quantity == 10:
        assert (proposal["purchase_credits"], proposal["sale_credits"], proposal["profit_credits"]) == (
            1000,
            5000,
            4000,
        )
    elif quantity is None:
        assert all(proposal[key] is None for key in ("purchase_credits", "sale_credits", "profit_credits"))


@pytest.mark.parametrize(
    ("free", "occupied", "qualified", "scenario", "quantity", "inconsistent"),
    [
        (10, 10, True, "received_free_hold", 10, False),
        (10, None, True, "received_free_hold", 10, False),
        (10, 15, True, "inconsistent_current_hold", None, True),
        (21, None, True, "inconsistent_current_hold", None, True),
        (10, -1, True, "unknown_current_hold", None, False),
        (10, True, True, "unknown_current_hold", None, False),
        (10, "10", True, "unknown_current_hold", None, False),
        (10, 10, False, "unknown_current_hold", None, False),
    ],
)
def test_both_real_market_paths_use_the_same_canonical_hold(
    local_markets, free, occupied, qualified, scenario, quantity, inconsistent
):
    ship = selected(is_current=True, cargo_qualified=qualified, free_capacity=free, cargo_count=occupied)
    plain = _plan(local_markets, ship=ship)
    extended = _plan(local_markets, ship=ship, nearby=True)
    assert plain["scenario"] == extended["scenario"] == scenario
    assert plain["scenario_capacity"] == extended["scenario_capacity"] == quantity
    assert len(plain["proposals"]) == 1 and len(extended["proposals"]) == 2
    assert extended["proposals"][:-1] == plain["proposals"] and extended["coverage"] == plain["coverage"]
    assert [item["origin_market_id"] for item in extended["proposals"]] == [11, 12]
    assert extended["nearby_extension"]["reason"] == "added"
    for proposal in extended["proposals"]:
        _canonical(proposal, quantity)
        reasons = proposal["circuit"]["reasons"]
        assert ("cargo_load_unknown" in reasons) is (quantity is None)
        assert ("cargo_load_inconsistent" in reasons) is inconsistent
        assert ("cargo_load_inconsistent" in proposal["reasons"]) is inconsistent


def test_absent_count_is_inferred_but_no_foreign_hold_is_claimed(local_markets):
    missing = selected(is_current=True, cargo_qualified=True, free_capacity=10)
    missing.pop("cargo_count", None)
    inferred = _plan(local_markets, ship=missing, nearby=True)
    assert inferred["scenario"] == "received_free_hold"
    for item in inferred["proposals"]:
        _canonical(item, 10)
        assert item["circuit"]["source_context"]["retained_cargo"] == 10
    other = _plan(local_markets, ship=selected(is_current=False), nearby=True)
    assert other["scenario"] == "empty_hold_plan"
    for item in other["proposals"]:
        _canonical(item, 20)
        assert "cargo_load_inconsistent" not in item["circuit"]["reasons"]


@pytest.mark.parametrize(("reserves", "expected"), [(20, 30), (None, None), (50, 0)])
def test_future_budget_keeps_both_market_paths_canonical(local_markets, settings, reserves, expected):
    role = role_context(local_markets, settings, capacity=50, reserves=reserves)
    plain = _plan(local_markets, role=role)
    extended = _plan(local_markets, role=role, nearby=True)
    assert extended["proposals"][:-1] == plain["proposals"]
    assert len(extended["proposals"]) == 2 and extended["nearby_extension"]["reason"] == "added"
    for item in extended["proposals"]:
        _canonical(item, expected)
        assert "cargo_load_inconsistent" not in item["circuit"]["reasons"]


def _activity_text(plan, language):
    section = sheet.Section("Synthetic")
    activity_scenario_present._plan_details("sell_rare_goods", plan, section, lang=i18n.lang(language))
    return sheet.render_text(sheet.Document("Synthetic", "", [], sections=[section]))


@pytest.mark.parametrize(
    ("language", "warning", "empty_hold"),
    [
        ("fr", "Le chargement et la place disponible ne sont pas qualifiés.", "Plan avec une soute vide"),
        ("en", "The cargo load and available space have not been established.", "assumes an empty hold"),
    ],
)
def test_activity_notes_stay_on_their_own_received_single(local_markets, language, warning, empty_hold):
    unknown = _plan(
        local_markets,
        ship=selected(is_current=True, cargo_qualified=True, free_capacity=10, cargo_count=15),
        nearby=True,
    )
    known = _plan(local_markets, ship=selected(is_current=False), nearby=True)
    unknown_item = deepcopy(unknown["proposals"][-1])
    known_item = deepcopy(known["proposals"][-1])
    unknown_item["origin_system"] = "Uncertain synthetic"
    known_item["origin_system"] = "Known synthetic"
    basket = {"basket": received_basket().packet(), "origin_system": "Basket synthetic"}
    mixed = {**unknown, "proposals": [unknown_item, known_item, basket]}
    lines = _activity_text(mixed, language).splitlines()
    assert sum(warning in line for line in lines) == 1
    warning_at = next(index for index, line in enumerate(lines) if warning in line)
    unknown_at = next(index for index, line in enumerate(lines) if "Uncertain synthetic" in line)
    known_at = next(index for index, line in enumerate(lines) if "Known synthetic" in line)
    assert unknown_at < warning_at < known_at
    assert empty_hold.casefold() in _activity_text({**known, "scenario": "empty_hold_assumption"}, language).casefold()


def test_real_search_window_keeps_ordinary_and_nearby_holds_equal(running, monkeypatch):
    main, engine, _requests, _releases = running
    conn = db.connect(engine.settings.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _hint_only_origin(conn)
        conn.execute("UPDATE stations SET station_type='Coriolis' WHERE market_id=12")
        _mask_with_recent_captures(conn)
        conn.execute("COMMIT")
    finally:
        conn.close()
    real_load = rare_ship_plan.load

    def synthetic_hold(conn, rules, **kwargs):
        if kwargs.get("selected") is not None:
            kwargs["selected"] = {
                **kwargs["selected"],
                "is_current": True,
                "cargo_qualified": True,
                "free_capacity": 10,
                "cargo_count": 15,
            }
        return real_load(conn, rules, **kwargs)

    monkeypatch.setattr(rare_ship_plan, "load", synthetic_hold)
    main.open_system(1, "Target", facet="todo", allow_enrichment=False)
    control = main.consulted.rare_circuit
    control.sync()
    assert pump_until(lambda: control._automatic_received and control._shown is not None)
    before = deepcopy(control._shown.packet["plan"])
    assert len(before["proposals"]) == 1
    _canonical(before["proposals"][0], None)
    search = main.rare_nearby_panel
    search.center.setText("Target")
    search.radius.setValue(100.0)
    search.start()
    assert pump_until(
        lambda: (
            search.result is not None
            and control._automatic_received
            and control._shown is not None
            and control._shown.packet["plan"].get("nearby_extension", {}).get("reason") == "added"
        )
    )
    plan = control._shown.packet["plan"]
    assert plan["proposals"][:-1] == before["proposals"]
    assert [item["origin_market_id"] for item in plan["proposals"]] == [11, 12]
    for item in plan["proposals"]:
        _canonical(item, None)
        assert "cargo_load_inconsistent" in item["circuit"]["reasons"]
        assert (
            "Le chargement et la place disponible ne sont pas qualifiés." in rare_circuit_present.present(item).details
        )
