# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Derive rank-dependent awards, ordinary crime and unlogged kills from a fictional patrol."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from emerit import candidates as engine
from emerit import terms, trials
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.rules import load_rules
from emerit.score import calibrate
from emerit.sheet import plain
from emerit.storage import db
from tests.conftest import write_journal
from tests.test_trials import _ev

RULES = load_rules()


def _scan(stamp: str, pilot: str, power: str, rank: str, status: str) -> dict[str, Any]:
    return _ev(
        stamp,
        "ShipTargeted",
        TargetLocked=True,
        Ship="eagle",
        ScanStage=3,
        PilotName=f"$npc_name_decorate:#name={pilot};",
        PilotName_Localised=pilot,
        PilotRank=rank,
        Power=power,
        LegalStatus=status,
    )


def _merits(stamp: str, gained: int, total: int) -> dict[str, Any]:
    return _ev(stamp, "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=gained, TotalMerits=total)


def _murder(stamp: str, victim: str) -> dict[str, Any]:
    return _ev(stamp, "CommitCrime", CrimeType="murder", Faction="Example Patrol Union", Victim=victim, Bounty=5000)


def _hunt() -> list[dict[str, Any]]:
    """Une chasse chez toi (un agent de Torval), puis une soirée de déstabilisation dans un système de Li Yong-Rui."""
    return [
        _ev("20:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev("20:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev("20:00:06", "Powerplay", Power="A. Lavigny-Duval", Rank=24, Merits=1000, TimePledged=1),
        _ev(
            "20:00:10",
            "Location",
            StarSystem="Chez Nous",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="A. Lavigny-Duval",
            Powers=["A. Lavigny-Duval", "Zemina Torval"],
            PowerplayState="Exploited",
            Population=1_000_000,
        ),
        _scan("20:05:00", "Survey One", "Zemina Torval", "Master", "Wanted"),
        _ev(
            "20:05:30",
            "Bounty",
            Rewards=[{"Faction": "Chez Nous Corp", "Reward": 600}],
            PilotName="$npc_name_decorate:#name=Survey One;",
            PilotName_Localised="Survey One",
            Target="eagle",
            TotalReward=600,
            VictimFaction="Zemina Torval",
        ),
        _scan("20:05:30", "Survey Two", "Zemina Torval", "Expert", "Wanted"),
        _merits("20:05:31", 16, 1016),
        _merits("20:05:31", 288, 1304),
        _scan("20:08:00", "Survey Three", "Denton Patreus", "Dangerous", "Lawless"),
        _merits("20:08:40", 336, 1640),
        _scan("20:08:41", "Survey Four", "Denton Patreus", "Expert", "Lawless"),
        _merits("20:08:42", 16, 1656),
        _ev(
            "21:00:00",
            "FSDJump",
            StarSystem="Ennemi",
            SystemAddress=902,
            StarPos=[9.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["A. Lavigny-Duval", "Denton Patreus", "Li Yong-Rui"],
            PowerplayState="Exploited",
            Population=2_000_000,
        ),
        _ev("21:02:00", "SupercruiseDestinationDrop", Type="$USS_Type_PowerWeaponsFire;", Threat=5),
        _scan("21:06:00", "Scout One", "Li Yong-Rui", "Master", "Enemy"),
        _ev(
            "21:06:30",
            "CommitCrime",
            CrimeType="assault",
            Faction="Example Patrol Union",
            Victim="Scout One",
            Bounty=400,
        ),
        _murder("21:07:00", "Scout One"),
        _scan("21:07:00", "Scout Two", "Li Yong-Rui", "Expert", "Enemy"),
        _merits("21:07:01", 33, 1689),
        _merits("21:07:03", 384, 2073),
        _scan("21:08:30", "Scout Three", "Li Yong-Rui", "Deadly", "Enemy"),
        _murder("21:09:00", "Scout Three"),
        _merits("21:09:00", 512, 2585),
        _merits("21:09:00", 33, 2618),
        _scan("21:10:30", "Scout Four", "Li Yong-Rui", "Dangerous", "Enemy"),
        _murder("21:11:00", "Scout Four"),
        _merits("21:11:02", 33, 2651),
        _merits("21:11:02", 448, 3099),
        _scan("21:12:30", "Scout Five", "Denton Patreus", "Deadly", "Clean"),
        _murder("21:13:00", "Scout Five"),
        _merits("21:13:01", 33, 3132),
        _murder("21:15:00", "Un inconnu"),
        _merits("21:15:04", 33, 3165),
        _scan("21:15:10", "Observer Six", "", "Harmless", "Clean"),
        _ev("21:20:00", "Shutdown"),
    ]


def _prepare(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2026-09-14T200000.01.log", _hunt())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    trials.rebuild(conn, settings, RULES)
    return conn


def test_the_rank_of_the_victim_is_a_rule_of_the_game_file() -> None:
    law = RULES.power_kills
    assert [law.weight(rank) for rank in ("Competent", "Expert", "Master", "Dangerous", "Deadly")] == [4, 5, 6, 7, 8]
    assert law.weight(None) is None and law.weight("Inconnu") is None
    assert law.measured_ranks == ("Competent", "Expert", "Master", "Dangerous", "Deadly")
    assert 0.5 < law.crime_share < 0.53
    assert RULES.verification.power_kill_unit_min < 33 and RULES.verification.power_kill_unit_max > 74


def test_a_murdered_agent_of_the_ruling_power_is_a_power_kill(settings: Settings) -> None:
    """Le meurtre d'un agent de Li Yong-Rui chez Li Yong-Rui paie son rang et le crime : c'est un kill de puissance.
    Ses mérites lui reviennent même quand le scan de la cible suivante s'écrit avant eux."""
    conn = _prepare(settings)
    kills = conn.execute(
        "SELECT kind, detail, merits FROM handins WHERE kind IN ('power_kill', 'crime_kill') ORDER BY handed_at"
    ).fetchall()
    assert [(k["kind"], k["detail"], k["merits"]) for k in kills] == [
        ("power_kill", "Master", 417),
        ("power_kill", "Deadly", 545),
        ("power_kill", "Dangerous", 481),
        ("crime_kill", "Example Patrol Union", 33),  # un agent de Patreus : le crime seul
        ("crime_kill", "Example Patrol Union", 33),  # jamais scanné : rien ne dit pour qui il volait
    ]
    scans = conn.execute("SELECT detail, merits FROM handins WHERE kind = 'ship_scan' AND handed_at > '2026-09-14T21'")
    assert all(row["merits"] is None for row in scans)  # en sape, le scan ne paie rien et ne vole rien
    conn.close()


def test_current_crime_reward_and_another_pilots_scan_agree_in_both_readers(settings: Settings) -> None:
    from datetime import UTC, datetime

    from emerit import combat

    events = [
        _ev("18:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.5.0.0", build="r1"),
        _ev("18:00:01", "LoadGame", Commander="Synthetic", FID="F1", Ship="Test"),
        _ev("18:00:02", "Powerplay", Power="A. Lavigny-Duval", Merits=100),
        _ev(
            "18:00:03",
            "Location",
            StarSystem="Example",
            SystemAddress=900,
            StarPos=[0.0, 0.0, 0.0],
            ControllingPower="Li Yong-Rui",
            Powers=["Li Yong-Rui"],
            PowerplayState="Exploited",
        ),
        _ev("18:00:10", "SupercruiseDestinationDrop", Type="$MULTIPLAYER_SCENARIO80_TITLE;"),
        _scan("18:01:00", "First", "", "Dangerous", "Wanted"),
        _scan("18:01:40", "Other", "", "Expert", "Hunter"),
        _murder("18:01:42", "First"),
        _merits("18:01:43", 27, 127),
        _ev("18:02:00", "SupercruiseEntry"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-14T180000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.rebuild(conn, settings, RULES)
        (credited,) = conn.execute("SELECT kind, merits FROM handins WHERE merits > 0")
        observed = combat.load(conn, RULES, now=datetime(2026, 9, 14, 19, tzinfo=UTC), power="Arissa Lavigny-Duval")
        assert credited["kind"] == "crime_kill"
        assert observed["passages"][0]["merits"]["crime_candidate"] == credited["merits"] == 27
        assert conn.execute("SELECT COUNT(*) FROM bounties").fetchone()[0] == 0
    finally:
        conn.close()


def test_a_power_agent_bounty_takes_the_line_its_rank_explains(settings: Settings) -> None:
    """En renforcement, le scan payé dans la même seconde passait devant la prime et la lui volait."""
    conn = _prepare(settings)
    bounty = conn.execute("SELECT victim_faction, victim_rank, merits FROM bounties ORDER BY killed_at").fetchone()
    assert (bounty["victim_faction"], bounty["victim_rank"], bounty["merits"]) == ("Zemina Torval", "Master", 288)
    scan = conn.execute(
        "SELECT merits FROM handins WHERE kind = 'ship_scan' AND handed_at = '2026-09-14T20:05:30Z'"
    ).fetchone()
    assert scan["merits"] == 16
    conn.close()


def test_an_agent_killed_without_a_journal_event_is_recognised_by_its_merits(settings: Settings) -> None:
    """Chez toi, un agent « Lawless » abattu n'écrit ni prime ni crime : ses 336 mérites allaient au dernier scan.
    Ils tombent sur l'unité déjà vue ici × le poids d'un rang scanné pendant la visite : c'est un kill."""
    conn = _prepare(settings)
    silent = conn.execute(
        "SELECT victim_faction, victim_rank, amount, merits FROM bounties WHERE amount = 0"
    ).fetchall()
    assert [tuple(row) for row in silent] == [("Denton Patreus", "Dangerous", 0, 336)]
    scans = conn.execute(
        "SELECT handed_at, merits FROM handins WHERE kind = 'ship_scan' AND handed_at LIKE '2026-09-14T20:08%'"
    ).fetchall()
    assert [(row["handed_at"][11:19], row["merits"]) for row in scans] == [("20:08:00", None), ("20:08:41", 16)]
    conn.close()


def test_a_line_that_starts_from_an_earlier_total_denies_what_came_between() -> None:
    """A later running total supersedes intermediate duplicate award rows."""

    def row(event_id: int, gained: int, total: int) -> dict[str, Any]:
        payload = json.dumps({"MeritsGained": gained, "TotalMerits": total})
        return {"event_id": event_id, "event": "PowerplayMerits", "payload": payload}

    rows = [
        {"event_id": 1, "event": "Powerplay", "payload": json.dumps({"Merits": 2000})},
        row(2, 22, 2022),
        row(3, 266, 2288),
        row(4, 244, 2532),
        row(5, 22, 2554),
        row(6, 187, 2475),  # repart de 72 266 : les lignes 4 et 5 n'ont jamais compté
        row(7, 22, 2497),
    ]
    assert trials.lost_races(rows) == frozenset({4, 5})


def test_the_unit_is_read_on_every_kill_whatever_the_rank(settings: Settings) -> None:
    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    assert cal.power_kill_units == {"reinforcement": (48.0, 2), "undermining": (64.0, 3)}
    # par système ET par effet (D195) : l'unité de la sape d'un système ne dit rien de son acquisition
    assert cal.power_kill_units_by_system == {(900, "reinforcement"): (48.0, 2), (902, "undermining"): (64.0, 3)}
    assert cal.power_kill_weight == (6.8, 5)
    assert cal.power_kill_merits == {"reinforcement": (312.0, 2)}
    # et le crime seul se mesure à part : 33 par meurtre, le rang des agents n'y entre plus
    assert cal.action_yield_by_system[("crime_kill", 902, "undermining")] == (33.0, 2, 2)
    conn.close()


def test_the_estimate_uses_the_unit_measured_here(settings: Settings) -> None:
    conn = _prepare(settings)
    candidate = engine.evaluate_one(
        conn, 902, "Ennemi", settings, RULES, activities=frozenset(engine.SCOREABLE_ACTIVITIES)
    )
    scores = {s["key"]: s for s in candidate.activity_scores or []}
    kills = scores["power_kills"]
    assert "par kill ici" in kills["detail"] and "Mortel 512" in kills["detail"]
    assert kills["confidence"] == "C"  # pre-4.5 measurements, even at this location
    speed = calibrate(conn, RULES, power="Arissa Lavigny-Duval").action_speed["power_kill"][0]
    assert kills["merits_per_hour"] == round(64.0 * 6.8 * speed, 1)
    conn.close()


def test_the_rules_page_states_the_law_of_the_rank(settings: Settings) -> None:
    from emerit import activities as activities_doc

    conn = _prepare(settings)
    cal = calibrate(conn, RULES, power="Arissa Lavigny-Duval")
    doc = activities_doc.rules_document(RULES, settings, cal, {900: "Chez Nous", 902: "Ennemi"})
    section = next(s for s in doc.sections if s.title == terms.term("activity", "power_kills"))
    flat = plain(" ".join(" ".join(r) for r in next(p for k, p in section.blocks if k == "table").rows))
    assert "le rang de combat de la victime" in flat and f"{terms.term('combat_rank', 'Master')} 6" in flat
    assert "Unité à Ennemi" in flat and "64 mérites par poids de rang" in flat
    crimes = next(s for s in doc.sections if s.title == terms.term("activity", "commit_crimes"))
    flat = " ".join(" ".join(r) for r in next(p for k, p in crimes.blocks if k == "table").rows)
    assert "La victime ne compte pas" in flat
    conn.close()


def test_a_snapshot_denies_the_last_line_it_never_reached() -> None:
    """A later snapshot identifies a repeated merit event that did not count."""

    def row(event_id: int, event: str, **payload: Any) -> dict[str, Any]:
        return {"event_id": event_id, "event": event, "payload": json.dumps(payload)}

    rows = [
        row(1, "PowerplayMerits", MeritsGained=23, TotalMerits=2023),
        row(2, "PowerplayMerits", MeritsGained=280, TotalMerits=2303),
        row(3, "PowerplayMerits", MeritsGained=280, TotalMerits=2583),
        row(4, "Powerplay", Merits=2303),
        # un relevé qui ne tombe pas juste ne dément rien : on ne devine pas quelle ligne manque
        row(5, "PowerplayMerits", MeritsGained=50, TotalMerits=2353),
        row(6, "PowerplayMerits", MeritsGained=40, TotalMerits=2393),
        row(7, "Powerplay", Merits=2360),
    ]
    assert trials.lost_races(rows) == frozenset({3})
