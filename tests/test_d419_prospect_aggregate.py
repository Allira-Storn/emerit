# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Exact synthetic aggregates and bounded, untrusted serialized input."""

from __future__ import annotations

import json
import math
from fractions import Fraction

import pytest

from emerit.prospect_aggregate import MAX_EVENTS, ProspectAggregate, from_json
from emerit.prospect_event import interpret

LIMIT = 65536  # Test fixture limit; the runtime owner selects its own measured policy.


def _event(*values):
    return interpret({"Materials": [{"Name": "platinum", "Proportion": value} for value in values]})


def _aggregate(*events):
    result = ProspectAggregate()
    for event in events:
        result.add(event)
    return result


def _roundtrip(aggregate):
    payload = aggregate.to_json(max_bytes=LIMIT)
    assert payload is not None
    received = from_json(payload, expected_events=aggregate.events, max_bytes=LIMIT)
    assert received is not None
    return received


def test_duplicate_and_zero_have_distinct_mention_presence_and_mass_fraction():
    aggregate = _aggregate(_event(25, 25), _event(0))
    item = aggregate.materials["platinum"]
    assert (aggregate.events, item.known_events, item.positive_events) == (2, 2, 1)
    assert Fraction(item.known_sum_units, 1 << 1074) == 25
    assert aggregate.presence("platinum") == 0.5
    assert aggregate.mass_fraction("platinum") == 0.125
    received = _roundtrip(aggregate)
    assert received.materials == aggregate.materials
    assert received.mass_fraction("platinum") == 0.125


def test_conflict_omission_and_unattributable_entry_block_complete_metrics():
    conflict = _aggregate(_event(25, 70), _event(0))
    assert conflict.materials["platinum"].unknown_named_events == 1
    assert conflict.presence("platinum") is None
    assert conflict.mass_fraction("platinum") is None
    missing = _aggregate(_event(25), interpret({"Materials": []}))
    assert missing.mass_fraction("platinum") is None
    unknown = _aggregate(interpret({"Materials": [{"Name": "platinum", "Proportion": 25}, {}]}))
    assert unknown.materials["platinum"].known_events == 1
    assert unknown.unattributable_events == 1
    assert unknown.presence("platinum") is None
    assert _roundtrip(unknown).mass_fraction("platinum") is None


def test_exact_zero_and_underflowing_positive_ratio_are_distinct():
    zero = _aggregate(_event(0))
    assert zero.presence("platinum") == 0.0
    assert zero.mass_fraction("platinum") == 0.0
    tiny = _aggregate(_event(math.ulp(0.0)))
    assert tiny.presence("platinum") == 1.0
    assert tiny.materials["platinum"].known_sum_units == 1
    assert tiny.mass_fraction("platinum") is None
    assert _roundtrip(tiny).mass_fraction("platinum") is None
    normal = _aggregate(_event(0.1))
    assert normal.mass_fraction("platinum") == 0.001


def test_incremental_sum_and_grouped_roundtrip_match_independent_rational_oracle():
    values = [0.1, 100.0, 0.0, math.ulp(0.0), 0.1, 2.5, math.nextafter(1.0, 2.0)] * 25
    direct = _aggregate(*(_event(value) for value in values))
    reverse = _aggregate(*(_event(value) for value in reversed(values)))
    parts = [
        _roundtrip(_aggregate(*(_event(value) for value in values[i : i + 13]))) for i in range(0, len(values), 13)
    ]
    merged = ProspectAggregate()
    for part in reversed(parts):
        merged.merge(part)
    direct_value = direct.materials["platinum"].known_sum_units
    assert direct_value == reverse.materials["platinum"].known_sum_units == merged.materials["platinum"].known_sum_units
    assert Fraction(direct_value, 1 << 1074) == sum((Fraction.from_float(v) for v in values), Fraction())
    assert abs(float(Fraction(direct_value, 1 << 1074)) - math.fsum(values)) <= math.ulp(math.fsum(values))
    assert _roundtrip(merged).materials == direct.materials


def test_merge_with_incomplete_session_preserves_unknown_not_subset_average():
    complete = _aggregate(_event(25))
    incomplete = _aggregate(interpret({"Materials": []}))
    complete.merge(_roundtrip(incomplete))
    assert complete.events == 2
    assert complete.mass_fraction("platinum") is None


