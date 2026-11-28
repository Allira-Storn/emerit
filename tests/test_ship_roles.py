# SPDX-License-Identifier: GPL-3.0-or-later
"""Calculation roles preserve source identity, declared unknowns and legacy boundaries."""

import json
from dataclasses import FrozenInstanceError, replace

import pytest

from emerit import ship_roles as roles

KEY = ("7c495baf-14d4-4b0f-a22c-e4c303cc55fa", "opaque_owner", 0, "native_acquisition")
REF = roles.LoadoutReference(12, "Journal.synthetic.01.log", 3, "2026-09-14T20:00:00Z", "a" * 64)


def document(**overrides):
    configs = tuple(roles.RoleConfig(key, **overrides) for key in roles.ROLE_KEYS)
    assignments = tuple((key, values[0]) for key, values in roles.ASSIGNMENTS.items())
    return roles.RoleDocument(status="valid", roles=configs, assignments=assignments)


def evidence(value, origin="user", unit=None):
    return roles.EvidenceValue(value, origin, unit)


def observed(capacity=120, *, key=KEY, reference=REF, **fields):
    values = {"capacity": capacity, **fields}
    return roles.ShipObservation(
        key,
        reference,
        tuple(
            (name, roles.EvidenceValue(value, "observed", at=reference.timestamp, reference=reference))
            for name, value in values.items()
        ),
    )


def test_absent_read_has_no_document_or_invented_assignment():
    result = roles.parse_roles(None)
    assert result == roles.RoleDocument()
    assert result.raw is None and result.roles == () and result.assignments == ()
    with pytest.raises(ValueError):
        roles.dump_roles(result)


def test_closed_document_round_trip_preserves_evidence_and_none_zero():
    value = document(
        overrides=(
            ("capacity", evidence(0, unit="t")),
            ("reserves", evidence(None, unit="t")),
            ("methods", evidence(("laser", "abrasion", "subsurface", "core", "planetary"))),
        )
    )
    raw = roles.dump_roles(value)
    received = roles.parse_roles(raw)
    assert received.status == "valid" and received.raw == raw
    assert {item.role: dict(item.overrides) for item in received.roles} == {
        item.role: dict(item.overrides) for item in value.roles
    }
    assert dict(received.assignments) == dict(value.assignments)
    assert roles.dump_roles(received) == raw
    assert dict(roles.resolve_assignments(received)) == dict(value.assignments)


@pytest.mark.parametrize(
    "raw,status",
    [
        ("", "invalid"),
        ("{bad}", "invalid"),
        ('{"version":2,"roles":{},"assignments":{}}', "unsupported"),
        ('{"version":true,"roles":{},"assignments":{}}', "invalid"),
        ('{"version":1,"version":1,"roles":{},"assignments":{}}', "invalid"),
        ('{"version":1,"roles":{},"assignments":{},"extra":0}', "invalid"),
        (" " * (roles.MAX_DOCUMENT_BYTES + 1), "invalid"),
    ],
    ids=("empty", "malformed", "future_version", "boolean_version", "duplicate", "extra", "over_budget"),
)
def test_unusable_document_is_preserved_without_reset(raw, status):
    result = roles.parse_roles(raw)
    assert result.raw == raw and result.status == status and result.roles == ()
    with pytest.raises(ValueError):
        roles.dump_roles(result)


@pytest.mark.parametrize(
    "field,value",
    [
        ("capacity", True),
        ("capacity", -1),
        ("capacity", 1.0),
        ("reserves", float("inf")),
        ("reference_load", False),
        ("loaded_range", float("nan")),
        ("loaded_range", -0.1),
        ("empty_range", True),
        ("pad", "medium"),
        ("methods", ["laser"]),
        ("methods", ("laser", "laser")),
        ("methods", ("unknown",)),
        ("fuel", {}),
    ],
)
def test_invalid_fields_never_enter_a_valid_edit(field, value):
    with pytest.raises(ValueError):
        roles.dump_roles(document(overrides=((field, evidence(value)),)))


