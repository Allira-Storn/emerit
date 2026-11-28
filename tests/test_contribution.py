# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Ton bilan pour l'escadron (décision D159) : mérites rangés par système et par sorte, actions pour la faction
suivie, cibles d'escadron, périodes ; puis le rapport personnel du webhook Bilan, complet ou des seules cibles.

Journaux synthétiques et dossiers temporaires : jamais les journaux réels ni le `.env`."""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from emerit import alerts, contribution, net, score, share, trials, vault
from emerit.cli import cmd_share
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.journal import identity
from emerit.rules import load_rules
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.test_share import HOOK, TOKEN, Capture

RULES = load_rules()
ALD = "A. Lavigny-Duval"
VALE = "M.A. Faction Corp."
OTHER = "Autre Faction"
NOW = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)  # un vendredi : le cycle a commencé jeudi 24 à 07:00 UTC
MAISON, CIBLE, VIDE, OUBLIEE, AILLEURS = 100, 200, 300, 400, 500
SQUAD = (CIBLE, OUBLIEE)


def _ev(day: int, stamp: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": f"2026-09-{day}T{stamp}Z", "event": event, **fields}


def _jump(day: int, stamp: str, name: str, address: int, power: str | None, state: str, event: str = "FSDJump"):
    fields: dict[str, Any] = {"StarSystem": name, "SystemAddress": address, "StarPos": [float(address), 0.0, 0.0]}
    if power:
        fields["ControllingPower"] = power
    fields["PowerplayState"] = state
    return _ev(day, stamp, event, **fields)


def _merits(day: int, stamp: str, gained: int, total: int) -> dict[str, Any]:
    return _ev(day, stamp, "PowerplayMerits", Power=ALD, MeritsGained=gained, TotalMerits=total)


def _dock(stamp: str, station: str, owner: str, market: int) -> dict[str, Any]:
    return _ev(
        24,
        stamp,
        "Docked",
        StationName=station,
        StationType="Coriolis",
        StarSystem="Maison",
        SystemAddress=MAISON,
        MarketID=market,
        StationFaction={"Name": owner, "FactionState": "Boom"},
    )


def _scan(stamp: str, pilot: str, *, power: str | None, faction: str, day: int = 24) -> dict[str, Any]:
    """Le scan complet d'un pilote (`ShipTargeted`, étape 3) : pour qui il vole, et sa faction."""
    fields: dict[str, Any] = {
        "TargetLocked": True,
        "Ship": "viper",
        "ScanStage": 3,
        "PilotName": f"$npc_name_decorate:#name={pilot};",
        "PilotName_Localised": pilot,
        "PilotRank": "Expert",
        "Faction": faction,
        "LegalStatus": "Clean",
    }
    if power:
        fields["Power"] = power
    return _ev(day, stamp, "ShipTargeted", **fields)


def _effects(*entries: tuple[str, int, str, str]) -> list[dict[str, Any]]:
    """(faction, système, tendance, crans) -> les `FactionEffects` d'une mission."""
    out: dict[str, list[dict[str, Any]]] = {}
    for faction, address, trend, marks in entries:
        out.setdefault(faction, []).append({"SystemAddress": address, "Trend": trend, "Influence": marks})
    return [{"Faction": faction, "Effects": [], "Influence": influence} for faction, influence in out.items()]


