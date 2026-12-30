# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic rulebook checks, with no configuration, journals or live clock."""

import hashlib
import json
import tomllib
from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from emerit.rules import BgsGoalRules, StateKnowledge, parse_rules


def _data() -> dict[str, Any]:
    return {
        "bgs": {
            "goals": {
                "version": 1,
                "state_family": "bgs_state",
                "modes": ["observe_state", "favor_state"],
                "policy": {"stale_hours": 12.0, "warning_margin": 0.03},
                "claims": {
                    "BGO-R01": {
                        "source_id": "SYNTHETIC",
                        "url": "https://example.org/original-guide",
                        "published_on": "2026-09-30",
                        "read_on": "2026-10-12",
                        "status": "community_original",
                        "locator": "A synthetic test section",
                        "scope_limit": "Directional effect only; no transition threshold.",
                        "value": 0.2,
                        "comparison": "reported_direction",
                        "confirmed": False,
                    }
                },
                "states": {
                    "SyntheticState": {
                        "knowledge": "effects_only",
                        "dimension": "synthetic_dimension",
                        "favor": True,
                        "resolve": False,
                        "favor_direction": 1,
                        "action_ids": ["BGO-A01"],
                        "claim_ids": ["BGO-R01"],
                        "reason_ids": ["BGO-M06"],
                    }
                },
                "actions": {
                    "BGO-A01": {
                        "dimension": "synthetic_dimension",
                        "direction": 1,
                        "beneficiary_role": "observed_beneficiary",
                        "victim_role": "",
                        "requires": ["exact_attribution"],
                        "claim_ids": ["BGO-R01"],
                        "message_id": "BGO-M06",
                        "warning_ids": ["BGO-M13"],
                    }
                },
            }
        }
    }