def test_serialized_observed_override_cannot_forge_native_provenance():
    raw = json.loads(roles.dump_roles(document(overrides=(("capacity", evidence(100)),))))
    raw["roles"]["laser_mining"]["overrides"]["capacity"]["origin"] = "observed"
    received = roles.parse_roles(json.dumps(raw))
    assert received.status == "invalid" and received.raw == json.dumps(raw)


def test_native_reference_and_role_structures_are_immutable():
    config = roles.RoleConfig("laser_mining", "pinned", KEY, REF)
    with pytest.raises(FrozenInstanceError):
        config.mode = "custom"
    with pytest.raises(FrozenInstanceError):
        REF.event_id = 100


@pytest.mark.parametrize("ship_key", [None, (KEY[0], KEY[1], True, KEY[3]), (KEY[0], KEY[1], -1, KEY[3])])
def test_explicit_native_modes_require_exact_nonnegative_identity(ship_key):
    with pytest.raises(ValueError):
        roles.resolve_role(roles.RoleConfig("laser_mining", "follow_latest", ship_key))


def test_follow_latest_and_pinned_keep_same_hull_two_outfits_distinct():
    newer = replace(REF, event_id=99, line_no=4, timestamp="2026-09-14T20:01:00Z", sha256="b" * 64)
    entries = (observed(), observed(240, reference=newer))
    follow = roles.resolve_role(roles.RoleConfig("laser_mining", "follow_latest", KEY), entries)
    pinned = roles.resolve_role(roles.RoleConfig("laser_mining", "pinned", KEY, REF), entries)
    assert follow.field("capacity").value == 240 and follow.reference == newer
    assert pinned.field("capacity").value == 120 and pinned.reference == REF
    assert roles.resolve_role(roles.RoleConfig("laser_mining", "pinned", KEY, REF), entries[:1]) == pinned


@pytest.mark.parametrize(
    "key", [(KEY[0], "other_owner", 0, KEY[3]), (KEY[0], KEY[1], 1, KEY[3]), (*KEY[:3], "new_acquisition")]
)
def test_owner_number_and_continuity_never_rebind_a_role(key):
    value = roles.resolve_role(roles.RoleConfig("laser_mining", "pinned", KEY, REF), (observed(key=key),))
    assert value.field("capacity").value is None and value.reasons == ("configuration_unavailable",)


def test_replay_event_id_changes_do_not_replace_a_pinned_source():
    replay = replace(REF, event_id=1000)
    received = roles.resolve_role(roles.RoleConfig("laser_mining", "pinned", KEY, REF), (observed(reference=replay),))
    assert received.field("capacity").value == 120 and received.reference == replay


def test_unavailable_pin_preserves_declared_override_without_borrowing_latest():
    changed = replace(REF, sha256="f" * 64)
    config = roles.RoleConfig(
        "laser_mining", "pinned", KEY, REF, (("capacity", evidence(None)), ("pad", evidence("M")))
    )
    value = roles.resolve_role(
        config, (observed(400, reference=changed),), legacy_fields=(("capacity", evidence(800, "legacy")),)
    )
    assert value.field("capacity").value is None and value.field("capacity").origin == "user"
    assert value.field("pad").value == "M" and value.reasons == ("configuration_unavailable",)


def test_automatic_receives_legacy_values_only_and_custom_never_uses_an_observation():
    legacy = (("capacity", evidence(177, "legacy", "t")), ("pad", evidence("M", "legacy")))
    auto = roles.resolve_role(roles.RoleConfig("bulk_cargo"), (observed(),), legacy_fields=legacy)
    custom = roles.resolve_role(roles.RoleConfig("bulk_cargo", "custom"), (observed(),), legacy_fields=legacy)
    assert auto.field("capacity") == legacy[0][1] and auto.field("pad") == legacy[1][1]
    assert custom.field("capacity").value is None and custom.ship_key is None


