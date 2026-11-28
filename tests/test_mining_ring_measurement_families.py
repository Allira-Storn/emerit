"""Ring measurements qualify only the mining family they actually describe."""

from __future__ import annotations

from copy import deepcopy

import pytest

from emerit import rank_prose
from emerit.candidates import _apply_ring_measurements
from emerit.rules import VerificationRules

RULES = VerificationRules(prospect_min_asteroids=10, prospect_min_share=0.05, prospect_min_core_rate=0.02)


def option(method: str | None, share: float, *, ring: str = "Synthetic A Ring", samples: int = 100) -> dict:
    return {
        "commodity": f"mineral_{method}",
        "method": method,
        "site": ring,
        "usable": True,
        "market_usable": True,
        "sell_price": 100,
        "index": 1.0,
        "prospect": {"ring": ring, "asteroids": samples, "hits": 3, "share": share, "method": method},
    }


@pytest.mark.parametrize(
    ("laser", "core"),
    [
        (0.04, 0.03),
        (0.06, 0.01),
        (0.04, 0.01),
        (0.06, 0.03),
    ],
)
def test_unqualified_surface_and_core_counts_do_not_trigger_distinct_asteroid_thresholds(laser, core):
    options = [option("laser", laser), option("core", core)]
    expected = {row["method"]: deepcopy(row) for row in options}
    rows, weak = _apply_ring_measurements(options, RULES)
    assert {row["method"]: row for row in rows} == expected
    assert not weak


def test_unknown_family_does_not_become_surface_or_prove_the_whole_ring_weak():
    unknown = option(None, 0.0)
    rows, weak = _apply_ring_measurements([option("laser", 0.04), unknown], RULES)
    assert {row["method"]: row["usable"] for row in rows} == {"laser": True, None: True}
    assert next(row for row in rows if row["method"] is None)["prospect"]["method"] is None
    assert not weak


def test_unmeasured_family_does_not_prove_the_whole_ring_weak():
    unknown_core = option("core", 0.0)
    unknown_core["prospect"] = None
    rows, weak = _apply_ring_measurements([option("laser", 0.04), unknown_core], RULES)
    assert {row["method"]: row["usable"] for row in rows} == {"laser": True, "core": True}
    assert next(row for row in rows if row["method"] == "core")["prospect"] is None
    assert not weak


def test_stale_order_stays_unusable_without_fabricating_a_weak_ring_verdict():
    stale = option("core", 0.0)
    stale.update(prospect=None, usable=False, market_usable=False)
    rows, weak = _apply_ring_measurements([option("laser", 0.04), stale], RULES)
    by_method = {row["method"]: row for row in rows}
    assert by_method["laser"]["usable"] and not by_method["core"]["usable"]
    assert by_method["core"]["market_usable"] is False and by_method["core"]["prospect"] is None
    assert not weak


@pytest.mark.parametrize("reason", ["unknown_method", "role_unavailable"])
def test_fresh_market_fact_still_prevents_an_unproved_weak_ring_verdict(reason):
    other = option(None if reason == "unknown_method" else "core", 0.0)
    other.update(prospect=None, usable=False, market_usable=True)
    rows, weak = _apply_ring_measurements([option("laser", 0.04), other], RULES)
    by_method = {row["method"]: row for row in rows}
    assert by_method["laser"]["usable"] and not by_method[other["method"]]["usable"]
    assert by_method[other["method"]]["market_usable"] is True
    assert by_method[other["method"]]["prospect"] is None
    assert not weak


def test_too_few_samples_are_not_a_low_content_verdict():
    rows, weak = _apply_ring_measurements([option("core", 0.01, samples=9)], RULES)
    assert rows[0]["usable"] and not weak


def test_surface_session_does_not_establish_core_threshold():
    rows, weak = _apply_ring_measurements(
        [option("laser", 0.04), option("core", 0.01)], RULES, mined=frozenset({"synthetic a ring"})
    )
    assert {row["method"]: row["usable"] for row in rows} == {"laser": True, "core": True}
    assert next(row for row in rows if row["method"] == "core")["prospect"]["share"] == 0.01
    assert not weak


@pytest.mark.parametrize("excluded_method", ["laser", "core"])
def test_ring_session_does_not_reactivate_an_existing_method_exclusion(excluded_method):
    with rank_prose.structured():
        reason = rank_prose.text("site ou méthode de minage à confirmer")
        results = []
        for mined in (frozenset(), frozenset({"synthetic a ring"})):
            laser = option("laser", 0.04)
            core = option("core", 0.01)
            blocked = laser if excluded_method == "laser" else core
            blocked.update(usable=False, market_usable=True, reason=reason)
            rows, weak = _apply_ring_measurements([laser, core], RULES, mined=mined)
            by_method = {row["method"]: row for row in rows}
            assert by_method[excluded_method] is blocked
            assert blocked["usable"] is False and blocked["market_usable"] is True
            assert blocked["reason"] is reason and rank_prose.is_owned(reason)
            assert by_method["core" if excluded_method == "laser" else "laser"]["usable"] is True
            assert not weak
            results.append(by_method)
    assert results[0] == results[1]


def test_ring_measurements_stay_local_to_their_ring():
    rows, weak = _apply_ring_measurements(
        [option("laser", 0.04), option("laser", 0.06, ring="Synthetic B Ring")], RULES
    )
    assert {row["site"]: row["usable"] for row in rows} == {"Synthetic A Ring": True, "Synthetic B Ring": True}
    assert {row["site"]: row["prospect"]["share"] for row in rows} == {
        "Synthetic A Ring": 0.04,
        "Synthetic B Ring": 0.06,
    }
    assert not weak


def test_legacy_option_without_method_is_not_promoted_to_a_surface_method():
    old = option("laser", 0.04)
    del old["method"]
    rows, weak = _apply_ring_measurements([old], RULES)
    assert rows[0]["usable"] and not weak
    assert "method" not in rows[0] and rows[0]["prospect"]["method"] == "laser"


def test_existing_structured_exclusion_reason_survives_sorting_without_a_weak_ring():
    with rank_prose.structured():
        reason = rank_prose.text("mesuré ici")
        blocked = option("core", 0.01)
        blocked.update(usable=False, market_usable=True, reason=reason)
        rows, weak = _apply_ring_measurements([option("laser", 0.04), blocked], RULES)
    by_method = {row["method"]: row for row in rows}
    assert by_method["laser"]["usable"] and not by_method["core"]["usable"]
    assert by_method["core"]["reason"] is reason and rank_prose.is_owned(reason)
    assert not weak
