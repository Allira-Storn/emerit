# SPDX-License-Identifier: GPL-3.0-or-later
"""Local possibilities preserve unknowns, all methods and the target boundary."""

from __future__ import annotations

import copy
import json
from dataclasses import replace

import pytest

from emerit import mining_presence
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.rules import load_rules
from emerit.storage import repo

ADDRESS = 341_001
NAME = "Synthetic D341 Target"
STAMP = "2026-10-19T11:00:00Z"


@pytest.fixture
def rules():
    return load_rules()


def facts():
    return {key: [] for key in mining_presence.TABLE_COLUMNS}


def ring(klass="metallic", *, name=None, body=1):
    return {
        "system_address": ADDRESS,
        "body_id": body,
        "body_name": f"{NAME} {body}",
        "rings": json.dumps([{"name": name or f"{NAME} {body} A Ring", "class": klass}]),
        "observed_at": STAMP,
        "source": "journal",
    }


def body(klass="Rocky body", landable=True):
    return {
        "system_address": ADDRESS,
        "body_id": 3,
        "body_name": f"{NAME} 3",
        "planet_class": klass,
        "body_class": "rocky",
        "landable": landable,
        "observed_at": STAMP,
        "source": "journal",
    }


def classify(received, rules):
    return mining_presence.classify(ADDRESS, NAME, received, rules)


def test_all_methods_and_planetary_rules_are_used_without_a_ship(rules):
    received = facts()
    received["body_rings"] = [ring(), ring("icy", body=2), ring(None, name=f"{NAME} 1 B Ring")]
    received["bodies"] = [body()]
    before = copy.deepcopy(received)
    result = classify(received, rules)
    assert result["status"] == "ready"
    assert {"platinum", "tritium", "serendibite", "thortveitite"} <= result["possible"]
    ring_facts = copy.deepcopy(received)
    ring_facts["bodies"] = []
    ring_result = classify(ring_facts, rules)
    assert ring_result["evidence"]["platinum"]["methods"] == ("laser", "abrasion", "subsurface", "core")
    assert ring_result["evidence"]["serendibite"]["methods"] == ("core",)
    assert result["evidence"]["thortveitite"]["methods"] == ("planetary",)
    assert "benitoite" in result["unknown"] and "benitoite" not in result["possible"]
    groups = [result[key] for key in ("possible", "unknown", "not_matched")]
    assert set.union(*(set(group) for group in groups)) == MINEABLE_COMMODITIES
    assert not (groups[0] & groups[1] or groups[0] & groups[2] or groups[1] & groups[2])
    assert result["known_sites"] == 3 and result["unknown_sites"] == 1
    assert received == before


@pytest.mark.parametrize("only", ["empty", "unknown", "belt"])
def test_missing_or_unknown_coverage_never_proves_absence(rules, only):
    received = facts()
    if only != "empty":
        received["body_rings"] = [ring(None) if only == "unknown" else ring("rocky", name=f"{NAME} 1 A Belt")]
    result = classify(received, rules)
    assert result["status"] == "insufficient"
    assert result["unknown"] == MINEABLE_COMMODITIES
    assert result["possible"] == result["not_matched"] == frozenset()
    assert result["known_sites"] == 0 and result["unknown_sites"] == (only == "unknown")


@pytest.mark.parametrize(
    "signal_name, signals, observed",
    [
        (f"{NAME} 1", {"Benitoite": 1}, False),
        (f"{NAME} 1", {"benitoite": 1}, False),
        (f"{NAME} 1 A Ring", {}, False),
        (f"{NAME} 1 A Ring", {"benitoite": 0}, False),
        (f"{NAME} 1 A Ring", {"benitoite": 1}, True),
    ],
)
def test_only_an_exact_positive_canonical_hotspot_is_a_presence(rules, signal_name, signals, observed):
    received = facts()
    received["body_rings"] = [ring(None), ring("metallic", body=2)]
    received["ring_signals"] = [
        {
            "system_address": ADDRESS,
            "body_name": signal_name,
            "signals": json.dumps(signals),
            "observed_at": STAMP,
            "source": "journal",
        }
    ]
    result = classify(received, rules)
    assert ("benitoite" in result["possible"]) is observed
    if observed:
        assert result["evidence"]["benitoite"]["presence"] == "observed"
        assert result["evidence"]["benitoite"]["class"] is None
        assert result["evidence"]["benitoite"]["methods"] == ()
    else:
        assert "benitoite" in result["unknown"]
    assert "platinum" in result["possible"]  # A missing/empty hotspot never vetoes a known class.