@pytest.mark.parametrize(
    "capacity,reserve,expected,reason",
    [
        (0, 0, 0, ()),
        (200, 24, 176, ()),
        (200, None, None, ()),
        (None, 0, None, ()),
        (10, 11, None, ("reserves_exceed_capacity",)),
    ],
)
def test_useful_capacity_does_not_invent_reserves_or_clamp(capacity, reserve, expected, reason):
    config = roles.RoleConfig(
        "planetary_mining", "custom", overrides=(("capacity", evidence(capacity)), ("reserves", evidence(reserve)))
    )
    value = roles.resolve_role(config)
    assert value.field("useful_capacity").value == expected and value.reasons == reason


def test_loaded_and_empty_ranges_stay_separate_from_native_maximum():
    config = roles.RoleConfig(
        "long_range_cargo",
        "follow_latest",
        KEY,
        overrides=(
            ("loaded_range", evidence(30.5, unit="ly")),
            ("reference_load", evidence(100, unit="t")),
            ("empty_range", evidence(44.0, unit="ly")),
        ),
    )
    value = roles.resolve_role(config, (observed(maximum_jump_range=70.0),))
    assert roles.range_for_load(value, 0).value == 44.0
    assert roles.range_for_load(value, 50).value == roles.range_for_load(value, 100).value == 30.5
    assert roles.range_for_load(value, 101).value is None
    maximum_only = roles.resolve_role(
        roles.RoleConfig("long_range_cargo", "follow_latest", KEY), (observed(maximum_jump_range=70.0),)
    )
    assert roles.range_for_load(maximum_only, 1).value is None
    assert roles.range_for_load(maximum_only, 0).value is None


def test_same_configuration_can_fill_two_roles_without_implied_pad_or_methods():
    a = roles.resolve_role(roles.RoleConfig("bulk_cargo", "pinned", KEY, REF), (observed(),))
    b = roles.resolve_role(roles.RoleConfig("medium_cargo", "pinned", KEY, REF), (observed(),))
    assert a.ship_key == b.ship_key and a.field("capacity") == b.field("capacity")
    assert a.field("pad").value is b.field("pad").value is None
    assert a.fingerprint != b.fingerprint


def test_assignments_are_closed_and_do_not_infer_transport_from_a_title():
    value = document()
    switched = replace(
        value,
        assignments=tuple(
            (key, "medium_cargo" if key == "power_transport" else role) for key, role in value.assignments
        ),
    )
    assert dict(roles.resolve_assignments(switched))["power_transport"] == "medium_cargo"
    bad = replace(value, assignments=tuple((key, "laser_mining") for key, _ in value.assignments))
    with pytest.raises(ValueError):
        roles.dump_roles(bad)


@pytest.mark.parametrize("capacity", [None, 0, 200])
def test_explicit_legacy_conversion_preserves_positive_capacity_only_and_all_methods(capacity):
    methods = ("laser", "abrasion", "subsurface", "core", "planetary")
    value = roles.convert_legacy(mining_capacity=capacity, methods=methods, pad="M")
    assert value.raw is None and value.status == "valid"
    assert dict(value.assignments)["power_transport"] == dict(value.assignments)["flood"] == "bulk_cargo"
    for config in value.roles:
        fields = dict(config.overrides)
        assert fields["pad"].value == "M" and fields["pad"].origin == "legacy"
        if config.role in ("laser_mining", "planetary_mining"):
            assert fields["methods"].value == methods
            assert (fields["capacity"].value if "capacity" in fields else None) == (capacity or None)
        else:
            assert "capacity" not in fields and "methods" not in fields