def _set(data: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    node = data["bgs"]["goals"]
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value


def test_absent_rulebook_grants_no_capabilities_or_policy() -> None:
    book = parse_rules({}).bgs_goals
    assert book == BgsGoalRules()
    assert book.modes == () and book.stale_hours is None and book.warning_margin is None
    assert book.states == () and book.actions == () and book.claims == () and book.stamp == ""
    state = book.state("UnreceivedFutureState")
    assert state.key == "UnreceivedFutureState" and state.knowledge == "insufficient"
    assert not state.favor and not state.resolve and state.action_ids == ()
    assert book.claim("BGO-R01") is None and book.action("BGO-A01") is None
    assert book.conflict_state("unreceived_type") is None


def test_rulebook_is_immutable_and_does_not_keep_input_lists() -> None:
    data = _data()
    book = parse_rules(data).bgs_goals
    data["bgs"]["goals"]["modes"].append("resolve_state")
    data["bgs"]["goals"]["states"]["SyntheticState"]["action_ids"].clear()
    assert book.modes == ("observe_state", "favor_state")
    assert book.state("SyntheticState").action_ids == ("BGO-A01",)
    assert isinstance(book.states, tuple) and isinstance(book.claims, tuple) and isinstance(book.actions, tuple)
    assert not hasattr(book, "__dict__") and not hasattr(book.state("SyntheticState"), "__dict__")
    with pytest.raises(FrozenInstanceError):
        book.state("SyntheticState").favor = False  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        book.claims[0].confirmed = True  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        book.actions[0].direction = -1  # type: ignore[misc]
    assert StateKnowledge("FutureState", action_ids=["BGO-A01"]).action_ids == ("BGO-A01",)


def test_stamp_covers_only_the_canonical_goal_subtree() -> None:
    data = _data()
    book = parse_rules(data).bgs_goals
    subtree = data["bgs"]["goals"]
    canonical = json.dumps(subtree, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert book.stamp == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    reordered = deepcopy(data)
    reordered["bgs"]["goals"] = dict(reversed(list(subtree.items())))
    reordered["strategy"] = {"bgs": {"coup_threshold": 0.9}}
    assert parse_rules(reordered).bgs_goals.stamp == book.stamp
    changed = deepcopy(data)
    changed["bgs"]["goals"]["claims"]["BGO-R01"]["scope_limit"] = "A newly qualified limit."
    assert parse_rules(changed).bgs_goals.stamp != book.stamp
    changed = deepcopy(data)
    changed["bgs"]["goals"]["policy"]["warning_margin"] = 0.04
    assert parse_rules(changed).bgs_goals.stamp != book.stamp


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("version",), True),
        (("version",), 1.0),
        (("version",), 2),
        (("state_family",), "state_words"),
        (("modes",), "observe_state"),
        (("modes",), ["observe_state", "observe_state"]),
        (("modes",), ["guarantee_war"]),
        (("policy", "stale_hours"), True),
        (("policy", "stale_hours"), 0),
        (("policy", "stale_hours"), float("nan")),
        (("policy", "warning_margin"), float("inf")),
        (("policy", "warning_margin"), -0.1),
        (("policy", "warning_margin"), 1.1),
        (("policy", "warning_margin_kind"), "trigger"),
        (("policy", "warning_margin_is_trigger"), True),
        (("policy", "source_specific_freshness_required"), False),
        (("claims", "BGO-R01", "value"), True),
        (("claims", "BGO-R01", "value"), "0.2"),
        (("claims", "BGO-R01", "value"), float("-inf")),
        (("claims", "BGO-R01", "confirmed"), 0),
        (("claims", "BGO-R01", "source_id"), "a source title"),
        (("claims", "BGO-R01", "url"), "http://example.org/guide"),
        (("claims", "BGO-R01", "url"), "https://reader:password@example.org/guide"),
        (("claims", "BGO-R01", "url"), "https://exa mple.org/guide"),
        (("claims", "BGO-R01", "published_on"), "2026-10"),
        (("claims", "BGO-R01", "published_on"), "2026-02-30"),
        (("claims", "BGO-R01", "published_on"), "2026-10-13"),
        (("claims", "BGO-R01", "read_on"), ""),
        (("claims", "BGO-R01", "read_on"), "20261012"),
        (("states", "SyntheticState", "favor"), 1),
        (("states", "SyntheticState", "resolve"), "false"),
        (("states", "SyntheticState", "favor_direction"), True),
        (("states", "SyntheticState", "favor_direction"), 2),
        (("states", "SyntheticState", "knowledge"), "complete_server_rules"),
        (("states", "SyntheticState", "action_ids"), ["BGO-A99"]),
        (("states", "SyntheticState", "claim_ids"), ["BGO-R99"]),
        (("states", "SyntheticState", "reason_ids"), ["not_a_message_id"]),
        (("actions", "BGO-A01", "direction"), 1.0),
        (("actions", "BGO-A01", "requires"), ["exact_attribution", "exact_attribution"]),
        (("actions", "BGO-A01", "claim_ids"), ["BGO-R99"]),
        (("actions", "BGO-A01", "message_id"), "BGO-A01"),
        (("actions", "BGO-A01", "beneficiary_role"), 1),
    ],
)
def test_invalid_rulebook_values_are_refused(path: tuple[str, ...], value: Any) -> None:
    data = _data()
    _set(data, path, value)
    with pytest.raises(ValueError):
        parse_rules(data)


@pytest.mark.parametrize("value", [None, False, [], ""])
def test_present_malformed_rulebook_is_not_absence(value: Any) -> None:
    with pytest.raises(ValueError):
        parse_rules({"bgs": {"goals": value}})