def _thursday() -> list[dict[str, Any]]:
    """Le jour du tick : un peu avant lui, puis renforcement chez toi, travail pour la faction, déstabilisation dans une cible
    d'escadron, acquisition, et une opération qui ne vient d'aucun système."""
    return [
        _ev(24, "06:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(24, "06:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _jump(24, "06:00:10", "Oubliée", OUBLIEE, ALD, "Exploited", event="Location"),
        _jump(24, "06:10:00", "Lyre Ailleurs", AILLEURS, "Zemina Torval", "Exploited"),
        _ev(24, "06:15:00", "MissionAccepted", Faction=VALE, Name="Mission_Courier", MissionID=11),
        _jump(24, "06:20:00", "Maison", MAISON, ALD, "Fortified"),
        _merits(24, "06:30:00", 100, 1100),  # cycle précédent
        _merits(24, "08:00:00", 230, 1330),  # le saut d'avant le tick dit encore où tu es
        _dock("08:10:00", "Vale Port", VALE, 7001),
        _ev(24, "08:11:00", "MissionAccepted", Faction=VALE, Name="Mission_Delivery", MissionID=12),
        _ev(24, "08:12:00", "MissionAccepted", Faction=OTHER, Name="Mission_Delivery", MissionID=13),
        _ev(
            24,
            "08:20:00",
            "MissionCompleted",
            Faction=VALE,
            Name="Mission_Delivery_name",
            MissionID=12,
            Reward=100000,
            FactionEffects=_effects(
                (VALE, MAISON, "UpGood", "+++"), (VALE, AILLEURS, "UpGood", "++"), (OTHER, MAISON, "DownBad", "+")
            ),
        ),
        _ev(24, "08:21:00", "MissionFailed", Name="Mission_Courier", MissionID=11),  # acceptée avant la période
        _ev(24, "08:22:00", "MissionAbandoned", Name="Mission_Delivery", MissionID=13),  # une autre faction
        _ev(
            24,
            "08:25:00",
            "RedeemVoucher",
            Type="bounty",
            Amount=1_500_000,
            Factions=[{"Faction": VALE, "Amount": 1_000_000}, {"Faction": OTHER, "Amount": 500_000}],
        ),
        _ev(24, "08:26:00", "RedeemVoucher", Type="CombatBond", Amount=200_000, Faction=VALE),
        _ev(24, "08:27:00", "RedeemVoucher", Type="trade", Amount=5_000, Faction=VALE),
        _ev(
            24,
            "08:30:00",
            "MarketSell",
            MarketID=7001,
            Type="gold",
            Count=10,
            SellPrice=10_000,
            TotalSale=100_000,
            AvgPricePaid=8_000,
        ),  # fmt: skip
        _ev(24, "08:31:00", "SellExplorationData", Systems=["X"], BaseValue=5_000, Bonus=1_000, TotalEarnings=6_000),
        _ev(
            24,
            "08:32:00",
            "SellOrganicData",
            MarketID=7001,
            BioData=[
                {"Genus": "g", "Species": "s", "Value": 1_000_000, "Bonus": 0},
                {"Genus": "g", "Species": "t", "Value": 500_000, "Bonus": 500_000},
            ],
        ),  # fmt: skip
        _ev(24, "08:40:00", "Undocked", StationName="Vale Port", MarketID=7001),
        _dock("08:41:00", "Autre Port", OTHER, 7002),
        _ev(
            24,
            "08:42:00",
            "MarketSell",
            MarketID=7002,
            Type="gold",
            Count=10,
            SellPrice=5_000,
            TotalSale=50_000,
            AvgPricePaid=1_000,
        ),  # fmt: skip  (une station d'une autre faction : rien pour la tienne)
        _ev(24, "08:43:00", "Undocked", StationName="Autre Port", MarketID=7002),
        # dans sa juridiction, la victime se lit à son dernier scan complet (décision 6) : un agent de puissance, un
        # policier de la faction ; « Quelqu'un », jamais scanné, compte avec ce qui lui nuit
        _scan("08:44:00", "Agent Lyr", power="Li Yong-Rui", faction="Li Yong-Rui"),
        _scan("08:44:30", "Agent Pat", power=None, faction=VALE),  # scanné sans puissance, puis rescanné agent
        _scan("08:44:40", "Agent Pat", power="Denton Patreus", faction="Denton Patreus"),
        _scan("08:45:00", "Officier", power=None, faction=VALE),
        _ev(24, "08:46:00", "CommitCrime", CrimeType="murder", Faction=VALE, Victim="Agent Lyr", Bounty=5000),
        _ev(24, "08:47:00", "CommitCrime", CrimeType="murder", Faction=VALE, Victim="Agent Pat", Bounty=5000),
        _ev(24, "08:48:00", "CommitCrime", CrimeType="murder", Faction=VALE, Victim="Officier", Bounty=5000),
        _ev(24, "08:50:00", "CommitCrime", CrimeType="murder", Faction=VALE, Victim="Quelqu'un", Bounty=5000),
        _ev(24, "08:51:00", "CommitCrime", CrimeType="murder", Faction=OTHER, Victim="Autre", Bounty=5000),
        _ev(24, "08:52:00", "CommitCrime", CrimeType="assault", Faction=VALE, Victim="Encore", Bounty=400),
        _jump(24, "09:00:00", "Cible LYR", CIBLE, "Li Yong-Rui", "Exploited"),
        _merits(24, "09:05:00", 460, 1790),
        _ev(
            24,
            "09:06:00",
            "MissionCompleted",
            Faction=OTHER,
            Name="Mission_Massacre",
            MissionID=14,
            FactionEffects=_effects((VALE, CIBLE, "UpGood", "+")),
        ),  # fmt: skip
        _ev(
            24,
            "10:00:00",
            "FSDJump",
            StarSystem="Vide",
            SystemAddress=VIDE,
            StarPos=[300.0, 0.0, 0.0],
            Powers=[ALD],
            PowerplayState="Unoccupied",
        ),  # fmt: skip
        _merits(24, "10:05:00", 40, 1830),
        _ev(24, "11:00:00", "GameModeChange", GameMode="Operation"),
        _merits(24, "11:05:00", 1500, 3330),
        _ev(24, "11:10:00", "GameModeChange", GameMode="MainGame"),
        _ev(24, "11:20:00", "Shutdown"),
    ]


def _friday() -> list[dict[str, Any]]:
    return [
        _ev(25, "09:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(25, "09:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _jump(25, "09:00:10", "Cible LYR", CIBLE, "Li Yong-Rui", "Exploited", event="Location"),
        _merits(25, "09:05:00", 92, 3422),
        _ev(25, "09:10:00", "Shutdown"),
    ]


def _prepare(settings: Settings) -> sqlite3.Connection:
    """Relit les deux journaux, puis pose la faction dans ses systèmes : présente chez toi (45 %, 40 % la veille du
    tick) et dans un système de Torval (20 %)."""
    write_journal(settings.journal_dir, "Journal.2026-09-24T060000.01.log", _thursday())
    write_journal(settings.journal_dir, "Journal.2026-09-25T090000.01.log", _friday())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    vale = {"name": VALE, "state": "Boom"}
    repo.set_system_factions(conn, MAISON, [{**vale, "influence": 0.45}], "2026-09-25T08:00:00Z", "eddn")
    repo.set_system_factions(conn, AILLEURS, [{**vale, "influence": 0.2}], "2026-09-25T08:00:00Z", "eddn")
    for moment, value in (("2026-09-23T20:00:00Z", 0.40), ("2026-09-24T20:00:00Z", 0.45)):
        repo.record_faction_history(
            conn, MAISON, [{**vale, "influence": value}], VALE, [], moment, "eddn", zone_checked=True
        )
    conn.execute("COMMIT")
    return conn


def _summary(conn: sqlite3.Connection, period: str = "tick", faction: str | None = VALE) -> dict[str, Any]:
    return contribution.load(conn, RULES, power=ALD, faction=faction, squad=SQUAD, period=period, now=NOW, local=UTC)


def _group(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return next(group["systems"] for group in data["groups"] if group["key"] == key)


def test_an_unlocated_gain_has_its_own_label_in_the_recap_and_report(settings: Settings) -> None:
    from contextlib import closing

    from emerit import i18n
    from emerit.app import present

    events = [
        _merits(24, "12:00:00", 21, 21),
        _jump(24, "12:01:00", "système inconnu", MAISON, ALD, "Fortified", "Location"),
        _merits(24, "12:02:00", 13, 34),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-24T120000.01.log", events)
    assert run_backfill(settings) == 0
    with closing(db.connect(settings.db_path)) as conn:
        summary = _summary(conn)
    previous = i18n.current()
    try:
        for code, label in (("fr", "Système inconnu"), ("en", "Unknown system")):
            i18n.install(code)
            rows = {r["address"]: r["cells"][0][0] for r in present.activity_rows(summary)}
            assert rows[None] == label and rows[MAISON] == "système inconnu"
            assert summary["totals"]["total_merits"] == 34
            report = share.personal_report(summary, part="powerplay", lang=i18n.lang(code), signature="Test", now=NOW)
            preview = json.dumps(report, ensure_ascii=False)
            assert label in preview and "système inconnu" in preview
    finally:
        i18n.install(previous)


def test_a_period_after_leaving_a_power_keeps_earned_effects_and_unknown_gains(settings: Settings) -> None:
    events = [
        _jump(24, "12:00:00", "Maison", MAISON, ALD, "Fortified", "Location"),
        _merits(24, "12:01:00", 300, 300),
        _ev(24, "12:02:00", "PowerplayDefect", FromPower=ALD, ToPower="Jerome Archer"),
        _ev(24, "12:02:00", "Powerplay", Power="Jerome Archer", Merits=0),
        _merits(24, "12:02:00", 300, 300),
        _ev(24, "12:03:00", "PowerplayMerits", MeritsGained=92, TotalMerits=392),
        _ev(24, "12:04:00", "PowerplayLeave", Power="Jerome Archer"),
        _jump(24, "12:05:00", "Vide", VIDE, None, "Unoccupied"),
        _ev(24, "12:06:00", "PowerplayMerits", MeritsGained=37, TotalMerits=429),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-24T120000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        data = contribution.load_recap(conn, RULES, power="", faction=None, squad=(), period="tick", now=NOW, local=UTC)
        totals = data["activity"]["totals"]
        assert totals["total_merits"] == 429
        assert totals["merits"] == {"reinforcement": 300, "undermining": 92, "other": 37}
        assert "acquisition" not in totals["cp"]
        start = datetime(2026, 9, 24, 12, 2, 30, tzinfo=UTC)
        assert contribution.undermining_gains(conn, RULES, power="", start=start, end=NOW) == [(92, 0.0, 0.0)]
    finally:
        conn.close()


def test_later_pledge_and_current_profile_do_not_assign_earlier_merits(settings: Settings) -> None:
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-24T120000.01.log",
        [
            _jump(24, "12:00:00", "Maison", MAISON, ALD, "Fortified", "Location"),
            _ev(24, "12:01:00", "PowerplayMerits", MeritsGained=92, TotalMerits=92),
            _ev(25, "08:00:00", "PowerplayJoin", Power="Jerome Archer"),
        ],
    )
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        for profile in ("", ALD, "Jerome Archer"):
            data = contribution.load(
                conn, RULES, power=profile, faction=None, squad=(), period="yesterday", now=NOW, local=UTC
            )
            assert data["totals"]["merits"] == {"other": 92}
            assert not data["totals"]["cp"]
    finally:
        conn.close()


def test_focus_note_before_first_pledge_does_not_reward_either_later_power(settings: Settings) -> None:
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-24T070000.01.log",
        [
            _ev(24, "07:00:00", "PowerplayJoin", Power=ALD),
            _ev(24, "08:00:00", "PowerplayDefect", FromPower=ALD, ToPower="Jerome Archer"),
        ],
    )
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        repo.set_system_focus(conn, CIBLE, "Cible", "2026-09-24", True, "2026-09-24T06:00:00Z")
        assert repo.system_focus_days(conn, CIBLE)["2026-09-24"]["focused"]
        for power in (ALD, "Jerome Archer"):
            assert repo.all_system_focus(conn, power=power) == {}
    finally:
        conn.close()


def test_a_paid_donation_keeps_the_beneficiary_and_bonus_after_defection(settings: Settings) -> None:
    other = "Jerome Archer"
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-24T070000.01.log",
        [
            _ev(24, "07:00:00", "Powerplay", Power=ALD, Merits=0),
            _jump(24, "07:01:00", "Cible", CIBLE, other, "Fortified", "Location"),
            _ev(
                24,
                "07:30:00",
                "MissionAccepted",
                Faction=VALE,
                Name="Mission_AltruismCredits",
                MissionID=1,
                Donation="1000000",
            ),
            _ev(
                24,
                "07:31:00",
                "MissionCompleted",
                Faction=VALE,
                Name="Mission_AltruismCredits_name",
                MissionID=1,
                Donated=1_000_000,
            ),
            _merits(24, "07:31:01", 140, 140),
            _ev(24, "08:00:00", "PowerplayDefect", FromPower=ALD, ToPower=other),
        ],
    )
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        repo.set_system_focus(conn, CIBLE, "Cible", "2026-09-24", True, "2026-09-24T07:20:00Z", power=ALD)
        trials.ensure_derived(conn, settings, RULES)
        for profile in (ALD, other, ""):
            rate = score.donation_rates(conn, RULES, profile)[CIBLE]
            assert rate["donations"] == 1 and rate["rate"] == pytest.approx(100.357)
    finally:
        conn.close()


def test_a_new_powers_zero_counter_preserves_last_cycles_donation(settings: Settings) -> None:
    other = "Jerome Archer"
    events = []
    for day, owner in ((17, ALD), (24, other)):
        if day == 24:
            events.append(_ev(day, "07:00:00", "PowerplayDefect", FromPower=ALD, ToPower=other))
        events.append(_ev(day, "07:00:01", "Powerplay", Power=owner, Merits=0))
        if day == 24:
            events.append(_merits(day, "07:00:02", 140, 140))
        events.extend(
            [
                _jump(day, "07:01:00", "Cible", CIBLE, ALD, "Fortified", "Location"),
                _ev(
                    day,
                    "07:02:00",
                    "MissionAccepted",
                    Faction=VALE,
                    Name="Mission_AltruismCredits",
                    MissionID=day,
                    Donation="1000000",
                ),
                _ev(
                    day,
                    "07:03:00",
                    "MissionCompleted",
                    Faction=VALE,
                    Name="Mission_AltruismCredits_name",
                    MissionID=day,
                    Donated=1_000_000,
                ),
                _ev(
                    day,
                    "07:03:01",
                    "PowerplayMerits",
                    MeritsGained=140,
                    TotalMerits=140,
                    **({"Power": owner} if day == 17 else {}),
                ),
            ]
        )
    write_journal(settings.journal_dir, "Journal.2026-09-17T070000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        trials.ensure_derived(conn, settings, RULES)
        assert [row["merits"] for row in repo.paid_donations(conn, None)] == [140, 140]
        data = contribution.load(conn, RULES, power=other, faction=None, squad=(), period="30d", now=NOW, local=UTC)
        assert data["totals"]["merits"] == {"reinforcement": 140, "undermining": 140}
        for period, kind in (("previous", "reinforcement"), ("tick", "undermining")):
            cycle = contribution.load(conn, RULES, power="", faction=None, squad=(), period=period, now=NOW, local=UTC)
            assert cycle["totals"]["merits"] == {kind: 140}
    finally:
        conn.close()


@pytest.mark.parametrize("explicit", [True, False])
def test_focus_note_before_defection_applies_to_its_owner_only(settings: Settings, explicit: bool) -> None:
    other = "Jerome Archer"
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-24T070000.01.log",
        [
            _jump(24, "07:00:00", "Cible", CIBLE, "Zemina Torval", "Fortified", "Location"),
            _merits(24, "07:01:00", 28_000, 28_000),
            _ev(24, "08:00:00", "PowerplayDefect", FromPower=ALD, ToPower=other),
            _ev(24, "09:00:00", "PowerplayMerits", Power=other, MeritsGained=28_000, TotalMerits=56_000),
        ],
    )
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        repo.set_system_focus(
            conn, CIBLE, "Cible", "2026-09-24", True, "2026-09-24T07:30:00Z", power=ALD if explicit else None
        )
        start = datetime(2026, 9, 24, 7, tzinfo=UTC)
        assert contribution.undermining_gains(conn, RULES, power=other, start=start, end=NOW) == [
            (28_000, 0.0, RULES.focus_bonus(ALD, True)),
            (28_000, 0.0, 0.0),
        ]
        data = _summary(conn)
        assert data["totals"]["cp"]["undermining"] == 11_086
        assert repo.all_system_focus(conn, power=ALD) == {(CIBLE, "2026-09-24"): True}
        assert repo.all_system_focus(conn, power=other) == {}
    finally:
        conn.close()


@pytest.mark.parametrize("latest", [(0.4, 0.6), (0.6, 0.4)])
def test_recap_influence_waits_for_an_agreed_latest_value(conn, latest):
    def record(hour, value):
        moment = f"2026-09-25T{hour:02d}:00:00Z"
        repo.record_faction_history(conn, MAISON, [{"name": VALE, "influence": value}], VALE, [], moment, "eddn", True)

    record(8, 0.3)
    for value in latest:
        record(10, value)
    start = NOW.replace(hour=8)
    assert contribution._influence_delta(conn, MAISON, VALE, start) is None
    record(11, 0.5)
    assert contribution._influence_delta(conn, MAISON, VALE, start) == pytest.approx(0.2)
    assert contribution._influence_delta(conn, MAISON, VALE, start.replace(hour=10)) is None


def test_periods_start_at_midnight_the_tick_or_a_rolling_window() -> None:
    tick = datetime(2026, 9, 24, 7, tzinfo=UTC)
    assert contribution.period_bounds("tick", NOW) == (tick, NOW)
    assert contribution.period_bounds("previous", NOW) == (tick - timedelta(days=7), tick)
    assert contribution.period_bounds("7d", NOW) == (NOW - timedelta(days=7), NOW)
    assert contribution.period_bounds("30d", NOW) == (NOW - timedelta(days=30), NOW)
    paris = timezone(timedelta(hours=2))
    assert contribution.period_bounds("today", NOW, paris) == (datetime(2026, 9, 24, 22, tzinfo=UTC), NOW)
    # passé minuit, « aujourd'hui » repart de zéro : la veille de minuit à minuit, et les dernières 24 heures
    midnight = datetime(2026, 9, 24, 22, tzinfo=UTC)
    assert contribution.period_bounds("yesterday", NOW, paris) == (midnight - timedelta(days=1), midnight)
    assert contribution.period_bounds("24h", NOW) == (NOW - timedelta(hours=24), NOW)
    with pytest.raises(ValueError):
        contribution.period_bounds("hier", NOW)
    assert contribution.parse_period("hier") == "tick" and contribution.parse_period("30d") == "30d"


def test_merits_follow_the_system_you_earned_them_in(settings: Settings) -> None:
    """Renforcement chez ta puissance, déstabilisation chez une autre, acquisition dans un système inoccupé, opérations hors de la
    carte ; le saut d'avant le tick dit encore où tu étais, et les mérites d'avant la période n'y sont pas."""
    conn = _prepare(settings)
    data = _summary(conn)
    totals = data["totals"]
    assert totals["merits"] == {"reinforcement": 230, "undermining": 552, "acquisition": 40, "operation": 1500}
    assert totals["total_merits"] == 2322 and data["operation_merits"] == 1500
    assert totals["cp"]["undermining"] == pytest.approx(552 / RULES.merits_per_cp("undermining"))
    assert totals["cp"]["reinforcement"] == pytest.approx(230 / RULES.merits_per_cp("reinforcement"))
    assert "operation" not in totals["cp"]  # les opérations ne touchent aucun compteur de système
    previous = _summary(conn, "previous")
    assert previous["totals"]["merits"] == {"reinforcement": 100}
    today = _summary(conn, "today")  # minuit UTC : la séance du vendredi seule, dans la cible
    assert today["totals"]["merits"] == {"undermining": 92}
    assert [s["name"] for s in _group(today, "squad")] == ["Cible LYR"]
    conn.close()


def test_faction_work_counts_what_helps_it_and_what_hurts_it(settings: Settings) -> None:
    conn = _prepare(settings)
    data = _summary(conn)
    assert data["totals"]["faction"] == {
        "missions": 2,  # la sienne, et celle d'une autre faction dont les effets la touchaient
        "influence_up": 6,
        "influence_down": 0,
        "bounties": 1_200_000,  # sa part des primes et ses obligations ; pas le reste
        "trade": 20_000,  # le bénéfice à sa station, pas la vente chez l'autre
        "exploration": 6_000,
        "organic": 2_000_000,
        "failed": 1,  # acceptée avant la période, ratée pendant
        # quatre meurtres dans sa juridiction, rangés par victime ; ni l'autre faction, ni les voies de fait
        "power_kills": 2,  # deux agents de puissance, lus à leur dernier scan complet
        "faction_kills": 2,  # son policier, et une victime jamais scannée
    }
    maison = _group(data, "power")[0]
    assert maison["name"] == "Maison" and maison["faction"]["influence_up"] == 3 and maison["faction"]["missions"] == 1
    assert maison["faction_present"] and maison["influence"] == pytest.approx(0.45)
    assert maison["influence_delta"] == pytest.approx(0.05)  # depuis le relevé d'avant le tick
    without = _summary(conn, faction=None)
    assert without["totals"]["faction"]["missions"] == 0 and without["totals"]["total_merits"] == 2322
    # une période qui commence entre le scan et le meurtre lit encore la victime à son scan
    late = contribution.summarize(
        conn, RULES, power=ALD, faction=VALE, squad=SQUAD, start=datetime(2026, 9, 24, 8, 45, 30, tzinfo=UTC), end=NOW
    )
    assert (late["totals"]["faction"]["power_kills"], late["totals"]["faction"]["faction_kills"]) == (2, 2)
    conn.close()


def test_power_agents_are_neutral_and_the_factions_ships_are_a_danger() -> None:
    """Décision 6 : dans la juridiction de la faction suivie, un agent de puissance abattu ne lui coûte aucune
    influence connue (neutre) ; ses vaisseaux et sa police abattus lui nuisent, en couleur de danger, seulement s'il y
    en a."""
    from emerit.app import present

    agents = {"power_kills": 18}
    assert share.work_line(agents, VALE) == "18 agents de puissance abattus dans sa juridiction"
    assert "color" not in share.work_html(agents, VALE, "#c00000")  # neutre : jamais dans la couleur du danger
    both = {"missions": 1, "power_kills": 1, "faction_kills": 1}
    assert share.work_line(both, VALE) == (
        "1 mission ; 1 agent de puissance abattu dans sa juridiction ; ⚠ 1 vaisseau de M.A. Faction Corp. ou de sa"
        " police abattu"
    )
    rich = share.work_html(both, "Aube & Fils", "#c00000")
    assert "<span style='color:#c00000'>⚠ 1 vaisseau d&#x27;Aube &amp; Fils ou de sa police abattu</span>" in rich
    assert share.work_html(both, VALE) == html.escape(share.work_line(both, VALE))  # sans couleur : le texte seul
    here = present.here_activity_html(
        {"period_label": "ce cycle", "address": 1, "faction": VALE, "system": {"faction": both}}, "#c00000"
    )
    assert "<span style='color:#c00000'>⚠ 1 vaisseau de M.A. Faction Corp." in here
    title, _value, lines = present.activity_card(
        {"totals": {"merits": {}, "cp": {}, "total_merits": 0, "faction": agents}, "targets": {"merits": {}},
         "faction": VALE},
        "#c00000",
    )  # fmt: skip
    assert lines[1] == "M.A. Faction Corp. : 18 agents de puissance abattus dans sa juridiction"


def test_systems_are_grouped_squad_targets_first(settings: Settings) -> None:
    """Cibles d'escadron, puis ta puissance, puis la faction (présente, ou touchée par tes missions), puis ailleurs ;
    une cible sans action de ta part est nommée à part."""
    conn = _prepare(settings)
    data = _summary(conn)
    names = {key: [s["name"] for s in _group(data, key)] for key in contribution.GROUPS}
    assert names == {"squad": ["Cible LYR"], "power": ["Maison"], "faction": ["Lyre Ailleurs"], "other": ["Vide"]}
    cible = _group(data, "squad")[0]
    assert cible["target"] and cible["power"] == "Li Yong-Rui" and cible["merits"] == {"undermining": 552}
    ailleurs = _group(data, "faction")[0]
    assert ailleurs["power"] == "Zemina Torval" and ailleurs["faction"]["influence_up"] == 2
    assert data["idle_targets"] == [{"address": OUBLIEE, "name": "Oubliée"}]
    targets = data["targets"]
    assert targets["merits"] == {"undermining": 552} and targets["faction"]["influence_up"] == 1
    assert data["period_label"] == "depuis le tick" and data["start"] == "2026-09-24T07:00:00Z"
    conn.close()


def test_the_commander_name_is_read_from_the_newest_journals_and_never_stored(settings: Settings) -> None:
    """Décision D160 : le rapport est signé de ton nom de commandant, relu dans les journaux les plus récents (un
    fichier de suite, sans en-tête de session, renvoie au précédent) ; la base ne le garde jamais."""
    assert identity.commander_name(None) is None
    assert identity.commander_name(settings.journal_dir) is None  # aucun journal
    assert identity.commander_name(settings.journal_dir / "absent") is None
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-20T100000.01.log",
        [
            _ev(20, "10:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
            _ev(20, "10:00:01", "Commander", FID="F9", Name="Ancien"),
            _ev(20, "10:00:05", "LoadGame", Commander="Ancien", FID="F9", Ship="Anaconda", Credits=1, Loan=0),
        ],
    )
    assert identity.commander_name(settings.journal_dir) == "Ancien"
    _prepare(settings).close()  # deux sessions plus récentes, celles de « Secret »
    write_journal(
        settings.journal_dir,
        "Journal.2026-09-25T110000.02.log",  # la suite de la session du vendredi : ni Commander ni LoadGame
        [_ev(25, "11:00:00", "Fileheader", part=2, language="French/FR", gameversion="4.4.1.1", build="r1")],
    )
    assert identity.commander_name(settings.journal_dir) == "Secret"
    conn = db.connect_readonly(settings.db_path)
    stored = conn.execute("SELECT count(*) FROM journal_events WHERE payload LIKE '%Secret%'").fetchone()[0]
    meta = conn.execute("SELECT count(*) FROM meta WHERE value LIKE '%Secret%'").fetchone()[0]
    conn.close()
    assert stored == 0 and meta == 0
    assert share.activity_signature(None, "Secret") == "CMDR Secret"
    assert share.activity_signature("  Le   Surnom ", "Secret") == "Le Surnom"  # le nom saisi le remplace
    assert share.activity_signature("", None) == ""


def test_the_report_names_you_only_as_you_sign_and_can_keep_to_the_targets(settings: Settings) -> None:
    conn = _prepare(settings)
    data = _summary(conn)
    conn.close()
    full = share.activity_report(data, signature="CMDR Test", now=NOW, lang=share.FRENCH)
    assert full["username"] == "Emerit · Bilan" and full["allowed_mentions"] == {"parse": []}
    head = full["embeds"][0]
    assert head["title"] == "📋 Bilan de CMDR Test · depuis le tick"
    assert "**2 322 mérites** pour Arissa Lavigny-Duval" in head["description"]
    assert "déstabilisation 552 (≈ 120 pts)" in head["description"]
    assert "M.A. Faction Corp. : 2 missions (+6), primes 1,2 M cr" in head["description"]
    # les agents de puissance abattus dans sa juridiction sont neutres ; sa police et ses vaisseaux lui nuisent
    assert (
        "biologie 2,0 M cr ; 2 agents de puissance abattus dans sa juridiction ; 1 mission ratée,"
        " ⚠ 2 vaisseaux de M.A. Faction Corp. ou de sa police abattus" in head["description"]
    )
    squad = full["embeds"][1]
    assert squad["title"] == "★ Cibles de l'escadron (2)"
    assert [f["name"] for f in squad["fields"]] == ["★ Cible LYR · Exploité de Li Yong-Rui"]
    assert "Sans action de ta part : ★ Oubliée" in squad["description"]
    titles = [e["title"] for e in full["embeds"][2:]]
    assert titles == ["Systèmes d'Arissa Lavigny-Duval (1)", "Systèmes de M.A. Faction Corp. (1)", "Ailleurs (1)"]
    assert full["embeds"][-1]["footer"]["text"] == share.ACTIVITY_FOOTER
    text = json.dumps(full, ensure_ascii=False)
    assert "Secret" not in text and "StarPos" not in text  # ni le nom de commandant ni une position
    targets = share.activity_report(data, scope="targets", now=NOW, lang=share.FRENCH)
    assert targets["embeds"][0]["title"] == "📋 Bilan · depuis le tick · cibles de l'escadron"
    assert len(targets["embeds"]) == 2
    kept = json.dumps(targets, ensure_ascii=False)
    assert "Maison" not in kept and "Vide" not in kept and "Lyre Ailleurs" not in kept
    assert "**552 mérites** pour Arissa Lavigny-Duval : déstabilisation 552" in targets["embeds"][0]["description"]
    assert share.to_markdown(targets, lang=share.FRENCH).startswith(
        "**📋 Bilan · depuis le tick · cibles de l'escadron**"
    )


def test_the_engine_signs_and_sends_the_report_to_the_activity_webhook(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emerit.app.engine import AppEngine

    _prepare(settings).close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    try:
        engine.set_strategy_faction(VALE)
        engine.target_system("Cible LYR", "squad", CIBLE)
        engine.target_system("Oubliée", "squad", OUBLIEE)
        engine.target_system("Vide", "perso", VIDE)  # une cible perso n'est pas une cible d'escadron
        assert engine.set_activity_signature("  CMDR   Test  ") == "CMDR Test"
        assert engine.activity_signature() == "CMDR Test"
        data = engine.activity("tick")
        assert data["signature"] == "CMDR Test" and data["faction"] == VALE
        assert [s["name"] for s in _group(data, "squad")] == ["Cible LYR"]
        assert [s["name"] for s in _group(data, "other")] == ["Vide"]
        payload = engine.activity_payload("tick", "targets")
        with pytest.raises(share.ShareError, match="aucun webhook Bilan"):
            engine.share_send("activity", payload)
        assert engine.set_webhook("activity", HOOK) == "webhook n° 123456789012345678"
        assert engine.webhooks()["activity"]["configured"]
        capture = Capture()
        monkeypatch.setattr(net, "_default_opener", capture)
        engine.set_auto_share("powerplay", {"alerts": True, "report": True})
        assert engine._job_discord() == alerts.IDLE and capture.requests == []  # rien d'automatique vers Bilan
        assert engine.share_send("activity", payload) == "message publié sur le webhook Bilan"
        method, url, body = capture.requests[0]
        assert (method, url) == ("POST", HOOK + "?wait=true") and body["username"] == "Emerit · Bilan"
        assert body["embeds"][0]["title"].startswith("📋 Bilan de CMDR Test")
        assert engine.set_activity_signature("   ") == "" and engine.activity_signature() == ""
        again = engine.activity("tick")  # sans nom saisi : ton nom de commandant, relu dans tes journaux
        assert again["signature"] == "CMDR Secret" and again["signature_source"] == "journal"
        assert engine.activity_payload("tick")["embeds"][0]["title"].startswith("📋 Bilan de CMDR Secret")
        conn = db.connect_readonly(settings.db_path)
        logged = conn.execute("SELECT host, path FROM source_requests").fetchall()
        raw = repo.get_meta(conn, share.WEBHOOK_META_KEYS["activity"]) or ""
        conn.close()
        assert [tuple(row) for row in logged] == [("discord.com", "/api/webhooks/123456789012345678/…")]
        assert raw and TOKEN not in raw
    finally:
        engine.stop()


def test_the_command_previews_the_activity_report_and_asks_before_sending(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    conn = _prepare(settings)
    repo.set_meta(conn, share.SIGNATURE_META_KEY, "CMDR Test")
    conn.close()
    capture = Capture()
    monkeypatch.setattr(net, "_default_opener", capture)
    assert cmd_share(settings, "activity", period="previous", dry_run=True, now=NOW) == 0
    out = capsys.readouterr().out
    assert out.startswith("**📋 Bilan de CMDR Test · cycle précédent**") and "renforcement 100" in out
    conn = db.connect(settings.db_path)
    repo.delete_meta(conn, share.SIGNATURE_META_KEY)
    conn.close()
    assert cmd_share(settings, "activity", targets_only=True, dry_run=True, now=NOW) == 0
    assert capsys.readouterr().out.startswith("**📋 Bilan de CMDR Secret · depuis le tick · cibles de l'escadron**")
    assert cmd_share(settings, "activity", targets_only=True, now=NOW) == 3
    assert "aucun webhook Bilan" in capsys.readouterr().out
    conn = db.connect(settings.db_path)
    repo.set_meta(conn, share.WEBHOOK_META_KEYS["activity"], vault.protect(HOOK))
    conn.close()
    assert cmd_share(settings, "activity", ask=lambda _question: "n", now=NOW) == 0 and capture.requests == []
    assert cmd_share(settings, "activity", targets_only=True, ask=lambda _question: "o", now=NOW) == 0
    assert len(capture.requests) == 1 and capture.requests[0][2]["username"] == "Emerit · Bilan"


def test_the_squad_tab_shows_the_period_and_shares_after_a_preview(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _prepare(settings)
    repo.set_meta(conn, share.SIGNATURE_META_KEY, "CMDR Test")
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(VALE)
    engine.target_system("Cible LYR", "squad", CIBLE)
    window = MainWindow(engine, engine.settings)
    capture = Capture()
    monkeypatch.setattr(net, "_default_opener", capture)
    try:
        page = window.squad_page
        assert window.tabs.tabText(window.tabs.indexOf(page)) == "Bilan"
        assert window.signature_edit.text() == "CMDR Test"
        assert window.signature_edit.placeholderText() == "vide : CMDR Secret, lu dans tes journaux"
        page.period_box.setCurrentIndex(page.period_box.findData("tick"))
        page.refresh(force=True)
        assert page.card_merits.value.text() == "2 322"
        # trois tuiles (lot B, tranche 2) : la sape est une ligne de « Mérites », plus une tuile à part
        assert not hasattr(page, "card_sape") and "déstabilisation 552" in page.card_merits.lines.text()
        assert page.card_targets.value.text() == "1 sur 1"
        assert page.table.rowCount() == 4
        assert [page.table.item(row, 0).text() for row in range(4)] == [
            "★ Cible LYR",
            "Maison",
            "Lyre Ailleurs",
            "Vide",
        ]
        assert page.table.horizontalHeaderItem(0).text() == "Système"
        assert "signé « CMDR Test »" in page.info.text()
        # un clic sur un système ouvre sa fiche, facette « Powerplay et BGS », comme depuis le tableau de bord (D173)
        assert page.row_address(1) == MAISON
        page.on_table_clicked(1, 0)
        assert window.tabs.currentWidget() is window.consulted and window.consulted.followed == (MAISON, "Maison")
        assert window.consulted.facet() == "powerplay"
        pages: list[str] = []
        monkeypatch.setattr(window.strategy_page, "open_table", lambda kind: pages.append(kind))
        page.card_targets.clicked.emit("targets")  # la tuile des cibles : la page Cibles de Stratégie
        assert pages == ["targets"]
        window.tabs.setCurrentWidget(page)
        # la tuile de la faction : les seules lignes où tu as travaillé pour elle, une puce qui le dit ; « Mérites » :
        # toutes les lignes
        page.followed_filter_button.click()
        worked = [page.table.item(row, 0).text() for row in range(4) if not page.table.isRowHidden(row)]
        assert worked and len(worked) < 4 and not page.filter_chip.isHidden()
        assert page.filter_chip.text() == f"Filtre : travail pour {VALE} ✕"
        page.card_merits.clicked.emit("merits")
        assert not any(page.table.isRowHidden(row) for row in range(4)) and page.filter_chip.isHidden()
        # à côté du tableau, le rapport tel qu'il partirait sur le webhook Bilan
        assert "Bilan de CMDR Test" in page.report.toPlainText()
        page.period_box.setCurrentIndex(page.period_box.findData("previous"))
        assert page.card_merits.value.text() == "100"
        assert engine.ui_state("squad_period") == "previous"
        window.webhook_edits["activity_powerplay"].setText(HOOK)
        window.save_webhook("activity_powerplay")
        assert window.webhook_states["activity_powerplay"].text().endswith("webhook n° …5678")
        page.share("targets")
        dialog = page.share_dialog
        assert dialog is not None and dialog.configured and dialog.kind == "activity_powerplay"
        dialog.send()
        assert len(capture.requests) == 1 and capture.requests[0][2]["username"] == "Emerit · Bilan Powerplay"
        assert window.statusBar().currentMessage() == "Discord a confirmé l’envoi depuis l’aperçu « Bilan Powerplay »."
        window.signature_edit.setText("CMDR Autre")
        window.save_signature()
        engine.flush_writes()
        assert engine.activity_signature() == "CMDR Autre"
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_the_recap_rows_and_card_read_like_the_other_summaries(settings: Settings) -> None:
    """Le tableau du Bilan a le format des pages de Stratégie (le système d'abord, son adresse pour ouvrir la fiche, des
    clés de tri numériques) ; la tuile « Bilan » de Stratégie et le rapport complet lisent le même bilan (lot B, tranche
    2 : la page « Ton bilan » de Stratégie est devenue l'écran Bilan)."""
    from emerit.app import present

    conn = _prepare(settings)
    data = _summary(conn)
    conn.close()
    data["signature"] = "CMDR Test"
    report = share.activity_report(data, signature="CMDR Test", now=NOW, lang=share.FRENCH)
    assert report["embeds"][0]["title"] == "📋 Bilan de CMDR Test · depuis le tick"
    columns = present.activity_columns()
    assert columns[:3] == ["Système", "Groupe", "Puissance"]
    rows = present.activity_rows(data)
    names = [row["cells"][0][0] for row in rows]
    assert names == ["★ Cible LYR", "Maison", "Lyre Ailleurs", "Vide"]
    assert [row["address"] for row in rows] == [CIBLE, MAISON, AILLEURS, VIDE]
    assert [row["name"] for row in rows] == ["Cible LYR", "Maison", "Lyre Ailleurs", "Vide"]
    cible = rows[0]["cells"]
    assert cible[1][0] == "★ Cible d'escadron" and cible[2][0] == "Exploité de Li Yong-Rui"
    assert cible[4] == ["552", 552] and cible[3] == ["", 0]  # sape, pas de renfort
    maison = rows[1]["cells"]
    # « Ta part » (29/09/2026) : le renfort de Maison n'a aucun relevé sur la période, et la cellule le dit
    assert columns[7] == "Ta part" and maison[7][:2] == ["renforcement non relevé", -1.0]
    assert maison[7][2].startswith("Renforcement du système non relevé sur la période")
    assert maison[8] == ["1 (+3)", 3] and maison[9] == ["1,2 M cr", 1_200_000]
    assert maison[12][0] == "45,0 % (+5,0 pt infl.)"
    assert rows[1]["faction_work"] and not rows[3]["faction_work"]  # Maison : une mission ; Vide : rien
    assert all(len(row["cells"]) == len(columns) for row in rows)
    # chaque en-tête a son aide (seule « Ta part » en avait une)
    assert all(present.activity_column_help(index) for index in range(len(columns)) if index != 7)
    assert present.activity_column_help(3) == "Tes mérites de renforcement dans ce système sur la période."
    title, value, lines = present.activity_card(data)
    assert (title, value) == ("Bilan · depuis le tick", "2\u202f322 mérites")
    assert lines[0].startswith("opérations 1\u202f500, déstabilisation 552 (≈ 120 PC)")
    assert lines[1].startswith("M.A. Faction Corp. : 2 missions (+6)")
    assert lines[2] == "★ cibles de l'escadron : 1 sur 2 où tu as agi, déstabilisation 552"
    assert lines[3] == "rapport signé « CMDR Test »"


def test_the_recap_tile_of_strategy_opens_the_recap_and_reads_the_same_computation(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La tuile « Bilan » de l'écran Stratégie ouvre l'écran Bilan (sa page « Ton bilan » n'existe plus, lot B, tranche
    2) ; elle lit le même calcul que lui (`AppEngine.recap`) : un changement de période fait un seul bilan pour l'écran,
    la tuile et le volet du rapport. Rien ne part avant « Envoyer »."""
    from PySide6.QtWidgets import QApplication

    from emerit import contribution as contribution_module
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _prepare(settings).close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(VALE)
    engine.target_system("Cible LYR", "squad", CIBLE)
    window = MainWindow(engine, engine.settings)
    capture = Capture()
    monkeypatch.setattr(net, "_default_opener", capture)
    try:
        page, squad = window.strategy_page, window.squad_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        assert page.summary_activity.title.text() == "Bilan · depuis le tick"
        assert page.summary_activity.value.text() == "2\u202f322 mérites"
        # la tuile réduite (lot B, tranche 5) : son chiffre et son libellé d'action ; la signature est à l'écran Bilan
        assert "Ton bilan ›" in page.summary_activity.lines.text()
        page.open_table("activity")  # le clic sur la tuile : l'écran Bilan, sur ses mérites
        assert window.tabs.currentWidget() is squad and squad.current_tab() == "merits"
        squad.refresh(force=True)
        assert "signé « CMDR Secret »" in squad.info.text()
        assert squad.table.rowCount() == 4 and squad.table.item(0, 0).text() == "★ Cible LYR"
        assert "Bilan de CMDR Secret" in squad.report.toPlainText()
        # une période changée : un seul bilan, pour l'écran, la tuile et le rapport
        loads: list[str] = []
        load = contribution_module.load_recap
        monkeypatch.setattr(
            contribution_module,
            "load_recap",
            lambda *args, **kwargs: (loads.append(kwargs.get("period")), load(*args, **kwargs))[1],
        )
        squad.period_box.setCurrentIndex(squad.period_box.findData("previous"))
        assert loads == ["previous"] and engine.ui_state("squad_period") == "previous"
        assert squad.table.rowCount() == 1 and page.summary_activity.value.text() == "100 mérites"
        squad.set_period("tick")
        assert squad.table.rowCount() == 4 and page.summary_activity.title.text() == "Bilan · depuis le tick"
        # rien ne part avant « Envoyer » : le menu « Partager » de Stratégie ouvre l'aperçu
        page.share_activity("targets")
        dialog = page.share_dialog
        assert dialog is not None and dialog.kind == "activity_powerplay" and not dialog.configured
        assert "cibles de l'escadron" in share.to_markdown(dialog.payload, lang=share.FRENCH).splitlines()[0]
        dialog.send()
        assert capture.requests == [] and "Aucun webhook" in dialog.status.text()
        dialog.reject()
        # les pages de Stratégie n'ont plus ni période, ni partage, ni rapport à elles
        page.open_table("power")
        assert not hasattr(page, "table_report") and not hasattr(page, "table_period")
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_your_activity_in_the_current_system_is_its_report_line(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D171 : l'encadré « Ton bilan ici » de l'écran Ici reprend, pour un seul système, la ligne du rapport personnel
    sur la période."""
    from PySide6.QtWidgets import QApplication

    from emerit.app import present
    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    conn = _prepare(settings)
    report = _summary(conn)
    expected = next(s for g in report["groups"] for s in g["systems"] if s["address"] == MAISON)
    here = contribution.at_system(
        conn, RULES, power=ALD, faction=VALE, squad=SQUAD, address=MAISON, period="tick", now=NOW, local=UTC
    )
    assert here["period_label"] == "depuis le tick" and here["system"]["name"] == "Maison"
    assert here["system"]["merits"] == expected["merits"] and here["system"]["faction"] == expected["faction"]
    assert here["system"]["group"] == "power" and here["start"] == report["start"]
    nothing = contribution.at_system(
        conn, RULES, power=ALD, faction=VALE, squad=SQUAD, address=999, period="tick", now=NOW, local=UTC
    )
    assert nothing["system"] is None
    text = present.here_activity_html(here)
    assert (
        text.startswith("<b>depuis le tick</b>") and "mérites" in text and VALE in text and "influence 45,0 %" in text
    )
    assert "rien ici" in present.here_activity_html(nothing)
    assert "en attente" in present.here_activity_html({"period_label": "depuis le tick", "address": None})
    conn.close()
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine.set_strategy_faction(VALE)
    assert engine.activity_here("tick")["address"] is None  # aucun système courant sans journaux suivis
    assert engine.activity_here("tick", MAISON)["system"]["total_merits"] == expected["total_merits"]
    window = MainWindow(engine, engine.settings)
    try:
        assert "en attente" in window.here.here_total.text()
        window.here.guide_address = MAISON
        window.here.here_period_box.setCurrentIndex(window.here.here_period_box.findData("tick"))
        window.here.refresh_here(force=True)
        # le total en gras, puis deux lignes courtes : les mérites par sorte, la faction et son influence
        assert window.here.here_total.text().endswith("mérites") and VALE in window.here.here_lines.text()
        assert "influence 45,0 %" in window.here.here_lines.text()
        # la phrase complète en infobulle, celle du rapport personnel
        assert window.here.here_total.toolTip().startswith("<b>depuis le tick</b>")
        window.here.here_period_box.setCurrentIndex(window.here.here_period_box.findData("previous"))
        assert engine.ui_state("guide_period") == "previous"
        assert window.here.here_total.text() == "100 mérites"  # le cycle précédent : les 100 mérites d'avant le tick
        window.here.guide_address = 999
        window.here.refresh_here()  # système changé : recalcul sans attendre
        assert "rien ici" in window.here.here_total.text() and window.here.here_lines.isHidden()
    finally:
        window.timer.stop()
        window.close()


def test_the_report_counts_what_the_game_counter_gained_not_the_duplicate_lines(settings: Settings) -> None:
    """D175 : le jeu écrit parfois une ligne de mérites en double, ou une ligne que la suivante dément ; le rapport
    compte ce que le compteur a gagné, comme le total du cycle du guide (mesuré : 12 205 annoncés pour 10 641)."""
    from emerit.app import views

    events = [
        _ev(24, "07:30:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(24, "07:30:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _ev(24, "07:30:06", "Powerplay", Power=ALD, Rank=100, Merits=1000, TimePledged=1),
        _jump(24, "07:30:10", "Cible LYR", CIBLE, "Li Yong-Rui", "Exploited", event="Location"),
        _merits(24, "08:00:00", 300, 1300),
        _merits(24, "08:00:01", 300, 1300),  # la même ligne, écrite deux fois
        _merits(24, "08:10:00", 200, 1500),
        _merits(24, "08:20:00", 50, 1350),  # repart de 1 300 : la ligne de 200 n'a jamais existé pour le serveur
        _merits(24, "08:30:00", 150, 1500),
        _ev(24, "09:00:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-24T073000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    try:
        data = contribution.load(conn, RULES, power=ALD, faction=None, squad=SQUAD, period="tick", now=NOW, local=UTC)
        assert data["totals"]["total_merits"] == 500 and data["totals"]["merits"] == {"undermining": 500}
        assert views.cycle_view(conn, NOW, RULES)["merits"] == 500  # le même chiffre que le guide
    finally:
        conn.close()


class _Paris2026(tzinfo):
    """Paris à l'automne 2026, sans base des fuseaux (absente sous Windows) : heure d'été jusqu'au dimanche 25 octobre
    à 3 h, heure d'hiver ensuite."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=1)
        return timedelta(hours=2) if dt.replace(tzinfo=None) < datetime(2026, 10, 25, 3) else timedelta(hours=1)

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt) - timedelta(hours=1)

    def tzname(self, dt: datetime | None) -> str:
        return "CEST" if self.dst(dt) else "CET"

    def fromutc(self, dt: datetime) -> datetime:
        naive = dt.replace(tzinfo=None)
        offset = timedelta(hours=2) if naive < datetime(2026, 10, 25, 1) else timedelta(hours=1)
        return (naive + offset).replace(tzinfo=self)


def test_yesterday_follows_the_change_of_hour() -> None:
    """Le 26/10/2026 à 00:30 à Paris, « hier » est le dimanche du passage à l'heure d'hiver : 25 heures, de minuit
    heure d'été à minuit heure d'hiver ; « aujourd'hui » part de ce second minuit."""
    paris = _Paris2026()
    now = datetime(2026, 10, 25, 23, 30, tzinfo=UTC)  # 00:30 le lundi 26, heure d'hiver
    start, end = contribution.period_bounds("yesterday", now, paris)
    assert (start, end) == (datetime(2026, 10, 24, 22, tzinfo=UTC), datetime(2026, 10, 25, 23, tzinfo=UTC))
    assert end - start == timedelta(hours=25)
    assert contribution.period_bounds("today", now, paris) == (end, now)


def test_rescue_merits_are_kept_apart_from_the_counter_of_the_system_you_hand_them_in(settings: Settings) -> None:
    """Returning salvage earns personal merits separately from system reinforcement."""
    from dataclasses import replace

    from emerit import tracking
    from emerit.app import present

    rule = RULES.activities["collect_salvage"]
    assert rule.handin_counter == "none"
    assert "ne permet pas d'attribuer le renforcement au port de retour" in rule.handin_counter_source
    assert RULES.verification.handin_follow_seconds == 3
    # les valeurs citées sont celles d'un joueur sans avantage d'escadron (relu le 30/09/2026)
    assert "260 mérites par boîte noire, 77 par débris d'épave" in rule.detail
    assert "10 %" in rule.detail and "285 et 85" in rule.detail
    assert "ne montent pas le renforcement" in rule.note
    events = [
        _ev(24, "20:00:00", "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(24, "20:00:05", "LoadGame", Commander="Secret", FID="F1", Ship="Anaconda", Credits=1, Loan=0),
        _jump(24, "20:00:10", "Cible LYR", CIBLE, "Li Yong-Rui", "Exploited", event="Location"),
        _merits(24, "20:30:00", 460, 1460),  # une sape, là où tu ramasses
        _jump(24, "21:10:00", "Maison", MAISON, ALD, "Stronghold"),
        _ev(24, "21:20:00", "SearchAndRescue", MarketID=7001, Name="usscargoblackbox", Count=4, Reward=96_000),
        _merits(24, "21:20:01", 1_025, 2_485),
        _ev(24, "21:20:15", "SearchAndRescue", MarketID=7001, Name="wreckagecomponents", Count=12, Reward=90_000),
        _merits(24, "21:20:16", 900, 3_385),
        _ev(24, "21:20:30", "SearchAndRescue", MarketID=7001, Name="occupiedcryopod", Count=8, Reward=200_000),
        _merits(24, "21:20:40", 26, 3_411),  # dix secondes après la remise : un autre gain, un renfort d'ici
        _ev(24, "22:00:00", "Shutdown"),
    ]
    write_journal(settings.journal_dir, "Journal.2026-09-24T200000.01.log", events)
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    data = contribution.load(conn, RULES, power=ALD, faction=None, squad=(), period="tick", now=NOW, local=UTC)
    home = next(s for g in data["groups"] for s in g["systems"] if s["address"] == MAISON)
    assert home["merits"] == {"salvage": 1_925, "reinforcement": 26} and home["total_merits"] == 1_951
    # seuls les 26 mérites de renfort valent des points : 1 925 mérites de sauvetage en auraient fait ≈ 740
    assert home["cp"] == {"reinforcement": pytest.approx(26 / RULES.merits_per_cp("reinforcement"))}
    assert set(home["share"]) == {"reinforcement"} and home["share"]["reinforcement"]["merits"] == 26
    totals = data["totals"]
    assert totals["merits"] == {"undermining": 460, "salvage": 1_925, "reinforcement": 26}
    assert "salvage" not in totals["cp"] and "salvage" not in totals["share"]
    assert contribution.PP_LABELS["salvage"] == "sauvetage rendu" and "salvage" not in contribution.CP_KINDS
    assert (
        share.merits_line(home["merits"], home["cp"], share.FRENCH)
        == "sauvetage rendu 1\u202f925, renforcement 26 (≈ 10 pts)"
    )
    assert present.merits_text(home["merits"], home["cp"]).startswith("sauvetage rendu 1\u202f925, renforcement 26")
    # la piste datée garde la sorte : la fiche et l'estimation en direct n'en tirent aucun point
    trail = contribution.timeline(
        conn, RULES, power=ALD, faction=None, address=MAISON, start=NOW - timedelta(days=1), end=NOW
    )["merits"]
    assert [(entry["kind"], entry["merits"]) for entry in trail] == [
        ("salvage", 1_025),
        ("salvage", 900),
        ("reinforcement", 26),
    ]
    assert [(merit.kind, merit.merits) for merit in tracking.merits_from(trail, RULES)] == [("reinforcement", 26)]
    # la sape de là où tu as ramassé n'y gagne rien non plus : non mesuré, aucun point n'est ajouté
    gains = contribution.undermining_gains(conn, RULES, power=ALD, start=NOW - timedelta(days=1), end=NOW)
    assert gains == [(460, 0.0, 0.0)]
    # une règle appliquée : sans elle (l'activité monterait le compteur d'ici), ces mérites sont un renfort
    counted = replace(RULES, activities={**RULES.activities, "collect_salvage": replace(rule, handin_counter="system")})
    again = contribution.load(conn, counted, power=ALD, faction=None, squad=(), period="tick", now=NOW, local=UTC)
    home = next(s for g in again["groups"] for s in g["systems"] if s["address"] == MAISON)
    assert home["merits"] == {"reinforcement": 1_951}
    conn.close()