def test_assignment_fingerprint_changes_only_with_effective_configuration_or_assignment():
    value = document()
    config = roles.RoleConfig("bulk_cargo", "pinned", KEY, REF)
    resolved = roles.resolve_role(config, (observed(),))
    replayed = roles.resolve_role(config, (observed(reference=replace(REF, event_id=1000)),))
    assert resolved.fingerprint == replayed.fingerprint
    context = roles.evaluation_context(resolved, "power_transport", value)
    changed = replace(
        value, assignments=tuple((key, "medium_cargo" if key == "flood" else role) for key, role in value.assignments)
    )
    assert context.fingerprint == roles.evaluation_context(resolved, "power_transport", changed).fingerprint
    ring = roles.resolve_role(roles.RoleConfig("laser_mining", "pinned", KEY, REF), (observed(),))
    assert (
        roles.evaluation_context(ring, "ring_mining", value).fingerprint
        == roles.evaluation_context(ring, "ring_mining", changed).fingerprint
    )
    medium = roles.resolve_role(roles.RoleConfig("medium_cargo", "pinned", KEY, REF), (observed(),))
    assert (
        roles.evaluation_context(resolved, "flood", value).fingerprint
        != roles.evaluation_context(medium, "flood", changed).fingerprint
    )
    with pytest.raises(ValueError):
        roles.evaluation_context(resolved, "ring_mining", value)


def test_native_projection_is_frozen_and_does_not_infer_reserves_pad_or_loaded_range():
    selected = {
        "status": "received",
        "selection_key": KEY,
        "loadout_ref": {
            "event_id": REF.event_id,
            "file_name": REF.file_name,
            "line_no": REF.line_no,
            "timestamp": REF.timestamp,
            "sha256": REF.sha256,
        },
        "capacity": 0,
        "maximum_jump_range": 50.0,
        "payload": {"Ship": "anaconda", "Modules": [{"Item": "int_hyperdrive", "Engineering": {"Level": 5}}]},
    }
    frozen = roles.observation_from_selected(selected, tools="laser:2")
    selected["payload"]["Modules"][0]["Engineering"]["Level"] = 1
    assert '"Level":5' in frozen.modules[0]
    result = roles.resolve_role(roles.RoleConfig("laser_mining", "pinned", KEY, REF), (frozen,))
    assert result.field("capacity").value == 0 and result.field("maximum_jump_range").value == 50.0
    assert result.field("model").value == "anaconda"
    assert result.field("reserves").value is result.field("pad").value is result.field("loaded_range").value is None
    assert roles.observation_from_selected({"status": "unknown"}) is None


def test_module_budget_is_refused_without_truncation():
    value = observed()
    with pytest.raises(ValueError, match="observation_budget_exceeded"):
        roles.resolve_role(
            roles.RoleConfig("laser_mining", "pinned", KEY, REF), (replace(value, modules=("{}",) * 257),)
        )


def test_known_absence_of_mining_tools_does_not_lose_native_capacity():
    result = roles.resolve_role(roles.RoleConfig("laser_mining", "follow_latest", KEY), (observed(tools=""),))
    assert result.field("capacity").value == 120 and result.field("tools").value == ""
    assert result.field("tools").origin == "observed"


def test_legacy_is_derived_from_automatic_mode_and_override_provenance():
    legacy = roles.resolve_role(roles.RoleConfig("laser_mining", overrides=(("capacity", evidence(160, "legacy")),)))
    declared = roles.resolve_role(roles.RoleConfig("laser_mining", overrides=(("capacity", evidence(160)),)))
    assert legacy.legacy and not declared.legacy and legacy.fingerprint != declared.fingerprint
    assert not roles.resolve_role(roles.RoleConfig("laser_mining", "custom")).legacy


def test_refused_legacy_source_keeps_overrides_without_enabling_legacy_fallback():
    config = roles.RoleConfig("laser_mining", overrides=(("capacity", evidence(200, "legacy")),))
    refused = roles.resolve_role(config, legacy_problem="legacy_source_unavailable")
    assert not refused.legacy and refused.reasons == ("legacy_source_unavailable",)
    assert refused.field("capacity").value == 200 and refused.field("model").value is None
    assert refused.fingerprint != roles.resolve_role(config).fingerprint


def test_mutable_identity_cannot_enter_an_immutable_role_or_observation():
    with pytest.raises(ValueError, match="mutable_ship_identity"):
        roles.resolve_role(roles.RoleConfig("laser_mining", "follow_latest", list(KEY)))
    with pytest.raises(ValueError, match="mutable_ship_identity"):
        roles.resolve_role(
            roles.RoleConfig("laser_mining", "follow_latest", KEY), (replace(observed(), ship_key=list(KEY)),)
        )