def test_json_limits_apply_in_bytes_before_parsing_and_invalid_bounds_raise():
    aggregate = _aggregate(_event(25))
    raw = aggregate.to_json(max_bytes=LIMIT)
    assert raw is not None
    assert aggregate.to_json(max_bytes=len(raw.encode()) - 1) is None
    assert from_json(raw, expected_events=1, max_bytes=len(raw.encode()) - 1) is None
    assert from_json(raw.encode(), expected_events=1, max_bytes=LIMIT) is not None
    assert from_json(b"\xff", expected_events=1, max_bytes=LIMIT) is None
    assert from_json(raw, expected_events=2, max_bytes=LIMIT) is None
    with pytest.raises(ValueError):
        from_json(raw, expected_events=MAX_EVENTS + 1, max_bytes=LIMIT)
    with pytest.raises(ValueError):
        from_json(raw, expected_events=True, max_bytes=LIMIT)
    with pytest.raises(ValueError):
        from_json(raw, expected_events=1, max_bytes=0)


def test_oversized_json_is_refused_before_json_decode(monkeypatch):
    from emerit import prospect_aggregate

    def forbidden_parse(*_args, **_kwargs):
        raise AssertionError("An oversized document must not be parsed")

    monkeypatch.setattr(prospect_aggregate.json, "loads", forbidden_parse)
    assert from_json("x" * 11, expected_events=0, max_bytes=10) is None
    assert from_json("é" * 6, expected_events=0, max_bytes=10) is None


@pytest.mark.parametrize("bad", ["", "00", "+1", "-1", " 1", "1e0", "١", "9" * 500])
def test_noncanonical_or_oversize_integer_string_is_refused(bad):
    payload = _aggregate(_event(25)).to_json(max_bytes=LIMIT)
    doc = json.loads(payload)
    doc["materials"]["platinum"]["known_sum_units"] = bad
    assert from_json(json.dumps(doc), expected_events=1, max_bytes=LIMIT) is None


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("known_events", True),
        ("known_events", 2),
        ("positive_events", 2),
        ("unknown_named_events", 1),
        ("known_max", None),
        ("known_max", 24),
        ("known_sum", 24),
        ("known_sum", float("nan")),
    ],
)
def test_inconsistent_evidence_is_refused(key, bad):
    doc = json.loads(_aggregate(_event(25)).to_json(max_bytes=LIMIT))
    doc["materials"]["platinum"][key] = bad
    assert from_json(json.dumps(doc), expected_events=1, max_bytes=LIMIT) is None


def test_impossible_positive_minimum_and_sum_over_max_are_refused():
    tiny = math.ulp(0.0)
    doc = json.loads(_aggregate(_event(tiny), _event(tiny)).to_json(max_bytes=LIMIT))
    item = doc["materials"]["platinum"]
    item["known_sum_units"] = "1"
    item["known_sum"] = tiny
    assert from_json(json.dumps(doc), expected_events=2, max_bytes=LIMIT) is None

    doc = json.loads(_aggregate(_event(25), _event(0)).to_json(max_bytes=LIMIT))
    item = doc["materials"]["platinum"]
    item["known_sum_units"] = str(50 * (1 << 1074))
    item["known_sum"] = 50
    assert from_json(json.dumps(doc), expected_events=2, max_bytes=LIMIT) is None


def test_no_known_value_has_null_max_while_known_zero_has_real_zero():
    unknown = _aggregate(_event(None))
    unknown_item = _roundtrip(unknown).materials["platinum"]
    assert unknown_item.known_max is None and unknown_item.known_sum_units == 0
    zero = _aggregate(_event(0))
    zero_item = _roundtrip(zero).materials["platinum"]
    assert zero_item.known_max == 0.0 and zero_item.known_events == 1
    doc = json.loads(unknown.to_json(max_bytes=LIMIT))
    doc["materials"]["platinum"]["unknown_named_events"] = 0
    assert from_json(json.dumps(doc), expected_events=1, max_bytes=LIMIT) is None


def test_duplicate_json_keys_and_future_schema_are_refused():
    raw = _aggregate(_event(25)).to_json(max_bytes=LIMIT)
    assert from_json(raw.replace('"schema":1', '"schema":1,"schema":1'), expected_events=1, max_bytes=LIMIT) is None
    assert from_json(raw.replace('"schema":1', '"schema":2'), expected_events=1, max_bytes=LIMIT) is None


def test_validated_count_cannot_overflow_or_partially_mutate():
    aggregate = _aggregate(_event(25))
    aggregate.events = MAX_EVENTS
    before = dict(aggregate.materials)
    with pytest.raises(ValueError):
        aggregate.add(_event(1))
    assert aggregate.events == MAX_EVENTS and aggregate.materials == before