@pytest.mark.parametrize("landable, possible", [(True, True), (None, True), (False, False)])
def test_known_rocky_class_does_not_coerce_unknown_accessibility(rules, landable, possible):
    received = facts()
    received["bodies"] = [body(landable=landable)]
    result = classify(received, rules)
    assert ("thortveitite" in result["possible"]) is possible
    if possible:
        assert result["evidence"]["thortveitite"]["landable"] is landable
        assert ("accessibility_unknown" in result["reasons"]) is (landable is None)
    else:
        assert result["status"] == "insufficient"


@pytest.mark.parametrize("state", ["exhausted", "discarded"])
def test_depletion_qualifies_the_deposit_not_the_entire_planet(rules, state):
    received = facts()
    received["ground_deposits"] = [
        {
            "system_address": ADDRESS,
            "body_name": f"{NAME} 3",
            "commodity": "thortveitite",
            "state": state,
            "updated_at": STAMP,
            "source": "manual",
        }
    ]
    result = classify(received, rules)
    assert "thortveitite" in result["possible"]
    assert result["evidence"]["thortveitite"]["presence"] == "observed"
    assert result["evidence"]["thortveitite"]["landable"] is None
    assert "accessibility_unknown" in result["reasons"]
    received["ground_deposits"][0]["commodity"] = None
    assert classify(received, rules)["status"] == "insufficient"  # Unqualified capture is not presence.


def test_localized_extraction_is_presence_without_importing_effort_or_rate(rules):
    received = facts()
    received["mining_sessions"] = [
        {
            "system_address": ADDRESS,
            "body_name": f"{NAME} 1 A Ring",
            "vehicle": None,
            "refined": json.dumps({"benitoite": 2, "platinum": 0, "gold": -1}),
            "ended_at": STAMP,
        }
    ]
    result = classify(received, rules)
    assert result["possible"] == {"benitoite"}
    assert result["evidence"]["benitoite"]["source"] == "journal"
    received["mining_sessions"][0].update(body_name=f"{NAME} 3", vehicle="rhino", refined='{"thortveitite":2}')
    assert classify(received, rules)["possible"] == {"thortveitite"}


def test_scoped_facts_order_and_compatibility_revisions_are_exact(rules):
    received = facts()
    received["body_rings"] = [ring(), ring("icy", body=2)]
    first = classify(received, rules)
    received["body_rings"].reverse()
    assert classify(received, rules) == first
    received["body_rings"][0]["observed_at"] = "2026-10-19T12:00:00Z"
    assert classify(received, rules)["facts_revision"] != first["facts_revision"]
    changed_rules = replace(rules, planetary={**rules.planetary, "thortveitite": ("icy",)})
    assert classify(received, changed_rules)["rules_revision"] != first["rules_revision"]
    received["body_rings"][0]["system_address"] += 1
    with pytest.raises(ValueError, match="Foreign"):
        classify(received, rules)


def test_reader_is_scoped_and_grouped_once_per_table(conn, rules):
    repo.upsert_system(conn, ADDRESS, NAME, 0, 0, 0, STAMP)
    repo.upsert_body(conn, ADDRESS, NAME, 3, f"{NAME} 3", "Rocky body", "rocky", True, 1, 1, STAMP, "journal")
    repo.upsert_body(conn, ADDRESS + 1, "Other", 3, "Other 3", "Icy body", "icy", True, 1, 1, STAMP, "journal")
    queries = []
    conn.set_trace_callback(queries.append)
    try:
        result = mining_presence.read(conn, ADDRESS, rules)
    finally:
        conn.set_trace_callback(None)
    assert result["address"] == ADDRESS and "thortveitite" in result["possible"]
    selects = [query for query in queries if query.startswith("SELECT")]
    assert len(selects) == 7
    assert all(f"system_address = {ADDRESS}" in query for query in selects)
    assert all(
        "journal_events" not in query and "sales" not in query and "candidates" not in query for query in selects
    )


@pytest.mark.parametrize("bound", ["MAX_ROWS", "MAX_BYTES"])
def test_reader_budget_refuses_partial_positive_results(conn, rules, monkeypatch, bound):
    repo.upsert_body(conn, ADDRESS, NAME, 3, f"{NAME} 3", "Rocky body", "rocky", True, 1, 1, STAMP, "journal")
    monkeypatch.setattr(mining_presence, bound, 0)
    result = mining_presence.read(conn, ADDRESS, rules, system_name=NAME)
    assert result["status"] == "failed" and result["reasons"] == ("budget_exceeded",)
    assert result["unknown"] == MINEABLE_COMMODITIES and not result["possible"]
    assert result["facts_revision"] is None and not result["evidence"]
