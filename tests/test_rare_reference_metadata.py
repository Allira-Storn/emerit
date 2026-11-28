# SPDX-License-Identifier: GPL-3.0-or-later
"""Personal rare history retains its own ship and measurement period."""

from copy import deepcopy

import pytest

from emerit import rare_local, ship_activity_estimates
from tests.test_activity_scenarios import packet
from tests.test_rare_local import POWER, conditions, derive, route
from tests.test_ship_activity_estimates import selection


def received():
    events = route()
    native = derive(events, current=conditions())
    return native, selection(events)


def test_exact_retained_group_metadata_does_not_relabel_its_ship_or_measurement_date():
    facts, fleet = received()
    kept = next(group for group in facts["groups"] if group["group_id"] == facts["proposal"]["group_id"])
    unrelated = deepcopy(kept)
    unrelated.update(group_id="other", ship_id=999, first_at="wrong-start", last_at="wrong-end")
    facts["groups"].insert(0, unrelated)
    original = deepcopy(facts)
    fleet["selected"]["at"] = "2026-10-15T10:00:00Z"
    fleet["selected"]["ship"]["name"] = "Current nickname is not historical"
    candidate = {"pp_activity": "reinforcement", "controlling_power": POWER, "powerplay_state": "Fortified"}
    automatic = ship_activity_estimates.automatic_evaluations(
        packet(candidate=candidate, local=[facts]), [facts], fleet
    )[0]["automatic"]
    reference = automatic["personal_reference"]
    assert reference == {
        "group_id": kept["group_id"],
        "ship": kept["context"].get("ship"),
        "ship_name": kept["context"].get("ship_name"),
        "ship_ident": kept["context"].get("ship_ident"),
        "commodity": kept.get("commodity"),
        "ship_id": kept["ship_id"],
        "first_at": kept["first_at"],
        "last_at": kept["last_at"],
        "quantity": kept["quantity"],
        "source_loadout_ids": tuple(kept["source_loadout_ids"]),
    }
    assert reference["last_at"] != automatic["equipment_at"]
    assert automatic["merits_per_hour"] == facts["proposal"]["merits_per_hour"]
    assert facts == original


def test_missing_model_is_unknown_and_an_explicit_historical_model_is_projected():
    data = route()
    data[0][1]["payload"].pop("Ship")
    facts, fleet = derive(data, current=conditions()), selection(data)
    assert (
        ship_activity_estimates.automatic_evaluations(packet(), [facts], fleet)[0]["automatic"]["personal_reference"][
            "ship"
        ]
        is None
    )
    kept = next(group for group in facts["groups"] if group["group_id"] == facts["proposal"]["group_id"])
    kept["context"]["ship"] = "historical-model"
    assert (
        ship_activity_estimates.automatic_evaluations(packet(), [facts], fleet)[0]["automatic"]["personal_reference"][
            "ship"
        ]
        == "historical-model"
    )


def test_only_new_context_ship_keys_differ_from_the_previous_projection(monkeypatch):
    data = route()
    after = derive(data, current=conditions())
    original = rare_local._lots

    def previous_projection(*args, **kwargs):
        lots = original(*args, **kwargs)
        for lot in lots:
            lot["context"].pop("ship", None)
        return lots

    monkeypatch.setattr(rare_local, "_lots", previous_projection)
    before = derive(data, current=conditions())

    def strip_new_keys(value):
        if isinstance(value, dict):
            result = {key: strip_new_keys(item) for key, item in value.items()}
            if isinstance(result.get("context"), dict):
                result["context"].pop("ship", None)
            return result
        if isinstance(value, list):
            return [strip_new_keys(item) for item in value]
        return value

    assert strip_new_keys(after) == before
    assert [group["group_id"] for group in before["groups"]] == [group["group_id"] for group in after["groups"]]


def test_later_loadout_never_relabels_an_older_sale_group():
    data = route()
    later = deepcopy(data[0][1])
    later.update(event_id=999, timestamp="2026-10-08T13:00:00Z")
    later["payload"]["Ship"] = "later_model"
    data[0].append(later)
    facts = derive(data, current=conditions())
    assert facts["current"]["ship"] == "later_model"
    assert all(group["context"]["ship"] == "synthetic_ship" for group in facts["groups"])
    reference = ship_activity_estimates.automatic_evaluations(packet(), [facts], selection(data))[0]["automatic"][
        "personal_reference"
    ]
    assert reference["ship"] == "synthetic_ship"


def test_discordant_loadout_ship_id_keeps_historical_model_unknown():
    data = route()
    data[0][1]["payload"]["ShipID"] = 999
    facts = derive(data, current=conditions())
    assert all(group["context"]["ship"] is None for group in facts["groups"])
    reference = ship_activity_estimates.automatic_evaluations(packet(), [facts], selection(data))[0]["automatic"][
        "personal_reference"
    ]
    assert reference["ship"] is None and reference["ship_id"] == 17


def test_metadata_projection_does_not_keep_mutable_or_boolean_identities():
    facts, fleet = received()
    kept = next(group for group in facts["groups"] if group["group_id"] == facts["proposal"]["group_id"])
    kept["context"]["ship"] = {"unexpected": "mutable"}
    kept["ship_id"] = True
    kept["source_loadout_ids"] = [["unexpected"]]
    reference = ship_activity_estimates.automatic_evaluations(packet(), [facts], fleet)[0]["automatic"][
        "personal_reference"
    ]
    assert reference["ship"] is reference["ship_id"] is None and reference["source_loadout_ids"] == ()


@pytest.mark.parametrize("missing", ["proposal", "groups", "duplicate"])
def test_no_neighbor_group_or_current_ship_fallback_when_reference_link_is_missing(missing):
    facts, fleet = received()
    if missing == "proposal":
        facts["proposal"]["group_id"] = "not-received"
    elif missing == "groups":
        facts["groups"] = []
    else:
        facts["groups"].append(deepcopy(facts["groups"][0]))
    automatic = ship_activity_estimates.automatic_evaluations(packet(), [facts], fleet)[0]["automatic"]
    assert automatic["personal_reference"] is None
