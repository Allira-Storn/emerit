# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Two distinct purchase keys retain native origins without acquiring a cycle rate."""

import sys
from copy import deepcopy
from datetime import datetime

import pytest

from emerit import local_activity_present, rare_local, sheet
from emerit.storage import repo
from tests.test_rare_observed_baskets import NOW, derive, inserted, received, stamp, typed
from tests.test_rare_observed_baskets_reader import persist_received, read


class FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def fixed_clocks(monkeypatch):
    for name, module in tuple(sys.modules.items()):
        if name.startswith("emerit.") and getattr(module, "datetime", None) is datetime:
            monkeypatch.setattr(module, "datetime", FrozenDateTime)
    monkeypatch.setattr(repo, "now_iso", lambda: NOW.isoformat().replace("+00:00", "Z"))


def received_two_origins(cycles=1, *, multi_cycles=None):
    """Extend the existing received corpus with real second-port events only."""
    data = received(cycles)
    selected = set(range(cycles)) if multi_cycles is None else set(multi_cycles)
    for cycle in selected:
        offset = 1000 * cycle
        undock = inserted(data, offset + 111, "Undocked")
        undock["system_address"] = 101
        jump = inserted(data, offset + 112, "FSDJump", SystemAddress=303)
        jump["system_address"] = 303
        dock = inserted(
            data,
            offset + 113,
            "Docked",
            SystemAddress=303,
            MarketID=33,
            StationType="Coriolis",
            StarSystem="Received A2",
            StationName="Port A2",
        )
        dock["system_address"] = 303
        for row in data[0]:
            if stamp(offset + 113) < row["timestamp"] < stamp(offset + 200):
                row["system_address"] = 303
            if row["event"] == "MarketBuy" and row["timestamp"] == stamp(offset + 120):
                row["payload"]["MarketID"] = 33
    data[0].sort(key=lambda row: (row["timestamp"], row["event_id"]))
    return data


def observed(data, **kwargs):
    return derive(data, **kwargs)["basket_observations"]


def test_received_two_origin_quantities_and_each_native_docking_proof():
    data = received_two_origins()
    before = deepcopy(data)
    group = observed(data)
    (basket,) = group["baskets"]
    assert group["method_version"] == "rare_baskets_3"
    assert group["scope"] == "received_local_one_or_two_origin_baskets"
    assert basket["quantity_status"] == "complete"
    assert [basket[key] for key in ("purchased_quantity", "sold_quantity", "remaining_quantity")] == [30, 30, 0]
    assert basket["origin_key"] is None
    assert basket["source_context"]["origin_port_observation"]["event_id"] is None
    docks = {row["payload"]["MarketID"]: row for row in data[0] if row["event"] == "Docked"}
    for line, origin, amounts in zip(basket["lines"], ([101, 11], [303, 33]), ([4, 6], [20]), strict=True):
        assert line["origin_key"] == origin
        dock = docks[origin[1]]
        assert line["origin_port_observation"] == {
            "system_name": dock["payload"]["StarSystem"],
            "station_name": dock["payload"]["StationName"],
            "observed_at": dock["timestamp"],
            "event_id": dock["event_id"],
        }
        assert dock["timestamp"] < line["purchase_at"]
        assert [part["quantity"] for part in line["sale_parts"]] == amounts
        assert line["initial_quantity"] == line["remaining_quantity"] == 0
    assert "basket_multiple_origins" not in basket["limitations"]
    assert "basket_multi_origin_cycle_outside_scope" in basket["limitations"]
    assert basket["assigned_merits"] is None and group["cycles"] == []
    assert data == before


def test_envelope_version_cannot_change_received_basket_identity(monkeypatch):
    for data in (received(), received_two_origins()):
        identity = observed(data)["baskets"][0]["basket_id"]
        with monkeypatch.context() as context:
            context.setattr(rare_local, "BASKET_METHOD_VERSION", "different_envelope")
            assert observed(data)["baskets"][0]["basket_id"] == identity
    assert rare_local.BASKET_ID_VERSION == "rare_baskets_1"


def test_legacy_false_is_exact_and_read_inputs_are_not_mutated():
    from emerit.rules import load_rules
    from tests.test_rare_observed_baskets import ADDRESS, POWER

    data = received_two_origins()
    old = rare_local.derive(*data, now=NOW, power=POWER, system_address=ADDRESS, rules=load_rules())
    new = derive(data)
    new.pop("basket_observations")
    assert typed(old) == typed(new)


@pytest.mark.parametrize("case", ["origin_is_sale", "same_key", "third_key", "third_origin", "transfer", "inventory"])
def test_unadmitted_or_interrupted_origins_keep_the_received_facts(case):
    data = received_two_origins()
    if case == "origin_is_sale":
        for row in data[0]:
            if stamp(100) <= row["timestamp"] < stamp(112):
                row["system_address"] = 202
                if "SystemAddress" in row["payload"]:
                    row["payload"]["SystemAddress"] = 202
                if "MarketID" in row["payload"]:
                    row["payload"]["MarketID"] = 22
    elif case == "same_key":
        duplicate = inserted(data, 125, "MarketBuy", Type="rare_alpha", Count=1, MarketID=33)
        duplicate["system_address"] = 303
    elif case in {"third_key", "third_origin"}:
        row = inserted(data, 126, "MarketBuy", Type="rare_gamma", Count=1, MarketID=33 if case == "third_key" else 44)
        row["system_address"] = 303 if case == "third_key" else 404
    elif case == "transfer":
        inserted(data, 205, "CargoTransfer", Transfers=[{"Type": "rare_beta", "Count": 1, "Direction": "toship"}])
    else:
        inserted(
            data,
            204,
            "Cargo",
            Count=29,
            Inventory=[{"Name": "rare_alpha", "Count": 9}, {"Name": "rare_beta", "Count": 20}],
        )
    (basket,) = observed(data)["baskets"]
    assert len(basket["purchase_event_ids"]) >= 2 and len(basket["sale_event_ids"]) == 3
    assert basket["quantity_status"] == (
        "excluded" if case in {"origin_is_sale", "same_key", "third_key", "third_origin"} else "partial"
    )
    assert basket["remaining_quantity"] is None
    assert basket["assigned_merits"] is None


