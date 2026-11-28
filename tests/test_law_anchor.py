# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Mining sale calibration, squadron rounding and penalty history on synthetic systems."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import UTC, datetime
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import score, sheet, terms, trials
from emerit.app import present
from emerit.app.engine import AppEngine
from emerit.app.live import LiveTracker
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.powerplay import iso_utc
from emerit.records import PPObservation
from emerit.rules import merits_before_advantage, merits_with_advantage
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_candidates import NOW, RULES, _ago, _market, _ring, _station
from tests.test_candidates import _system as _candidate_system

POWER = "Arissa Lavigny-Duval"
K = RULES.score.merits_coefficient  # Shipped law at the no-penalty level.
JOINED = "2025-04-21T12:15:00Z"
SQUADRON = {
    "name": "Orchard Survey",
    "faction": "Orchard Cooperative",
    "principal": "powerplay_merits",
    "faction_advantage": "mining",
    "joined_at": JOINED,
    "changed_at": "2025-04-21T17:00:00Z",  # The manual change follows the journal membership event.
}
VULNERABLE, SECONDARY, BASELINE = 10, 20, 30


def _world(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (900, 1, 'X', '2025-04-01T09:00:00Z', '2025-04-01T12:00:00Z', 'FSDJump', 1, '[]', 0, '[]', '[]',"
        " 1, 1)"
    )
    for address, name, power, state, faction in (
        (VULNERABLE, "Juniper Reach", "Zemina Torval", "Exploited", "Juniper Guild"),
        (SECONDARY, "Amber Reach", "Pranav Antal", "Exploited", "Amber Assembly"),
        (BASELINE, "Baseline Reach", "Li Yong-Rui", "Exploited", "Orchard Cooperative."),
    ):
        _place(conn, address, name, power, state, faction)


def _place(conn: sqlite3.Connection, address: int, name: str, power: str, state: str, faction: str = "") -> None:
    conn.execute(
        "INSERT INTO systems (system_address, name, first_seen_at, last_seen_at, controlling_power, powerplay_state,"
        " controlling_faction) VALUES (?, ?, '2025-04-01T00:00:00Z', '2025-04-30T00:00:00Z', ?, ?, ?)"
        " ON CONFLICT(system_address) DO UPDATE SET powerplay_state = excluded.powerplay_state",
        (address, name, power, state, faction),
    )


def _sale(
    conn: sqlite3.Connection,
    sale_id: int,
    address: int,
    power: str,
    merits: int,
    *,
    total: int = 10_000_000,
    state: str = "Exploited",
    sold_at: str = "2025-04-16T12:00:00Z",
) -> None:
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, station_type, commodity, tons, sell_price,"
        " total_sale, mined, merits, system_address, controlling_power, powerplay_state, pp_activity, rule_expects)"
        " VALUES (?, ?, 900, ?, 'Coriolis', 'platinum', 100, ?, ?, 1, ?, ?, ?, ?, 'undermining', 1)",
        (sale_id, sale_id, sold_at, total // 100, total, merits, address, power, state),
    )


def _donation(
    conn: sqlite3.Connection,
    donation_id: int,
    address: int,
    amount: int,
    merits: int,
    at: str,
    state: str = "Exploited",
) -> None:
    conn.execute(
        "INSERT INTO donations (donation_id, event_id, visit_id, completed_at, system_address, star_system,"
        " controlling_power, powerplay_state, pp_activity, faction, amount, merits) VALUES (?, ?, 900, ?, ?, 'S',"
        " 'Li Yong-Rui', ?, 'undermining', 'Aides', ?, ?)",
        (donation_id, 5000 + donation_id, at, address, state, amount, merits),
    )


def _paid(total: int, factor: float = 1.0, *, vulnerability: float = 1.0, bonus: float = 0.15) -> int:
    """Calculate the base sale award independently and truncate before applying a squadron advantage."""
    return int(K * factor * vulnerability * (1.0 + bonus) * total / 1000 + 1e-9)


def _boosted(merits: int) -> int:
    """Apply the second truncation to a whole merit award."""
    return merits * 11 // 10


def test_the_squadron_advantage_is_undone_exactly() -> None:
    """A boosted integer award has an exact inverse even when simple division yields a fraction."""
    assert _boosted(59) == 64 and _boosted(38) == 41 and _boosted(52) == 57
    assert merits_before_advantage(64, 0.10) == 59 and merits_before_advantage(41, 0.10) == 38
    assert merits_before_advantage(57, 0.10) == 52
    assert 64 / 1.10 < 59 and 41 / 1.10 < 38
    for n in range(1, 60_000):
        m = _boosted(n)
        assert m % 11 != 10 and merits_before_advantage(m, 0.10) == n, n
    # Other bonus fractions and zero must also round-trip.
    assert all(merits_before_advantage(n * 12 // 10, 0.20) == n for n in range(1, 5_000))
    assert merits_before_advantage(64, 0.0) == 64 and merits_before_advantage(0, 0.10) == 0
    assert merits_before_advantage(6_794, 0.10) == 6_177 == _paid(57_100 * 139)


def test_the_merit_advantage_starts_when_you_join_and_counts_where_it_applies() -> None:
    """The main advantage starts at membership. A faction advantage also requires the relevant jurisdiction."""
    assert RULES.merit_advantage(SQUADRON, "2025-04-21T11:10:00Z") == 0.0
    assert RULES.merit_advantage(SQUADRON, "2025-04-21T14:30:00Z") == pytest.approx(0.10)
    assert RULES.merit_advantage(
        SQUADRON, "2025-04-27T10:59:00Z", system_faction="Orchard Cooperative."
    ) == pytest.approx(0.10)
    assert RULES.merit_advantage(None, "2025-04-27T10:59:00Z") == 0.0
    # Without a journal membership event, the manually entered date applies.
    assert RULES.merit_advantage({**SQUADRON, "joined_at": ""}, "2025-04-21T14:30:00Z") == 0.0
    assert RULES.merit_advantage({**SQUADRON, "principal": "mining"}, "2025-04-27T10:59:00Z") == 0.0
    at_home = {**SQUADRON, "principal": "mining", "faction_advantage": "powerplay_merits"}
    assert RULES.merit_advantage(
        at_home, "2025-04-27T10:59:00Z", system_faction="Orchard Cooperative."
    ) == pytest.approx(0.10)
    assert RULES.merit_advantage(at_home, "2025-04-27T10:59:00Z", system_faction="Autre") == 0.0
    assert RULES.squadron_bonus(SQUADRON, "2025-04-27T10:59:00Z") == pytest.approx(0.10)


def test_the_calibration_takes_the_squadron_advantage_out_of_the_law(conn: sqlite3.Connection) -> None:
    """Two sales before joining and five after refer to the same underlying payout law."""
    _world(conn)
    repo.set_squadron_state(conn, SQUADRON)
    repo.set_system_penalties(conn, BASELINE, "Baseline Reach", "standard", "standard", 2886, "2025-04-29T15:30:00Z")
    totals = (7_420_000, 9_310_000, 12_450_000, 13_520_000, 2_450_000, 11_250_000, 8_770_000)
    for sale_id, total in enumerate(totals[:2], start=1):
        _sale(conn, sale_id, BASELINE, "Li Yong-Rui", _paid(total), total=total, sold_at="2025-04-20T12:00:00Z")
    # After membership and before manual configuration.
    _sale(conn, 3, BASELINE, "Li Yong-Rui", _boosted(_paid(totals[2])), total=totals[2], sold_at="2025-04-21T14:30:00Z")
    for sale_id, total in enumerate(totals[3:], start=4):
        _sale(
            conn, sale_id, BASELINE, "Li Yong-Rui", _boosted(_paid(total)), total=total, sold_at="2025-04-27T12:00:00Z"
        )
    calibration = score.calibrate(conn, RULES, power=POWER)
    assert calibration.merits_samples == 7
    assert calibration.merits_coefficient == pytest.approx(K, rel=0.0005)
    assert calibration.system_ratios[BASELINE] == pytest.approx(1.0, abs=0.001)
    # Without the squadron, five of seven sales would inflate the fitted law.
    repo.set_squadron_state(conn, dict.fromkeys(SQUADRON, ""))
    inflated = score.calibrate(conn, RULES, power=POWER)
    assert inflated.merits_coefficient == pytest.approx(K * 1.10, rel=0.0005)


def test_a_donation_made_after_joining_gives_the_same_rate(conn: sqlite3.Connection) -> None:
    """Inverting integer squadron awards restores the overlap between donation rate intervals."""
    _world(conn)
    repo.set_squadron_state(conn, SQUADRON)
    _donation(conn, 1, BASELINE, 1_000_000, 59, "2025-04-08T13:05:00Z")
    _donation(conn, 2, BASELINE, 1_000_000, 64, "2025-04-24T13:30:00Z")
    _donation(conn, 3, BASELINE, 650_000, 41, "2025-04-25T20:00:00Z")
    rates = score.donation_rates(conn, RULES, POWER)[BASELINE]
    assert rates["donations"] == 3 and rates["low"] < rates["high"]
    assert rates["low"] == pytest.approx(59 / 1.15, abs=0.002) and rates["high"] == pytest.approx(
        39 / 0.65 / 1.15, abs=0.002
    )
    assert rates["low"] <= rates["rate"] <= rates["high"]
    # Naive division makes the post-membership intervals disjoint.
    assert (41 + 1) / 1.10 / 0.65 / 1.15 < 59 / 1.15
    # Without membership information the median of the interval midpoints is used.
    repo.set_squadron_state(conn, dict.fromkeys(SQUADRON, ""))
    raw = score.donation_rates(conn, RULES, POWER)[BASELINE]
    assert raw["rate"] > rates["high"]


def _three_systems(conn: sqlite3.Connection) -> None:
    """Two systems pay half the baseline rate. A third has a squadron adjustment and no initial penalty reading."""
    _world(conn)
    repo.set_squadron_state(conn, SQUADRON)
    for address, name in ((VULNERABLE, "Juniper Reach"), (SECONDARY, "Amber Reach")):
        repo.set_system_penalties(conn, address, name, "standard", "very_high", 2884, "2025-04-16T14:48:00Z")
    totals = (14_860_000, 3_840_000, 9_000_000)
    for sale_id, total in enumerate(totals, start=1):
        _sale(conn, sale_id, VULNERABLE, "Zemina Torval", _paid(total, 0.5, vulnerability=1.5), total=total)
    for sale_id, total in enumerate(totals, start=11):
        _sale(conn, sale_id, SECONDARY, "Pranav Antal", _paid(total, 0.5), total=total)
    for sale_id in range(21, 34):
        total = 9_000_000 + 37_000 * sale_id
        _sale(
            conn, sale_id, BASELINE, "Li Yong-Rui", _boosted(_paid(total)), total=total, sold_at="2025-04-28T12:00:00Z"
        )


def _absolute(calibration: score.Calibration, address: int) -> float:
    """Return the normalized payout per thousand credits before applying other multipliers."""
    learned = calibration.merits_coefficient is not None and calibration.merits_samples >= RULES.score.min_samples
    return calibration.system_ratios[address] * (calibration.merits_coefficient if learned else K)


def test_one_penalty_reading_no_longer_moves_the_law(conn: sqlite3.Connection) -> None:
    """A first baseline reading keeps each system's predicted absolute payout stable."""
    _three_systems(conn)
    before = score.calibrate(conn, RULES, power=POWER)
    # Without a baseline reading, use the reference in the rules file.
    assert before.merits_coefficient is None and before.merits_samples == 0 and before.coefficient_note == ""
    assert score.coefficient_base(before, RULES) == "standard:standard"
    assert before.system_ratios[VULNERABLE] == pytest.approx(0.5, abs=0.002)
    assert before.system_ratios[SECONDARY] == pytest.approx(0.5, abs=0.002)
    assert before.system_ratios[BASELINE] == pytest.approx(1.0, abs=0.002)
    assert before.penalties["standard:very_high"] == pytest.approx(0.5, abs=0.002)
    assert before.penalty_samples == {"standard:very_high": 6}
    reference = score.max_system_factor(before, RULES, POWER)
    assert reference["value"] == 1.5 and reference["focused_value"] == 1.826
    repo.set_system_penalties(conn, BASELINE, "Baseline Reach", "standard", "standard", 2886, "2025-04-29T15:30:00Z")
    after = score.calibrate(conn, RULES, power=POWER)
    assert after.merits_samples == 13 and "13 vente(s) en pénalités Standard/Standard" in after.coefficient_note
    assert after.merits_coefficient == pytest.approx(K, rel=0.0005)
    assert score.coefficient_base(after, RULES) == "standard:standard"
    for address in (VULNERABLE, SECONDARY, BASELINE):
        assert after.system_ratios[address] == pytest.approx(before.system_ratios[address], abs=0.002), address
        assert _absolute(after, address) == pytest.approx(_absolute(before, address), rel=0.002), address
    assert after.penalties["standard:very_high"] == pytest.approx(before.penalties["standard:very_high"], abs=0.002)
    assert score.max_system_factor(after, RULES, POWER)["value"] == reference["value"]
    # The absolute predicted payout stays constant when the reading arrives.
    here = trials.TrialSummary(sessions=1, tons=60, mining_seconds=3600)
    context = score.Context(activity="undermining", bonus=0.15, ssp="moderate", bfp="high")
    scores = [score.score_candidate(200_000, "laser", here, c, RULES, context).merits_per_hour for c in (before, after)]
    assert scores[1] == pytest.approx(scores[0], rel=0.002)


def test_too_few_standard_sales_leave_the_rules_law_and_keep_your_yields(conn: sqlite3.Connection) -> None:
    """Below the calibration threshold, the shipped law and the measured local yield are both available."""
    _world(conn)
    repo.set_system_penalties(conn, BASELINE, "Baseline Reach", "standard", "standard", 2886, "2025-04-29T15:30:00Z")
    for sale_id, total in enumerate((9_000_000, 11_000_000), start=1):
        _sale(conn, sale_id, BASELINE, "Li Yong-Rui", _paid(total, 1.3), total=total)
    calibration = score.calibrate(conn, RULES, power=POWER)
    assert calibration.merits_coefficient is None and RULES.score.min_samples == 3
    assert calibration.system_ratios[BASELINE] == pytest.approx(1.3, abs=0.003) and calibration.system_samples == {
        BASELINE: 2
    }
    measured = score.Context(activity="undermining", system_ratio=1.3, system_samples=2)
    factor = score.penalty_factor(measured, calibration, RULES)
    assert factor.value == 1.3 and factor.source == "toi"
    here = trials.TrialSummary(sessions=1, tons=60, mining_seconds=3600)
    result = score.score_candidate(200_000, "laser", here, calibration, RULES, measured)
    assert result.merits_per_ton.source == "règles" and "loi du fichier de règles" in result.merits_per_ton.detail
    # The third sale meets the calibration threshold.
    _sale(conn, 3, BASELINE, "Li Yong-Rui", _paid(10_000_000, 1.3), total=10_000_000)
    learned = score.calibrate(conn, RULES, power=POWER)
    assert learned.merits_coefficient == pytest.approx(1.3 * K, rel=0.001)
    assert learned.system_ratios[BASELINE] == pytest.approx(1.0, abs=0.002)


def test_an_unknown_ssp_still_counts_the_known_bfp() -> None:
    """A known frontline penalty affects the estimate when the system strength penalty is unknown."""
    none = score.Calibration()
    deep = score.Context(activity="undermining", bfp="very_high", estimated=True, readings=14)
    factor = score.penalty_factor(deep, none, RULES)
    assert factor.value == 0.5 and factor.source == "règles"
    assert (
        factor.detail.startswith(f"BFP {terms.term('penalty_level', 'very_high')}, indicatif (")
        and "sur le seul BFP" in factor.detail
    )
    assert "SSP non relevée, non comptée" in factor.detail and "niveau déduit de tes 14 relevé(s)" in factor.detail
    strong = score.penalty_factor(score.Context(activity="undermining", ssp="high"), none, RULES)
    assert strong.value == 0.667 and "sur le seul SSP" in strong.detail and "BFP non relevée" in strong.detail
    # A known axis at the baseline level contributes no penalty.
    near = score.penalty_factor(score.Context(activity="undermining", bfp="standard"), none, RULES)
    assert (
        near.value is None
        and near.detail == f"BFP {terms.term('penalty_level', 'standard')} : SSP non relevée, non comptée"
    )
    # A measured pair cannot price an individual axis in isolation.
    learned = score.Calibration(penalties={"standard:very_high": 0.47}, penalty_samples={"standard:very_high": 9})
    assert score.penalty_factor(deep, learned, RULES).value == 0.5
    yours = score.Calibration(merits_coefficient=K, merits_samples=13, lot_tons=1.0, lot_samples=13)
    here = trials.TrialSummary(sessions=1, tons=50, mining_seconds=3600)
    full = score.Context(activity="undermining", ssp="standard", bfp="standard")
    plain = score.score_candidate(100_000, "laser", here, yours, RULES, full)
    halved = score.score_candidate(100_000, "laser", here, yours, RULES, deep)
    assert plain.confidence == "B" and halved.confidence == "C"
    assert halved.merits_per_hour == pytest.approx(plain.merits_per_hour * 0.5, rel=0.01)


def test_wholly_unknown_penalties_take_the_assumed_level_of_the_rules() -> None:
    """With no readings, apply the fallback penalty specified by the loaded rules."""
    none = score.Calibration()
    blind = score.penalty_factor(score.Context(activity="undermining"), none, RULES)
    assert RULES.score.penalties_unknown == "standard:very_high"
    assert blind.value == 0.5 and blind.source == "règles"
    assert blind.detail == (
        f"pénalités non relevées (SSP, BFP) : comptées au niveau supposé SSP {terms.term('penalty_level', 'standard')} / BFP {terms.term('penalty_level', 'very_high')}"
        " (fichier de règles)"
    )
    # Compare a legacy law expressed at a penalized reference level.
    old = dataclasses.replace(
        RULES,
        score=dataclasses.replace(
            RULES.score,
            merits_coefficient=0.3384,
            merits_coefficient_penalties="standard:very_high",
            penalties_unknown=None,
        ),
    )
    before = score.penalty_factor(score.Context(activity="undermining"), none, old)
    assert before.value is None and blind.value * K == 0.3384
    bare = dataclasses.replace(RULES, score=dataclasses.replace(RULES.score, penalties_unknown=None))
    uncounted = score.penalty_factor(score.Context(activity="undermining"), none, bare)
    assert uncounted.value is None and uncounted.detail == "pénalités non relevées (SSP, BFP) : non comptées"
    # System penalties apply only to undermining.
    ours = score.penalty_factor(score.Context(activity="reinforcement"), none, RULES)
    assert ours.value == 1.0 and "sans objet ici" in ours.detail


def _observe(conn: sqlite3.Connection, address: int, at: str, state: str, cycle: int) -> None:
    conn.execute(
        "INSERT INTO pp_observations (system_address, observed_at, source, event, controlling_power, powerplay_state,"
        " cycle_id, change_kind) VALUES (?, ?, 'journal', 'FSDJump', 'Zemina Torval', ?, ?, 'state')",
        (address, at, state, cycle),
    )


def _promoted_system(conn: sqlite3.Connection) -> None:
    """Change the system's Powerplay state between two independently measured penalty levels."""
    _world(conn)
    _place(conn, VULNERABLE, "Juniper Reach", "Zemina Torval", "Fortified")
    _observe(conn, VULNERABLE, "2025-04-14T10:00:00Z", "Exploited", 2884)
    _observe(conn, VULNERABLE, "2025-04-18T10:00:00Z", "Fortified", 2885)
    repo.set_system_penalties(conn, VULNERABLE, "Juniper Reach", "standard", "very_high", 2884, "2025-04-16T14:48:00Z")
    repo.set_system_penalties(conn, VULNERABLE, "Juniper Reach", "moderate", "very_high", 2885, "2025-04-20T08:20:00Z")
    for sale_id, total in enumerate((14_860_000, 3_840_000, 9_000_000), start=1):
        merits = _paid(total, 0.5, vulnerability=1.5)
        _sale(conn, sale_id, VULNERABLE, "Zemina Torval", merits, total=total, sold_at="2025-04-15T16:32:00Z")
    for sale_id, total in enumerate((8_000_000, 9_000_000, 10_000_000, 11_000_000), start=11):
        merits = _paid(total, 4 / 9, vulnerability=1.5)
        _sale(
            conn,
            sale_id,
            VULNERABLE,
            "Zemina Torval",
            merits,
            total=total,
            state="Fortified",
            sold_at="2025-04-21T12:00:00Z",
        )


def test_a_sale_only_takes_the_label_of_a_reading_made_in_its_state(conn: sqlite3.Connection) -> None:
    """Group sales by the Powerplay state in which they took place."""
    _promoted_system(conn)
    readings = repo.penalty_readings(conn)[VULNERABLE]
    assert [(r["ssp"], r["powerplay_state"], r["cycle_id"]) for r in readings] == [
        ("standard", "Exploited", 2884),
        ("moderate", "Fortified", 2885),
    ]
    assert repo.system_penalties(conn, VULNERABLE)["ssp"] == "moderate"
    calibration = score.calibrate(conn, RULES, power=POWER)
    assert calibration.penalty_samples == {"standard:very_high": 3, "moderate:very_high": 4}
    assert calibration.penalties["standard:very_high"] == pytest.approx(0.5, abs=0.002)
    assert calibration.penalties["moderate:very_high"] == pytest.approx(4 / 9, abs=0.002)
    # Only sales in the current state measure the system's current payout.
    assert calibration.system_samples == {VULNERABLE: 4} and calibration.stale_samples == {VULNERABLE: 3}
    assert calibration.system_ratios[VULNERABLE] == pytest.approx(4 / 9, abs=0.002)
    # A database predating reading history may contain only its current reading.
    conn.execute("DELETE FROM penalty_readings WHERE cycle_id = 2884")
    lone = score.calibrate(conn, RULES, power=POWER)
    assert lone.penalty_samples == {"moderate:very_high": 4}
    # After a second promotion no sale belongs to the new state.
    _place(conn, VULNERABLE, "Juniper Reach", "Zemina Torval", "Stronghold")
    promoted = score.calibrate(conn, RULES, power=POWER)
    assert (
        VULNERABLE not in promoted.system_ratios
        and promoted.system_samples == {}
        and promoted.stale_samples == {VULNERABLE: 7}
    )
    assert promoted.penalty_samples == {"moderate:very_high": 4}


def test_the_reading_history_is_kept_per_cycle_and_erased_with_its_reading(conn: sqlite3.Connection) -> None:
    """A correction replaces one cycle's reading and removal keeps older history."""
    _world(conn)
    repo.set_system_penalties(conn, VULNERABLE, "Juniper Reach", "standard", "high", 2884, "2025-04-16T14:10:00Z")
    repo.set_system_penalties(conn, VULNERABLE, "Juniper Reach", "standard", "very_high", 2884, "2025-04-16T14:48:00Z")
    assert [(r["bfp"], r["powerplay_state"]) for r in repo.penalty_readings(conn)[VULNERABLE]] == [
        ("very_high", "Exploited")
    ]
    repo.set_system_penalties(conn, VULNERABLE, "Juniper Reach", "moderate", "very_high", 2885, "2025-04-20T08:20:00Z")
    assert len(repo.penalty_readings(conn)[VULNERABLE]) == 2
    repo.set_system_penalties(conn, VULNERABLE, "Juniper Reach", None, None, 2886, "2025-04-25T10:00:00Z")
    assert repo.system_penalties(conn, VULNERABLE) is None
    assert [r["cycle_id"] for r in repo.penalty_readings(conn)[VULNERABLE]] == [2884]


def test_donations_made_in_another_state_do_not_probe_the_system_anymore(conn: sqlite3.Connection) -> None:
    """Only donations from the current state estimate its rate."""
    _promoted_system(conn)
    for donation_id in (1, 2, 3):
        _donation(conn, donation_id, VULNERABLE, 1_000_000, 37, "2025-04-15T20:58:00Z")
    for donation_id in (4, 5):
        _donation(conn, donation_id, VULNERABLE, 1_000_000, 33, "2025-04-20T19:47:00Z", state="Fortified")
    rates = score.donation_rates(conn, RULES, POWER)[VULNERABLE]
    assert rates["donations"] == 2 and rates["low"] == pytest.approx(33 / 1.15, abs=0.002)
    _place(conn, VULNERABLE, "Juniper Reach", "Zemina Torval", "Exploited")
    assert score.donation_rates(conn, RULES, POWER)[VULNERABLE]["donations"] == 3


def test_the_derivation_is_redone_when_the_shipped_law_changes(conn: sqlite3.Connection, settings: Settings) -> None:
    """A different reference coefficient changes the derived sale expectations."""
    same = trials.fingerprint(conn, settings, RULES)
    assert same == trials.fingerprint(conn, settings, RULES)
    halved = dataclasses.replace(RULES, score=dataclasses.replace(RULES.score, merits_coefficient=0.3384))
    assert trials.fingerprint(conn, settings, halved) != same
    wide = dataclasses.replace(
        RULES, verification=dataclasses.replace(RULES.verification, merits_pairing_ratio_high=3.0)
    )
    assert trials.fingerprint(conn, settings, wide) != same


def test_the_sale_plan_and_the_ring_verdict_carry_the_penalties_of_the_system(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """The sale plan and the ring verdict share the target system's penalty."""
    _candidate_system(conn, 5300, "Pena", "Pranav Antal", "Exploited", 53.0)
    _ring(conn, 5300, "Pena", 3, "Pena 1", [("Pena 1 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 5300, "Pena", 4, "Pena 1 A Ring", {"platinum": 1}, _ago(3), "eddn")
    _station(conn, 53001, 5300, "Pena Port", "L")
    _market(conn, 53001, "platinum", 200_000, 3000, 2)

    def plan() -> tuple[float, int]:
        candidate = engine.evaluate_one(conn, 5300, "Pena", settings, RULES, now=NOW)
        found = engine.sale_plan(conn, 5300, {"platinum": 100}, settings, RULES, candidate, NOW)
        assert found is not None
        return float(candidate.merit_score["penalty"]["value"]), int(found["total_merits"])

    full = int(K * 1.15 * 200_000 * 100 / 1000)
    assert plan() == (0.5, int(full * 0.5))
    repo.set_system_penalties(conn, 5300, "Pena", "standard", "standard", 2884, _ago(2), None)
    assert plan() == (1.0, full)
    repo.set_system_penalties(conn, 5300, "Pena", "moderate", "very_high", 2884, _ago(1), None)
    factor, merits = plan()
    assert factor == 0.42 and merits == int(K * 1.15 * 200_000 * 100 / 1000 * 0.42)


FORTIFIED_SYSTEM = 810_470
PLATINUM = 181_750
SALE_A, SALE_B, SALE_C, SALE_D = 134 * PLATINUM, 168 * PLATINUM, 213 * PLATINUM, 119 * PLATINUM


def _stamp(day: int, hour: int, minute: int = 0, second: int = 0) -> str:
    return iso_utc(datetime(2025, 4, day, hour, minute, second, tzinfo=UTC))


def _fortified_journal() -> list[dict[str, Any]]:
    """Generate sales before and after joining, an unpaired sale and a sale on a targeted day."""
    events: list[dict[str, Any]] = [
        {"timestamp": _stamp(20, 9), "event": "Fileheader", "part": 1, "gameversion": "4.4.1.1", "build": "r1"},
        {
            "timestamp": _stamp(20, 9),
            "event": "LoadGame",
            "Commander": "Example Pilot",
            "FID": "F_SYNTHETIC_71",
            "Ship": "type7",
        },
        {
            "timestamp": _stamp(20, 9, 30),
            "event": "FSDJump",
            "StarSystem": "Juniper Reach",
            "SystemAddress": FORTIFIED_SYSTEM,
            "StarPos": [10.0, 0.0, 0.0],
            "ControllingPower": "Zemina Torval",
            "Powers": ["Zemina Torval"],
            "PowerplayState": "Fortified",
        },
    ]
    total = [1_000]

    def sell(at: str, tons: int, price: int, merits: int | None) -> None:
        # MiningRefined establishes the cargo's provenance.
        events.append({"timestamp": at, "event": "MiningRefined", "Type": "$platinum_name;"})
        events.append(
            {
                "timestamp": at,
                "event": "MarketSell",
                "MarketID": 85_101,
                "Type": "platinum",
                "Count": tons,
                "SellPrice": price,
                "TotalSale": tons * price,
                "AvgPricePaid": 0,
            }
        )
        if merits is not None:
            total[0] += merits
            events.append(
                {
                    "timestamp": at,
                    "event": "PowerplayMerits",
                    "Power": "A. Lavigny-Duval",
                    "MeritsGained": merits,
                    "TotalMerits": total[0],
                }
            )

    # These baseline totals yield exact whole merits, fixing the median without rounding drift.
    for index, (tons, price) in enumerate(
        ((40, 312_500), (60, 312_500), (80, 312_500), (120, 312_500), (100, 375_000))
    ):
        sell(_stamp(20, 10 + index), tons, price, _paid(tons * price, 4 / 9, vulnerability=1.5))
    sell(_stamp(21, 11, 10), 134, PLATINUM, _paid(SALE_A, 4 / 9, vulnerability=1.5))
    sell(_stamp(21, 14, 30), 168, PLATINUM, _boosted(_paid(SALE_B, 4 / 9, vulnerability=1.5)))
    sell(_stamp(22, 15, 45), 119, PLATINUM, None)
    sell(_stamp(23, 8, 25), 213, PLATINUM, _boosted(_paid(SALE_C, 4 / 9, vulnerability=1.5, bonus=0.40)))
    return events


def _fortified_base(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2025-04-20T090000.01.log", _fortified_journal())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_squadron_state(conn, SQUADRON)
    repo.set_system_penalties(
        conn, FORTIFIED_SYSTEM, "Juniper Reach", "moderate", "very_high", 2885, "2025-04-20T08:20:00Z"
    )
    conn.execute("COMMIT")
    return conn


def _fortified_sales(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute("SELECT * FROM sales WHERE sell_price = ? ORDER BY sold_at", (PLATINUM,))
    return dict(zip("ABDC", (dict(row) for row in rows), strict=True))


def test_the_second_truncation_of_the_squadron_advantage() -> None:
    """Truncate the bonus applied to the whole base award and recover the original integer."""
    assert merits_with_advantage(59, 0.10) == 64 and merits_with_advantage(38, 0.10) == 41
    assert merits_with_advantage(6_177, 0.10) == 6_794 and merits_with_advantage(64, 0.0) == 64
    for n in range(1, 60_000):
        assert merits_with_advantage(n, 0.10) == _boosted(n), n
        assert merits_before_advantage(merits_with_advantage(n, 0.10), 0.10) == n


def test_a_sale_in_fortified_system_is_expected_to_the_merit(settings: Settings) -> None:
    """Apply penalties, membership and the recorded focus day to the expected payout."""
    conn = _fortified_base(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_focus(conn, FORTIFIED_SYSTEM, "Juniper Reach", "2025-04-23", True, "2025-04-23T07:00:00Z")
        conn.execute("COMMIT")
        assert trials.ensure_derived(conn, settings, RULES) is True
        fit = score.fit_law(conn, RULES, power=POWER)
        assert fit.reference == K and fit.coefficient is None
        assert fit.state_ratios[(FORTIFIED_SYSTEM, "Fortified")] == (pytest.approx(4 / 9, abs=1e-9), 8)
        sales = _fortified_sales(conn)
        # The sale and the squadron bonus are truncated separately.
        before_joining = int(K * (4 / 9) * 1.5 * 1.15 * SALE_A / 1000)
        with_squadron = int(1.10 * int(K * (4 / 9) * 1.5 * 1.15 * SALE_B / 1000))
        targeted = int(1.10 * int(K * (4 / 9) * 1.5 * 1.40 * SALE_C / 1000))
        assert (before_joining, with_squadron, targeted) == (12_637, 17_427, 26_899)
        for key, merits in (("A", before_joining), ("B", with_squadron), ("C", targeted)):
            sale = sales[key]
            assert sale["merits"] == merits and sale["expected_merits"] == merits, key
            assert sheet.sale_control(sale) == "+0% vs attendu", key
            state, text = present.sale_check(sale)
            assert state == present.DONE and "pénalités" not in text, key
        assert sales["C"]["expected_focused"] is None
        waiting = sales["D"]
        assert waiting["merits"] is None
        assert waiting["expected_merits"] == int(1.10 * int(K * (4 / 9) * 1.5 * 1.15 * SALE_D / 1000)) == 12_344
        assert sheet.sale_control(waiting) == "environ 12 344 mérites attendus, pas encore reçus"
        assert K * 1.5 * 1.15 * SALE_D / 1000 > 2 * waiting["expected_merits"]
        summary = trials.summarize(conn, FORTIFIED_SYSTEM).as_dict()
        assert summary["control_ratio"] == pytest.approx(1.0, abs=1e-4) and "yield_ratio" not in summary
    finally:
        conn.close()


def test_the_unread_target_for_the_sale_day_is_hinted_again(settings: Settings) -> None:
    """An unrecorded focus day explains the discrepancy until a positive or negative observation arrives."""
    conn = _fortified_base(settings)
    try:
        assert trials.ensure_derived(conn, settings, RULES) is True
        sales = _fortified_sales(conn)
        unread = sales["C"]
        plain = int(1.10 * int(K * (4 / 9) * 1.5 * 1.15 * SALE_C / 1000))
        assert plain == 22_095 and unread["expected_merits"] == plain
        assert unread["expected_focused"] == unread["merits"] == 26_899
        assert unread["merits"] / plain == pytest.approx(1.40 / 1.15, abs=1e-4)
        hint = "+22% vs attendu (⌖ cible Powerplay de ta puissance non relevée ce jour-là ?)"
        assert sheet.sale_control(unread) == hint
        state, text = present.sale_check(unread)
        assert state == present.INFO and "non relevée ce jour-là ?" in text and "pénalités" not in text
        # A focus-day outlier does not shift the baseline median.
        assert [sheet.sale_control(sales[key]) for key in "AB"] == ["+0% vs attendu"] * 2
        assert not [row for row in sales.values() if "pénalités du système" in sheet.sale_control(row)]
        # A recorded negative focus observation rules out that explanation.
        mark = trials.fingerprint(conn, settings, RULES)
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_focus(conn, FORTIFIED_SYSTEM, "Juniper Reach", "2025-04-23", False, "2025-04-23T07:00:00Z")
        conn.execute("COMMIT")
        assert trials.fingerprint(conn, settings, RULES) != mark and trials.ensure_derived(conn, settings, RULES)
        refused = _fortified_sales(conn)["C"]
        assert refused["expected_focused"] is None and sheet.sale_control(refused).startswith("+22% vs attendu (plus")
        conn.execute("BEGIN IMMEDIATE")
        repo.set_system_focus(conn, FORTIFIED_SYSTEM, "Juniper Reach", "2025-04-23", True, "2025-04-23T07:00:00Z")
        conn.execute("COMMIT")
        assert trials.ensure_derived(conn, settings, RULES) is True
        assert sheet.sale_control(_fortified_sales(conn)["C"]) == "+0% vs attendu"
    finally:
        conn.close()


def test_the_pairing_never_depends_on_what_the_sales_taught(settings: Settings) -> None:
    """Recalibrating the payout preserves the original pairings between sales and merit events."""
    conn = _fortified_base(settings)
    try:
        trials.ensure_derived(conn, settings, RULES)

        def paired() -> list[tuple[int, int | None, int | None]]:
            return [tuple(row) for row in conn.execute("SELECT event_id, merits, merits_event_id FROM sales")]

        first, expected = paired(), _fortified_sales(conn)["B"]["expected_merits"]
        assert len([row for row in first if row[1] is not None]) == 8
        assert trials.ensure_derived(conn, settings, RULES) is False
        # Changing these inputs recomputes expectations without relinking a sale.
        for change in (
            lambda: repo.set_system_penalties(conn, 77, "Ailleurs", "high", "high", 2886, "2025-04-25T10:00:00Z"),
            lambda: repo.set_squadron_state(conn, dict.fromkeys(SQUADRON, "")),
        ):
            mark = trials.fingerprint(conn, settings, RULES)
            conn.execute("BEGIN IMMEDIATE")
            change()
            conn.execute("COMMIT")
            assert trials.fingerprint(conn, settings, RULES) != mark
            assert trials.ensure_derived(conn, settings, RULES) is True and paired() == first
        # Removing membership changes the sale prediction while the local median remains stable.
        assert (
            _fortified_sales(conn)["B"]["expected_merits"] == int(K * (4 / 9) * 1.5 * 1.15 * SALE_B / 1000) < expected
        )
    finally:
        conn.close()


def test_the_last_sale_line_expects_what_the_score_expects(settings: Settings) -> None:
    """The live tracker receives the same calibrated expected payout as the stored sale."""
    conn = _fortified_base(settings)
    try:
        trials.ensure_derived(conn, settings, RULES)
        law = score.sale_law(conn, RULES, power=POWER)
    finally:
        conn.close()
    ring = {"BodyType": "PlanetaryRing", "Body": "Juniper Reach 1 A Ring", "BodyID": 5}
    station = {"StationName": "Juniper Port", "StationType": "Coriolis", "MarketID": 85_101}
    here = {"StarSystem": "Juniper Reach", "SystemAddress": FORTIFIED_SYSTEM}
    events = [
        {
            "timestamp": _stamp(24, 9),
            "event": "LoadGame",
            "Commander": "Example Pilot",
            "FID": "F_SYNTHETIC_71",
            "Ship": "type7",
        },
        {
            "timestamp": _stamp(24, 9, 1),
            "event": "Location",
            "StarPos": [10.0, 0.0, 0.0],
            "ControllingPower": "Zemina Torval",
            "Powers": ["Zemina Torval"],
            "PowerplayState": "Fortified",
            **here,
        },
        {"timestamp": _stamp(24, 9, 5), "event": "SupercruiseExit", **ring, **here},
        {"timestamp": _stamp(24, 9, 10), "event": "MiningRefined", "Type": "$platinum_name;", **here},
        {"timestamp": _stamp(24, 9, 40), "event": "SupercruiseEntry", **here},
        {"timestamp": _stamp(24, 9, 55), "event": "Docked", **station, **here},
        {
            "timestamp": _stamp(24, 10),
            "event": "MarketSell",
            "MarketID": 85_101,
            "Type": "platinum",
            "Count": 119,
            "SellPrice": PLATINUM,
            "TotalSale": SALE_D,
            "AvgPricePaid": 0,
            **here,
        },
    ]

    def waiting(tracker: LiveTracker) -> tuple[float, str]:
        tracker.feed_events(events)
        docking = tracker.snapshot(datetime(2025, 4, 24, 10, 1, tzinfo=UTC))["docking_sales"]
        state, text = present.docking_sale(docking, FORTIFIED_SYSTEM)
        assert state == present.WAIT
        return docking["sales"][0]["expected_merits"], text

    bare = LiveTracker(settings, RULES)
    alone, _text = waiting(bare)
    assert alone == int(K * 1.5 * 1.15 * SALE_D / 1000) == 25_250
    # Receiving the law later should also update an already displayed sale.
    bare.set_law(law)
    again = bare.snapshot(datetime(2025, 4, 24, 10, 1, tzinfo=UTC))["docking_sales"]
    assert again["sales"][0]["expected_merits"] == 12_344
    live = LiveTracker(settings, RULES)
    live.set_law(law)
    expected, text = waiting(live)
    assert expected == 12_344 and text.endswith("environ 12 344 mérites attendus, pas encore reçus")


def test_the_engine_hands_the_law_of_sales_to_the_live_tracker(settings: Settings) -> None:
    """Starting the engine or changing a penalty refreshes the sale law used by the live tracker."""
    conn = _fortified_base(settings)
    try:
        trials.ensure_derived(conn, settings, RULES)
    finally:
        conn.close()
    engine_app = AppEngine(
        dataclasses.replace(settings, offline_mode=True, jobs_enabled=False), enable_journal=False, enable_eddn=False
    )
    assert engine_app.live._deriver.law is None
    engine_app.start()
    try:
        law = engine_app.live._deriver.law
        assert law is not None and law.fit.state_ratios[(FORTIFIED_SYSTEM, "Fortified")][0] == pytest.approx(
            4 / 9, abs=1e-9
        )
        assert law.terms(FORTIFIED_SYSTEM, "Fortified", "undermining", _stamp(24, 10)).advantage == pytest.approx(0.10)
        engine_app.set_system_penalties(77, "Ailleurs", "high", "high")
        with engine_app._job_lock:
            assert engine_app._ensure_derived(engine_app._connection()) is True
        assert engine_app.live._deriver.law is not law
    finally:
        engine_app.stop()


def test_the_penalty_factor_no_longer_needs_a_retained_price(conn: sqlite3.Connection, settings: Settings) -> None:
    """The plan retains the penalty when a buyer price is unavailable."""
    none = score.Calibration()
    here = trials.TrialSummary()
    deep = score.Context(activity="undermining", bonus=0.15, ssp="very_high", bfp="high", estimated=True, readings=22)
    unpriced = score.score_candidate(None, "laser", here, none, RULES, deep)
    assert unpriced.merits_per_hour is None and unpriced.merits_per_ton.detail == "aucun prix utilisable"
    assert unpriced.penalty.value == pytest.approx(0.62 * 0.65) and unpriced.penalty.source == "règles"
    priced = score.score_candidate(200_000, "laser", here, none, RULES, deep)
    assert priced.penalty == unpriced.penalty
    # Only undermining receives the fallback penalty.
    ours = score.score_candidate(None, "laser", here, none, RULES, score.Context(activity="reinforcement"))
    assert ours.penalty.value == 1.0 and "sans objet ici" in ours.penalty.detail
    blind = score.score_candidate(None, "laser", here, none, RULES, score.Context(activity="undermining"))
    assert blind.penalty.value == 0.5

    # Platinum can be sold here even though it cannot be mined in the only ring.
    _candidate_system(conn, 5500, "Sansprix", "Pranav Antal", "Exploited", 53.0)
    _ring(conn, 5500, "Sansprix", 3, "Sansprix 1", [("Sansprix 1 A Ring", "eRingClass_Icy")])
    _station(conn, 55001, 5500, "Sansprix Port", "L")
    _market(conn, 55001, "platinum", 200_000, 3000, 2)
    repo.set_system_penalties(conn, 5500, "Sansprix", "moderate", "very_high", 2884, _ago(1), None)
    candidate = engine.evaluate_one(conn, 5500, "Sansprix", settings, RULES, now=NOW)
    assert candidate.best_sell_price is None and candidate.merits_per_hour_est is None
    assert candidate.merit_score["penalty"]["value"] == 0.42
    plan = engine.sale_plan(conn, 5500, {"platinum": 100}, settings, RULES, candidate, NOW)
    assert plan is not None and plan["total_merits"] == int(K * 1.15 * 200_000 * 100 / 1000 * 0.42)
    assert plan["total_merits"] < 0.5 * int(K * 1.15 * 200_000 * 100 / 1000)


def _left_state(conn: sqlite3.Connection) -> None:
    """Generate a measured system with sales in the state it is about to leave."""
    _candidate_system(conn, 5400, "Promu", "Pranav Antal", "Exploited", 53.0)
    _ring(conn, 5400, "Promu", 3, "Promu 1", [("Promu 1 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 5400, "Promu", 4, "Promu 1 A Ring", {"platinum": 1}, _ago(3), "eddn")
    _station(conn, 54001, 5400, "Promu Port", "L")
    _market(conn, 54001, "platinum", 200_000, 3000, 2)
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (900, 5400, 'Promu', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)",
        (_ago(30), _ago(28)),
    )
    repo.set_system_penalties(conn, 5400, "Promu", "standard", "very_high", 2884, _ago(0.9))
    for sale_id, total in enumerate((14_860_000, 3_840_000, 9_000_000), start=1):
        _sale(conn, sale_id, 5400, "Pranav Antal", _paid(total, 0.5), total=total, sold_at=_ago(0.8))


def _promote(conn: sqlite3.Connection) -> None:
    obs = PPObservation(
        5400, "Promu", _ago(0.2), None, "eddn", "FSDJump", "Pranav Antal", "Fortified", ["Pranav Antal"], 0.1, 10, 20,
        None, 1,
    )  # fmt: skip
    repo.record_pp_observation(conn, obs, 60)


def test_a_reading_made_in_a_state_the_system_left_is_no_longer_its_label(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """After promotion, preserve the old reading as history and request a current reading."""
    _left_state(conn)
    assert repo.reading_state(conn, 5400, _ago(0.9)) == "Exploited"
    before = engine.evaluate_one(conn, 5400, "Promu", settings, RULES, now=NOW)
    assert (before.ssp, before.bfp) == ("standard", "very_high") and before.stale_penalties is None
    assert before.sales_ratio == pytest.approx(0.5, abs=0.002) and before.sales_samples == 3 and before.sales_stale == 0
    assert before.merit_score["penalty"]["source"] == "toi"

    _promote(conn)
    after = engine.evaluate_one(conn, 5400, "Promu", settings, RULES, now=NOW)
    # The current label is cleared while the original state and reading remain available.
    assert after.powerplay_state == "Fortified" and (after.ssp, after.bfp) == (None, None)
    assert after.stale_penalties == {
        "ssp": "standard",
        "bfp": "very_high",
        "state": "Exploited",
        "observed_at": _ago(0.9),
    }
    assert repo.system_penalties(conn, 5400)["ssp"] == "standard"
    assert after.sales_ratio is None and after.sales_samples == 0 and after.sales_stale == 3
    penalty = after.merit_score["penalty"]
    assert penalty["source"] != "toi" and after.score_confidence in (None, "C")
    assert penalty["detail"].endswith("3 vente(s) faite(s) dans un état quitté, non comptée(s)")
    # Calibration keeps the historical sales in their original state.
    calibration = score.calibrate(conn, RULES, power=POWER)
    assert calibration.penalty_samples == {"standard:very_high": 3} and calibration.stale_samples == {5400: 3}
    # Check the same fact in the readings line, the tooltip and the system sheet.
    row = after.as_row()
    told = (
        f"relevé du 14/09 (SSP {terms.term('penalty_level', 'standard')} / BFP {terms.term('penalty_level', 'very_high')}), quand le système était"
        f" {terms.term('pp_state', 'Exploited')} : à refaire"
    )
    assert present.stale_reading_text(row) == told and engine.stale_penalties_text(row["stale_penalties"]) == told
    assert present.penalties_info_text(row, NOW).startswith(told)
    assert present.penalties_text(row) == "-" and present.penalties_text(before.as_row()) == "S/VH"
    mining = frozenset({"sell_mined_resources"})
    near = present.readings_state(row, in_system=True, activities=mining, now=NOW)
    far = present.readings_state(row, in_system=False, activities=mining, now=NOW)
    assert near["urgent"] and near["penalties_stale"] and not near["penalties_entered"] and told in near["summary"]
    assert far["penalties_stale"] and not far["urgent"]
    assert not present.readings_state(before.as_row(), in_system=True, activities=mining, now=NOW)["penalties_stale"]
    text = sheet.render(sheet.build(conn, after, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    assert f"pénalités de déstabilisation : {told}" in text
    assert "3 vente(s) faite(s) dans un état quitté, non comptée(s) : le système a changé d'état" in text
    repo.set_system_penalties(conn, 5400, "Promu", "moderate", "very_high", 2885, _ago(0.1))
    again = engine.evaluate_one(conn, 5400, "Promu", settings, RULES, now=NOW)
    assert (again.ssp, again.bfp) == ("moderate", "very_high") and again.stale_penalties is None
    assert not present.readings_state(again.as_row(), in_system=True, activities=mining, now=NOW)["urgent"]


def test_a_sale_made_in_the_former_state_is_still_expected_at_its_rate(conn: sqlite3.Connection) -> None:
    """Historical sales use the rate in effect when they were made."""
    _promoted_system(conn)
    law = score.sale_law(conn, RULES, power=POWER)
    exploited = law.terms(VULNERABLE, "Exploited", "undermining", "2025-04-15T16:32:00Z")
    fortified = law.terms(VULNERABLE, "Fortified", "undermining", "2025-04-21T12:00:00Z")
    assert exploited.coefficient == fortified.coefficient == K and exploited.advantage == 0.0
    assert exploited.penalty.value == pytest.approx(0.5, abs=0.001) and exploited.penalty.source == "toi"
    assert fortified.penalty.value == pytest.approx(4 / 9, abs=0.001)
    # For a state without sales, use its reading or the configured fallback.
    unknown = law.terms(VULNERABLE, "Stronghold", "undermining", "2025-04-28T12:00:00Z")
    assert unknown.penalty.value == 0.5 and unknown.penalty.detail.startswith("pénalités non relevées")
    repo.set_squadron_state(conn, SQUADRON)
    joined = score.sale_law(conn, RULES, power=POWER)
    assert joined.terms(VULNERABLE, "Fortified", "reinforcement", "2025-04-27T12:00:00Z").penalty.value == 1.0
    assert joined.terms(VULNERABLE, "Fortified", "undermining", "2025-04-21T14:30:00Z").advantage == pytest.approx(0.10)
    assert joined.terms(VULNERABLE, "Fortified", "undermining", "2025-04-21T11:10:00Z").advantage == 0.0