def test_missing_unknown_fields_and_mismatched_ids_are_refused() -> None:
    data = _data()
    del data["bgs"]["goals"]["claims"]["BGO-R01"]["read_on"]
    with pytest.raises(ValueError):
        parse_rules(data)
    data = _data()
    data["bgs"]["goals"]["server_trigger"] = 0.65
    with pytest.raises(ValueError):
        parse_rules(data)
    data = _data()
    data["bgs"]["goals"]["actions"]["BGO-A01"]["id"] = "BGO-A02"
    with pytest.raises(ValueError):
        parse_rules(data)
    data = _data()
    claim = data["bgs"]["goals"]["claims"].pop("BGO-R01")
    data["bgs"]["goals"]["claims"]["BGO-R1"] = claim
    with pytest.raises(ValueError):
        parse_rules(data)


def test_missing_policy_stays_unknown_and_unknown_publication_date_is_explicit() -> None:
    data = _data()
    del data["bgs"]["goals"]["policy"]
    data["bgs"]["goals"]["claims"]["BGO-R01"]["published_on"] = ""
    book = parse_rules(data).bgs_goals
    assert book.stale_hours is None and book.warning_margin is None
    assert book.claims[0].published_on == "" and book.claims[0].read_on == "2026-10-12"


def test_conflict_type_lookup_is_data_driven_and_unambiguous() -> None:
    data = _data()
    row = data["bgs"]["goals"]["states"]["SyntheticState"]
    row["conflict_type"] = "future_received_type"
    book = parse_rules(data).bgs_goals
    assert book.conflict_state("future_received_type") == book.state("SyntheticState")
    assert book.conflict_state("Future_Received_Type") is None
    data["bgs"]["goals"]["states"]["OtherState"] = deepcopy(row)
    with pytest.raises(ValueError):
        parse_rules(data)


def test_packaged_data_retains_qualifications_and_legacy_policy() -> None:
    path = Path(__file__).parents[1] / "src" / "emerit" / "data" / "game_rules.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    rules = parse_rules(data)
    book = rules.bgs_goals
    assert len(book.modes) == 6 and len(book.states) == 22 and len(book.actions) == 14
    assert len(book.claims) == 11  # Nine initial claims and two explicitly sourced response claims.
    assert book.claim("BGO-R01").read_on == "2026-12-30"
    for rule in ("BGO-R02", "BGO-R03", "BGO-R07", "BGO-R08", "BGO-R09", "BGO-R11"):
        claim = book.claim(rule)
        assert claim.source_id == "SINC2027" and claim.status == "community_draft"
        assert "2027 v4.0 draft (2026-12-29), printed page" in claim.locator
        assert claim.read_on == "2026-12-30" and not claim.confirmed
    assert book.claim("BGO-R02").value == 0.07 and not book.claim("BGO-R02").confirmed
    assert book.claim("BGO-R07").value == 0.75 and not book.claim("BGO-R07").confirmed
    assert book.claim("BGO-R08").value == 0.025 and not book.claim("BGO-R08").confirmed
    assert book.claim("BGO-R09").value == 0.60 and rules.strategy.bgs.coup_threshold == 0.55
    assert book.claim("BGO-R10").source_id == "FD2019"
    assert book.action("BGO-A06").claim_ids == ("BGO-R10",)
    assert "commodity:agronomictreatment" in book.action("BGO-A06").requires
    assert "commodity:water" in book.action("BGO-A07").requires
    assert book.action("BGO-A01").beneficiary_role == "station_owner"
    assert book.action("BGO-A03").beneficiary_role == "bounty_issuer"
    assert book.action("BGO-A12").victim_role == "victim_asset_owner"
    assert "active_received_war" in book.action("BGO-A10").requires
    assert "active_received_election" in book.action("BGO-A11").requires
    assert book.conflict_state("civilwar").key == "CivilWar"
    assert book.conflict_state("election").key == "Election"
    assert book.state("TerroristAttack").resolve and not book.state("TerroristAttack").favor
    assert book.state("NaturalDisaster").resolve and not book.state("NaturalDisaster").favor
    assert not book.state("PublicHoliday").favor and not book.state("PublicHoliday").resolve
    assert not book.state("None").favor and not book.state("ColdWar").favor
    assert book.state("UnreceivedFutureState").knowledge == "insufficient"