@pytest.mark.parametrize("case", ["missing", "same_instant", "after", "names_missing"])
def test_docking_labels_require_the_purchase_own_strictly_prior_observation(case):
    data = received_two_origins()
    dock = next(row for row in data[0] if row["event"] == "Docked" and row["payload"]["MarketID"] == 33)
    if case == "missing":
        data[0].remove(dock)
    elif case in {"same_instant", "after"}:
        dock["timestamp"] = dock["payload"]["timestamp"] = stamp(120 if case == "same_instant" else 121)
    else:
        dock["payload"].pop("StarSystem")
        dock["payload"].pop("StationName")
    basket = observed(data)["baskets"][0]
    line = next(line for line in basket["lines"] if line["commodity"] == "rare_beta")
    proof = line["origin_port_observation"]
    assert line["origin_key"] == [303, 33]
    assert proof["station_name"] is proof["system_name"] is None
    if case != "names_missing":
        assert proof["event_id"] is proof["observed_at"] is None
    else:
        assert proof["event_id"] == dock["event_id"] and proof["observed_at"] == dock["timestamp"]


def test_native_reader_preserves_sqlite_snapshot_and_p0_with_two_origins(conn, settings):
    events = persist_received(conn, settings, second_origin=True)
    before = conn.total_changes
    conn.execute("PRAGMA query_only=ON")
    try:
        result = read(conn)
    finally:
        conn.execute("PRAGMA query_only=OFF")
    assert conn.total_changes == before and not conn.in_transaction
    (basket,) = result["basket_observations"]["baskets"]
    assert basket["quantity_status"] == "complete" and basket["remaining_quantity"] == 0
    for line in basket["lines"]:
        dock = next(row for row in events if row["event_id"] == line["origin_port_observation"]["event_id"])
        assert line["origin_key"] == [dock["system_address"], dock["payload"]["MarketID"]]
        assert all(part["rarity"]["value"] is True for part in line["sale_parts"])
    assert basket["assigned_merits"] is None


def test_each_repeated_docking_reference_costs_the_shared_provenance_budget():
    data = received()
    group = observed(data)
    (basket,) = group["baskets"]
    assert [line["origin_port_observation"]["event_id"] for line in basket["lines"]] == [6, 6]
    # Remove exactly one received occurrence, leaving every other proof intact.
    real = rare_local._BasketLedger.observation

    def no_second_occurrence(self, port, row):
        value = real(self, port, row)
        return (
            {**value, "event_id": None}
            if row["event"] == "MarketBuy" and row["payload"]["Type"] == "rare_beta"
            else value
        )

    with pytest.MonkeyPatch.context() as context:
        context.setattr(rare_local._BasketLedger, "observation", no_second_occurrence)
        less = observed(data)
    assert group["coverage"]["basket_provenance_links"] == less["coverage"]["basket_provenance_links"] + 1


def test_raw_multi_origin_completion_is_not_skipped_between_one_origin_cycles():
    result = observed(received_two_origins(4, multi_cycles={1}))
    assert len(result["baskets"]) == 4
    assert len(result["cycles"]) == 1
    (cycle,) = result["cycles"]
    assert cycle["start_basket_id"] == result["baskets"][2]["basket_id"]
    assert cycle["end_basket_id"] == result["baskets"][3]["basket_id"]
    assert cycle["complete"] is True and cycle["merits_per_hour"] is None


def test_multi_origin_summary_and_selected_proofs_use_received_memory_only(monkeypatch):
    data = derive(received_two_origins(2))
    data["activity_key"] = "sell_rare_goods"
    before = deepcopy(data)

    def forbidden(*args, **kwargs):
        raise AssertionError("The presentation must not read another snapshot")

    monkeypatch.setattr(rare_local, "load", forbidden)
    identity = data["basket_observations"]["baskets"][0]["basket_id"]
    summary = local_activity_present.basket_projection([data], basket_id=identity)
    opened = local_activity_present.basket_projection([data], basket_id=identity, basket_details=True)

    def render(value):
        return sheet.render_text(sheet.Document("", "", [], [value["section"]]))

    assert summary["selected_id"] == opened["selected_id"] == identity
    assert all("2 origines" in label for _identity, label in summary["options"])
    assert "Achats : 2 origines" in render(summary) and "Origine A :" not in render(summary)
    assert "Port A2" in render(opened) and "Port A" in render(opened)
    assert render(opened).count("Origine de cet achat") == 2
    assert summary["proof_line_count"] == opened["proof_line_count"] > 0
    assert "durée de tournée" in render(summary)
    assert data == before
