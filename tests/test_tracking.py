# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Track synthetic Powerplay counter changes and attributed activity through a complete weekly cycle."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import alerts, contribution, share, strategy, tracking
from emerit.collector import run_backfill
from emerit.config import Settings
from emerit.powerplay import cycle_id, cycle_start, iso_utc
from emerit.rules import (
    PROGRESS_CLAMPED,
    PROGRESS_DECODED,
    PROGRESS_MISSING,
    PROGRESS_READ,
    PROGRESS_RECOMPUTED,
    PROGRESS_UNREADABLE,
    ControlRules,
    load_rules,
)
from emerit.storage import db, repo
from tests.conftest import write_journal
from tests.strategy_text import french

RULES = load_rules()
CONTROL = RULES.control
ALD = "Arissa Lavigny-Duval"
LYR = "Li Yong-Rui"
VALE = "M.A. Faction Corp."
NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)  # un mardi : le cycle a commencé jeudi 24 à 07:00 UTC
CYCLE = cycle_id(NOW)
START = cycle_start(CYCLE)
LHS, HOME, EAGER, ACQ, LOST, BLIND = 7_000_000_101, 101, 102, 103, 104, 105
EXPLOITED, FORTIFIED = 350_000, 650_000
# Aster 42 : 11,31 % de sa bande au tick, puis la sape passe devant le renfort
P0 = 0.1131
# Maison : 45 % de sa bande avant l'érosion du tick, inscrite d'un bloc au compteur de sape
EROSION = (0.45 - CONTROL.decay_floor) * CONTROL.tick_erosion["Fortified"] * FORTIFIED


def _thin(text: str) -> str:
    """Les milliers comme Emerit les écrit : une espace fine insécable entre les groupes de chiffres."""
    return re.sub(r"(?<=\d) (?=\d{3}\b)", "\u202f", text)


def _wrapped(state: str, progress: float) -> float:
    """La progression telle que le jeu l'écrit sous le plancher : enroulée, 2³² ÷ bande plus haut."""
    return CONTROL.wrap_offsets[state] + progress


def _at(day: int, hour: int) -> str:
    return f"2026-09-{day:02d}T{hour:02d}:00:00Z"


def _obs(
    conn: sqlite3.Connection,
    address: int,
    at: str,
    *,
    state: str,
    power: str | None,
    progress: float | None,
    reinforcement: int | None,
    undermining: int | None,
    conflict: list[dict[str, Any]] | None = None,
) -> None:
    moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
    conn.execute(
        "INSERT INTO pp_observations (system_address, observed_at, source, event, controlling_power, powerplay_state,"
        " control_progress, reinforcement, undermining, conflict_progress, cycle_id, change_kind)"
        " VALUES (?, ?, 'eddn', 'FSDJump', ?, ?, ?, ?, ?, ?, ?, 'sample')",
        (
            address,
            at,
            power,
            state,
            progress,
            reinforcement,
            undermining,
            json.dumps(conflict) if conflict else None,
            cycle_id(moment),
        ),
    )


def _system(
    conn: sqlite3.Connection,
    address: int,
    name: str,
    x: float,
    *,
    state: str,
    power: str | None,
    progress: float | None,
    reinforcement: int | None,
    undermining: int | None,
    at: str,
    conflict: list[dict[str, Any]] | None = None,
) -> None:
    """Le système tel que la table `systems` le garde : son dernier relevé."""
    repo.upsert_system(conn, address, name, x, 0.0, 0.0, "2026-09-20T00:00:00Z", 1_000_000)
    moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
    conn.execute(
        "UPDATE systems SET controlling_power = ?, powerplay_state = ?, control_progress = ?, reinforcement = ?,"
        " undermining = ?, pp_observed_at = ?, cycle_id = ?, pp_state_since = '2026-08-01T00:00:00Z',"
        " conflict_progress = ?, powers = ? WHERE system_address = ?",
        (
            power,
            state,
            progress,
            reinforcement,
            undermining,
            at,
            cycle_id(moment),
            json.dumps(conflict) if conflict else None,
            json.dumps([power] if power else []),
            address,
        ),
    )


def _ev(at: str, event: str, **fields: Any) -> dict[str, Any]:
    return {"timestamp": at.replace(":00:00Z", ":00:00Z"), "event": event, **fields}


def _jump(at: str, name: str, address: int, power: str | None, state: str) -> dict[str, Any]:
    fields: dict[str, Any] = {"StarSystem": name, "SystemAddress": address, "StarPos": [float(address % 1000), 0, 0]}
    if power:
        fields["ControllingPower"] = power
    else:
        fields["Powers"] = [ALD]
    fields["PowerplayState"] = state
    return _ev(at, "FSDJump", **fields)


def _merits(at: str, gained: int, total: int) -> dict[str, Any]:
    return _ev(at, "PowerplayMerits", Power="A. Lavigny-Duval", MeritsGained=gained, TotalMerits=total)


def _paid(at: str, gained: int, total: int) -> list[dict[str, Any]]:
    """Des mérites ronds payés par une mission rendue juste avant : sans source écrite, un gain rond de 1 000 à 6 000
    mérites est une affectation, rangée à part (D195), et ces mérites-là ne compteraient plus au système."""
    mission = _ev(at, "MissionCompleted", Name="Mission_Support_name", MissionID=sum(map(ord, at)), Reward=10_000)
    return [mission, _merits(at, gained, total)]


def _journal() -> list[dict[str, Any]]:
    """Ta semaine : déstabilisation à Aster 42 (dont une mission pour la faction suivie et des mérites d'après le dernier
    relevé), déstabilisation dans un système relevé trop tôt, acquisition, déstabilisation dans un système jamais relevé, renforcement chez toi."""
    return [
        _ev(_at(24, 8), "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(_at(24, 8), "LoadGame", Commander="Secret", FID="F1", Ship="Python", Credits=1, Loan=0),
        _jump(_at(24, 9), "Aster 42", LHS, LYR, "Exploited"),
        _merits(_at(25, 10), 46_003, 47_003),
        _ev(
            _at(26, 15),
            "MissionCompleted",
            Faction=VALE,
            Name="Mission_Delivery_name",
            MissionID=21,
            Reward=100_000,
            FactionEffects=[
                {
                    "Faction": VALE,
                    "Effects": [],
                    "Influence": [{"SystemAddress": LHS, "Trend": "UpGood", "Influence": "++"}],
                }
            ],
        ),
        _jump(_at(26, 20), "Pressé", EAGER, LYR, "Exploited"),
        _merits(_at(26, 21), 9_200, 56_203),
        _jump(_at(27, 12), "Vide", ACQ, None, "Unoccupied"),
        *_paid(_at(27, 13), 4_000, 60_203),
        _jump(_at(27, 14), "Sans relevé", LOST, LYR, "Exploited"),
        _merits(_at(27, 15), 460, 60_663),
        _jump(_at(28, 12), "Maison", HOME, "A. Lavigny-Duval", "Fortified"),
        *_paid(_at(28, 13), 2_600, 63_263),
        *_paid(_at(28, 19), 2_000, 65_263),  # après le relevé de 18:00 qui met Maison sous son plancher
        _jump(_at(28, 21), "Aster 42", LHS, LYR, "Exploited"),
        _merits(_at(28, 22), 64_409, 129_672),
        *_paid(_at(29, 10), 4_600, 134_272),  # après le dernier relevé EDDN de Aster 42 (06:00)
        _ev(_at(29, 11), "Shutdown"),
    ]


def _prepare(settings: Settings) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2026-09-24T080000.01.log", _journal())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM pp_observations")  # seuls les relevés du cycle rejoué
    # cycle précédent de Aster 42, puis le cycle courant : sous le plancher, le jeu écrit la progression enroulée,
    # et un relevé illisible passe au milieu
    _obs(conn, LHS, _at(17, 8), state="Exploited", power=LYR, progress=0.17, reinforcement=0, undermining=0)
    _obs(conn, LHS, _at(23, 12), state="Exploited", power=LYR, progress=0.112857, reinforcement=40_000,
         undermining=60_000)  # fmt: skip
    lhs = [
        (_at(24, 8), P0, 0, 0),
        (_at(26, 12), P0 - 10_000 / EXPLOITED, 30_000, 40_000),
        (_at(28, 20), _wrapped("Exploited", P0 - 40_000 / EXPLOITED), 50_000, 90_000),
        (_at(28, 21), 5_000.0, 50_000, 90_000),  # ni lisible ni décodable
        (_at(29, 6), _wrapped("Exploited", P0 - 44_413 / EXPLOITED), 60_587, 105_000),
    ]
    for at, progress, reinforcement, undermining in lhs:
        _obs(conn, LHS, at, state="Exploited", power=LYR, progress=progress, reinforcement=reinforcement,
             undermining=undermining)  # fmt: skip
    _system(conn, LHS, "Aster 42", 10.0, state="Exploited", power=LYR, progress=lhs[-1][1], reinforcement=60_587,
            undermining=105_000, at=lhs[-1][0])  # fmt: skip
    # Maison, Fortifié d'Arissa : l'érosion du tick au compteur dès le premier relevé, puis une grosse sape
    home_start = 0.45 - EROSION / FORTIFIED
    _obs(conn, HOME, _at(24, 9), state="Fortified", power=ALD, progress=home_start, reinforcement=0,
         undermining=round(EROSION))  # fmt: skip
    home_last = _wrapped("Fortified", home_start + (5_000 - 300_000) / FORTIFIED)
    _obs(conn, HOME, _at(28, 18), state="Fortified", power=ALD, progress=home_last, reinforcement=5_000,
         undermining=round(EROSION) + 300_000)  # fmt: skip
    _system(conn, HOME, "Maison", 0.0, state="Fortified", power=ALD, progress=home_last, reinforcement=5_000,
            undermining=round(EROSION) + 300_000, at=_at(28, 18))  # fmt: skip
    # Pressé : relevé avant tes 2 000 points, qu'il ne contient pas encore
    _obs(conn, EAGER, _at(27, 12), state="Exploited", power=LYR, progress=0.1, reinforcement=0, undermining=1_000)
    _system(conn, EAGER, "Pressé", 20.0, state="Exploited", power=LYR, progress=0.1, reinforcement=0,
            undermining=1_000, at=_at(27, 12))  # fmt: skip
    # Vide : une course d'acquisition, Arissa devant
    first = [{"Power": ALD, "ConflictProgress": 0.05}, {"Power": LYR, "ConflictProgress": 0.02}]
    second = [
        {"Power": ALD, "ConflictProgress": 0.10},
        {"Power": LYR, "ConflictProgress": 0.05},
        {"Power": "Aisling Duval", "ConflictProgress": 0.01},
    ]
    _obs(conn, ACQ, _at(25, 12), state="Unoccupied", power=None, progress=None, reinforcement=None, undermining=None,
         conflict=first)  # fmt: skip
    _obs(conn, ACQ, _at(28, 12), state="Unoccupied", power=None, progress=None, reinforcement=None, undermining=None,
         conflict=second)  # fmt: skip
    _system(conn, ACQ, "Vide", 30.0, state="Unoccupied", power=None, progress=None, reinforcement=None,
            undermining=None, at=_at(28, 12), conflict=second)  # fmt: skip
    # Sans relevé : aucun relevé du cycle ; Illisible : un Bastion d'Arissa dont la progression ne se lit pas
    _system(conn, LOST, "Sans relevé", 40.0, state="Exploited", power=LYR, progress=0.3, reinforcement=0,
            undermining=0, at=_at(20, 12))  # fmt: skip
    _system(conn, BLIND, "Illisible", 50.0, state="Stronghold", power=ALD, progress=99_999.0, reinforcement=0,
            undermining=0, at=_at(29, 8))  # fmt: skip
    conn.execute("COMMIT")
    return conn


def _prefs() -> strategy.Prefs:
    return strategy.Prefs(power=ALD, faction=VALE, reference=(0.0, 0.0, 0.0), reference_name="Maison")


def _merits_cp(merits: int, kind: str, *, emergency: bool = False) -> float:
    """Les points d'un gain, selon les règles : en déstabilisation, la partie entière de chaque gain ÷ 4,6 (mesuré) ; en renforcement
    ÷ 2,6, ÷ 4 sous le plancher (Emergency Defence)."""
    if kind == "undermining":
        return float(int(merits // RULES.merits_per_control_point))
    return merits / RULES.merits_per_cp(kind, emergency=emergency)


LHS_COUNTED = _merits_cp(46_003, "undermining") + _merits_cp(64_409, "undermining")  # 10 000 + 14 001, gain par gain
LHS_LATER = _merits_cp(4_600, "undermining")  # 1 000, après le dernier relevé


def _old_status(self: ControlRules, state: str | None, raw: float | None) -> tuple[float | None, str]:
    """L'ancien écartement, pour comparer : au-delà de `outlier_progress` bandes, le relevé n'était pas lu."""
    if raw is None:
        return None, PROGRESS_MISSING
    value = float(raw)
    return (value, PROGRESS_READ) if abs(value) <= self.outlier_progress else (None, PROGRESS_UNREADABLE)


# --- le décodage, en un seul point ---------------------------------------------------------------------------------


def test_a_wrapped_progress_decodes_in_one_place_and_only_there() -> None:
    # les décalages exacts : 2³² ÷ diviseur de l'état, écrits comme diviseurs dans les règles (349 999 en Exploité)
    assert CONTROL.wrap_divisors == ControlRules().wrap_divisors  # le fichier embarqué reprend les valeurs par défaut
    assert CONTROL.wrap_offsets == {
        "Exploited": pytest.approx(2**32 / 349_999, abs=1e-9),
        "Fortified": pytest.approx(2**32 / 650_000, abs=1e-9),
        "Stronghold": pytest.approx(2**32 / 1_000_000, abs=1e-9),
    }
    assert CONTROL.wrap_offset("Exploited") == pytest.approx(12_271.370192, abs=1e-6)
    assert "29 septembre 2026" in CONTROL.wrap_source and "lecture seule" in CONTROL.wrap_source
    # lue telle quelle jusqu'à 1 000 bandes, négatifs compris ; 3,57 (Ega), 2,008 et les 14 bandes d'un Bastion très
    # renforcé (Minerva, 2025, écartés par l'ancien seuil de 10) ne sont pas des valeurs enroulées
    assert CONTROL.outlier_progress == 1000.0
    assert CONTROL.progress_status("Exploited", 0.3) == (0.3, PROGRESS_READ)
    assert CONTROL.progress_status("Exploited", -0.0137) == (-0.0137, PROGRESS_READ)
    assert CONTROL.progress_status("Exploited", 3.571436) == (3.571436, PROGRESS_READ)
    assert CONTROL.progress_status("Stronghold", 2.008154) == (2.008154, PROGRESS_READ)
    assert CONTROL.progress_status("Stronghold", 14.024991) == (14.024991, PROGRESS_READ)
    # enroulée : la valeur écrite moins 2³² ÷ diviseur (Aster 42, −1,40 %)
    value, status = CONTROL.progress_status("Exploited", 12_271.356206)
    assert status == PROGRESS_DECODED and value == pytest.approx(12_271.356206 - 2**32 / 349_999, abs=1e-9)
    value, status = CONTROL.progress_status("Exploited", 12_271.370117)
    assert status == PROGRESS_DECODED and value * 349_999 == pytest.approx(-26.4, abs=0.1)
    value, status = CONTROL.progress_status("Exploited", 12_271.370_8)
    assert status == PROGRESS_DECODED and value == pytest.approx(-0.5 / 349_999) and value < 0
    assert CONTROL.progress_status("Exploited", 12_271.3725) == (None, PROGRESS_UNREADABLE)  # + 0,0023 : pas enroulée
    # idempotent : une progression déjà décodée ressort telle quelle
    decoded = CONTROL.decode_progress("Exploited", 12_271.356206)
    assert CONTROL.decode_progress("Exploited", decoded) == decoded
    # au plus bas que le jeu écrive : bornée, la vraie progression est au plus celle-là (Tiolce, Shapsugabus)
    value, status = CONTROL.progress_status("Fortified", 6_607.507324)
    assert status == PROGRESS_CLAMPED and value == pytest.approx(6_607.507324 - 2**32 / 650_000, abs=1e-9)
    assert CONTROL.progress_status("Stronghold", 4_294.804688)[1] == PROGRESS_CLAMPED
    assert CONTROL.progress_status("Stronghold", -0.1625) == (-0.1625, PROGRESS_CLAMPED)  # écrite telle quelle aussi
    assert CONTROL.progress_status("Stronghold", -0.25) == (-0.25, PROGRESS_READ)  # recalculée : repasse lue
    # indécodable : écartée (None) et dite illisible ; absente : dite absente
    assert CONTROL.progress_status("Exploited", 6_607.0) == (None, PROGRESS_UNREADABLE)  # Wregoe DJ-X c28-45
    assert CONTROL.progress_status(None, 12_271.3) == (None, PROGRESS_UNREADABLE)
    assert CONTROL.progress_status("Exploited", None) == (None, PROGRESS_MISSING)
    # l'érosion du tick se lit sur la progression décodée : Bastion à −5 % après 400 000 points de sape au compteur
    wrapped = _wrapped("Stronghold", -0.05)
    expected = (0.35 - CONTROL.decay_floor) * CONTROL.tick_erosion["Stronghold"] * 1_000_000
    assert CONTROL.tick_erosion_cp("Stronghold", wrapped, 0, 400_000) == pytest.approx(expected, abs=1)
    # les états voisins et le plus bas que le jeu écrive viennent des règles
    assert (CONTROL.upper_state("Exploited"), CONTROL.lower_state("Exploited")) == ("Fortified", "Unoccupied")
    assert (CONTROL.upper_state("Stronghold"), CONTROL.lower_state("Stronghold")) == (None, "Fortified")
    assert CONTROL.lowest_progress("Stronghold") == pytest.approx(-0.1625)
    assert CONTROL.lowest_progress("Unoccupied") is None


def test_a_progress_written_at_the_lowest_is_recomputed_from_the_counters() -> None:
    """Shapsugabus (Défendu, cycle 2956) : le jeu écrit −16,26 % pendant que ses compteurs le mettent bien plus bas ;
    la vraie progression se recalcule depuis le relevé lisible le plus proche du cycle (le dernier d'avant, sinon le
    premier d'après), et une fois remonté, le relevé écrit recoupe le recalcul. Sans relevé lisible dans le cycle, la
    borne reste un majorant."""
    clamp = _wrapped("Stronghold", -0.1626)
    readings = [
        ("Stronghold", 0.10, 0, 0),
        ("Stronghold", clamp, 0, 320_000),  # vraie : 0,10 − 0,32 = −0,22
        ("Stronghold", clamp, 30_000, 320_000),  # −0,19
        ("Stronghold", _wrapped("Stronghold", -0.1565), 63_500, 320_000),  # remontée, lisible : −0,1565
    ]
    judged = CONTROL.settle(readings)
    assert judged[0] == (0.10, PROGRESS_READ)
    assert judged[1][1] == PROGRESS_RECOMPUTED and judged[1][0] == pytest.approx(-0.22)
    assert judged[2][1] == PROGRESS_RECOMPUTED and judged[2][0] == pytest.approx(-0.19)
    assert judged[3][1] == PROGRESS_DECODED and judged[3][0] == pytest.approx(0.10 + (63_500 - 320_000) / 1e6, abs=1e-5)
    # sans relevé d'avant : le premier d'après sert d'ancre
    after = CONTROL.settle([readings[1], readings[3]])
    assert after[0][1] == PROGRESS_RECOMPUTED and after[0][0] == pytest.approx(-0.1565 - 63_500 / 1e6, abs=1e-5)
    # un autre état ne sert pas d'ancre ; sans ancre, la borne reste, un majorant
    alone = CONTROL.settle([("Fortified", 0.2, 0, 0), readings[1]])
    assert alone[1] == (pytest.approx(clamp - 2**32 / 1e6), PROGRESS_CLAMPED)
    # l'érosion se lit sur le dernier relevé dont la progression se lit : ni bornée sans ancre, ni illisible
    rows = [("Stronghold", 0, 250_000), ("Stronghold", 0, 250_000), ("Stronghold", 0, 250_000)]
    marks = [(0.60 - 0.25, PROGRESS_READ), (None, PROGRESS_UNREADABLE), (-0.1626, PROGRESS_CLAMPED)]
    assert tracking.erosion_of(CONTROL, rows, marks) == pytest.approx(
        (0.60 - CONTROL.decay_floor) * CONTROL.tick_erosion["Stronghold"] * 1e6, abs=1
    )
    assert tracking.erosion_of(CONTROL, rows[1:], marks[1:]) == 0.0


def test_a_bad_wrapped_bounds_entry_is_refused(tmp_path: Any) -> None:
    from emerit.rules import _bounds

    assert _bounds(None, (-1.01, 2.0), "wrapped_bounds") == (-1.01, 2.0)
    assert _bounds([-1, 2], (0.0, 1.0), "wrapped_bounds") == (-1.0, 2.0)
    for bad in ([2, -1], [1], "x", [True, 2]):
        with pytest.raises(ValueError):
            _bounds(bad, (-1.01, 2.0), "wrapped_bounds")


# --- ce que le décodage change dans l'écran Stratégie ----------------------------------------------------------------


def test_a_system_below_its_floor_is_judged_on_its_wrapped_readings(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Avant, Maison (Consolidé d'Arissa, enroulé) était écarté : angle mort, aucune carte, aucune alerte ; Aster 42
    (Li Yong-Rui) n'était pas une cible. Décodés, l'un est à défendre, sous son plancher, alerte Discord comprise ;
    l'autre tombe au tick si la défense ne suit pas. Le Défendu illisible reste écarté, et compté."""
    conn = _prepare(settings)
    prefs = _prefs()
    with monkeypatch.context() as patch:
        patch.setattr(ControlRules, "progress_status", _old_status)
        before = strategy.build(conn, RULES, prefs, NOW)
    after = strategy.build(conn, RULES, prefs, NOW)
    names = {card["name"]: section["key"] for section in before["sections"] for card in section["cards"]}
    assert "Maison" not in names and "Aster 42" not in names
    assert before["power_summary"]["below_floor"] == 0 and before["power_summary"]["blind"] == 2
    cards = {card["name"]: (section["key"], card) for section in french(after)["sections"] for card in section["cards"]}
    section, home = cards["Maison"]
    assert section == "defend_now" and home["severity"] == "critique"
    assert home["headline"] == "sous son plancher : descend en Exploité au tick"
    assert home["margin_cp"] == pytest.approx(-0.038012 * FORTIFIED, abs=5)
    # la sape réelle, érosion du tick à part, comme partout
    cycle_metric = dict(home["metrics"])["Cycle"]
    assert cycle_metric == _thin(
        f"renforcement 5 000, déstabilisation réelle 300 000, érosion du tick {strategy._num(EROSION)}"
    )
    section, lhs = cards["Aster 42"]
    assert section == "attack_now" and lhs["headline"].startswith("déjà sous son plancher")
    summary = after["power_summary"]
    assert summary["below_floor"] == 1 and summary["decoded"] == 1 and summary["unreadable"] == 1
    assert summary["blind"] == 1  # le Bastion illisible
    assert summary["erosion"] == pytest.approx(EROSION, abs=1)
    report = strategy.text_report(after)
    assert "angles morts 1 (dont 1 illisible(s)) ; jugés sur une progression décodée ou recalculée 1" in report
    # l'alerte Discord de défense part de « À défendre » : Maison y est, maintenant
    defense = alerts.defense_alerts(after, alerts.PowerplayAuto(alerts=True))
    assert [alert.label for alert in defense] == ["Maison"]
    assert alerts.defense_alerts(before, alerts.PowerplayAuto(alerts=True)) == []
    # la page « Au tick, si rien ne change » : Maison descend d'un cran, Aster 42 redevient inoccupé ; avant, ni l'un
    # ni l'autre n'y étaient (angles morts)
    with monkeypatch.context() as patch:
        patch.setattr(ControlRules, "progress_status", _old_status)
        tick_before = strategy.table(conn, RULES, prefs, "tick", NOW)
        power_before = strategy.table(conn, RULES, prefs, "power", NOW)
    tick_after = french(strategy.table(conn, RULES, prefs, "tick", NOW))
    changes = {row["cells"][0][0]: row["cells"][3][0] for row in tick_after["rows"]}
    assert changes["Maison"] == "descend en Exploité" and changes["Aster 42"] == "redevient inoccupé"
    assert not {"Maison", "Aster 42"} & {row["cells"][0][0] for row in tick_before["rows"]}
    # la page de ta puissance : Maison y a sa ligne, sa marge sous le plancher, au lieu d'un angle mort
    power_after = strategy.table(conn, RULES, prefs, "power", NOW)
    rows = {row["cells"][0][0]: row for row in power_after["rows"]}
    assert "Maison" in rows and rows["Maison"]["cells"][2][1] == pytest.approx(home["margin_cp"], abs=1)
    assert "Maison" not in {row["cells"][0][0] for row in power_before["rows"]}
    assert "2 sans relevé ce cycle" in str(power_before["subtitle"])
    assert "1 sans relevé ce cycle" in str(power_after["subtitle"])
    conn.close()


def test_past_cycles_read_the_erosion_on_their_last_readable_reading(settings: Settings) -> None:
    """Use the last readable observation to determine erosion for closed cycles."""
    conn = _prepare(settings)
    old, clamped = 201, 202
    before = cycle_start(CYCLE - 1)
    start = 0.62  # un Fortifié à 62 % de sa bande avant l'érosion du tick
    eroded = (start - CONTROL.decay_floor) * CONTROL.tick_erosion["Fortified"] * FORTIFIED
    first = start - eroded / FORTIFIED
    conn.execute("BEGIN IMMEDIATE")
    # le compteur de sape porte l'érosion dès le tick, puis 500 000 et 520 000 points de sape réelle
    for at, progress, counter in (
        (before + timedelta(hours=3), first, round(eroded)),
        (before + timedelta(days=2), _wrapped("Fortified", start - (round(eroded) + 500_000) / FORTIFIED),
         round(eroded) + 500_000),
        (before + timedelta(days=5), 5_000.0, round(eroded) + 520_000),  # ni lisible ni décodable
    ):  # fmt: skip
        _obs(conn, old, iso_utc(at), state="Fortified", power=ALD, progress=progress, reinforcement=0,
             undermining=counter)  # fmt: skip
    # un Bastion dont le dernier relevé du cycle est écrit au plus bas : recalculé depuis le relevé d'avant
    stronghold = (0.40 - CONTROL.decay_floor) * CONTROL.tick_erosion["Stronghold"] * 1e6
    _obs(conn, clamped, iso_utc(before + timedelta(hours=2)), state="Stronghold", power=LYR,
         progress=0.40 - stronghold / 1e6, reinforcement=0, undermining=round(stronghold))  # fmt: skip
    _obs(conn, clamped, iso_utc(before + timedelta(days=4)), state="Stronghold", power=LYR,
         progress=_wrapped("Stronghold", -0.1626), reinforcement=0, undermining=round(stronghold) + 700_000)  # fmt: skip
    conn.execute("COMMIT")
    past = strategy._load_past(conn, CYCLE, CONTROL)
    power, reinforcement, real, erosion = past[old][CYCLE - 1]
    assert power == ALD and reinforcement == 0 and erosion == pytest.approx(eroded, abs=2)
    assert real == pytest.approx(520_000, abs=2)  # le compteur moins l'érosion ; avant, l'érosion comptait en sape
    power, _r, real, erosion = past[clamped][CYCLE - 1]
    assert power == LYR and erosion == pytest.approx(stronghold, abs=2) and real == pytest.approx(700_000, abs=2)
    # la fiche lit ses cycles de même
    cycles = tracking.load_cycles(conn, RULES, old, START - timedelta(days=7), NOW)
    assert cycles[0].erosion == pytest.approx(eroded, abs=2) and cycles[0].points[-1].undermining == pytest.approx(
        520_000, abs=2
    )
    cycles = tracking.load_cycles(conn, RULES, clamped, START - timedelta(days=7), NOW)
    assert [point.status for point in cycles[0].points] == [PROGRESS_READ, PROGRESS_RECOMPUTED]
    assert cycles[0].points[-1].progress == pytest.approx(0.40 - stronghold / 1e6 - 700_000 / 1e6, abs=1e-6)
    conn.close()


def test_the_projection_and_windows_of_a_wrapped_system_use_the_decoded_progress(settings: Settings) -> None:
    conn = _prepare(settings)
    ctx = strategy._context(conn, RULES, _prefs(), NOW)
    system = ctx.systems[LHS]
    assert system.progress_status == PROGRESS_DECODED
    assert system.progress == pytest.approx(P0 - 44_413 / EXPLOITED, abs=1e-5)
    value = strategy.reading(ctx, system)
    assert (
        value is not None and value.current and value.margin == pytest.approx(60_587 - 105_000 + P0 * EXPLOITED, abs=5)
    )
    # la fenêtre de 24 h finit au dernier relevé (29/09 06:00) : elle part du 28 à 06:00, 42 h après le relevé du 26,
    # interpolée jusqu'à celui du 28 à 20:00, et dite estimée (le relevé d'avant, seul, y comptait tout le travail de
    # ces 42 h)
    assert value.window_undermining == pytest.approx(105_000 - (40_000 + 50_000 * 42 / 56))
    assert value.window_covered == pytest.approx(24.0)
    assert value.window_estimated
    assert value.projected == pytest.approx(value.margin - value.pace * value.hours_left)
    # les relevés du cycle portent la progression décodée
    series = ctx.series[LHS]
    assert [round(obs.progress, 4) if obs.progress is not None else None for obs in series] == [
        round(P0, 4),
        round(P0 - 10_000 / EXPLOITED, 4),
        round(P0 - 40_000 / EXPLOITED, 4),
        None,  # l'illisible
        round(P0 - 44_413 / EXPLOITED, 4),
    ]
    conn.close()


# --- la fiche : courbes, encadré, jauge -----------------------------------------------------------------------------


def test_the_sheet_tracks_reinforcement_real_undermining_erosion_and_progress(settings: Settings) -> None:
    conn = _prepare(settings)
    prefs = _prefs()
    view = strategy.build(conn, RULES, prefs, NOW)
    data = strategy.detail(conn, RULES, prefs, HOME, NOW, view=view)
    assert data is not None
    track = data["track"]
    assert track["side"] == "reinforcement" and track["defender"] == ALD
    assert (track["state"], track["upper_state"], track["lower_state"]) == ("Fortified", "Stronghold", "Exploited")
    current = track["cycles"][-1]
    assert current["cycle"] == CYCLE and current["start"] == iso_utc(START)
    # l'érosion du cycle est celle de l'écran Stratégie ; la sape réelle part de 0 au tick
    assert current["erosion"] == pytest.approx(data["reading"]["erosion"], abs=0.1)
    assert current["erosion"] == pytest.approx(EROSION, abs=1)
    first, last = current["points"]
    assert first["undermining"] == pytest.approx(0.0, abs=1) and first["counter"] == round(EROSION)
    assert last["undermining"] == pytest.approx(data["reading"]["undermining"])
    assert last["reinforcement"] == 5_000 and last["status"] == PROGRESS_DECODED
    assert last["progress"] == pytest.approx(data["progress"])
    # la jauge du jeu : départ avant l'érosion, érosion, sape réelle, renfort, position ; tout se tient
    gauge = track["gauge"]
    assert gauge["start"] == pytest.approx(0.45, abs=1e-4)
    assert gauge["start"] - gauge["erosion"] - gauge["undermining"] + gauge["reinforcement"] == pytest.approx(
        gauge["current"], abs=1e-6
    )
    assert gauge["current"] < 0 and gauge["lowest_written"] == pytest.approx(-CONTROL.lowest_written["Fortified"])
    assert gauge["bound"] is False
    # la projection est celle de la lecture de Stratégie, en fraction de la bande
    reading = data["reading"]
    assert track["projection"]["margin"] == pytest.approx(reading["projected"])
    assert track["projection"]["progress"] == pytest.approx(reading["projected"] / FORTIFIED)
    assert track["projection"]["tick_at"] == iso_utc(START + timedelta(days=7))
    # ton renfort : 2 600 mérites avant le relevé de 18:00 (≈ 1 000 points, 20 % du renfort relevé), puis 2 000 quand
    # Maison était sous son plancher : Emergency Defence, 4 mérites par point, comme la carte de défense (≈ 500 points)
    mine = track["mine"]
    assert mine["kind"] == "reinforcement" and mine["merits"] == 4_600
    urgent = _merits_cp(2_000, "reinforcement", emergency=True)
    assert urgent == pytest.approx(500) and RULES.merits_per_cp("reinforcement", emergency=True) == pytest.approx(4.0)
    assert mine["cp"] == pytest.approx(_merits_cp(2_600, "reinforcement") + urgent, abs=0.1)
    assert mine["pending_cp"] == pytest.approx(urgent, abs=0.1)
    assert mine["share"] == pytest.approx(_merits_cp(2_600, "reinforcement") / 5_000, abs=1e-3)
    assert mine["emergency_merits"] == 2_000 and mine["emergency_rate"] == pytest.approx(4.0)
    assert tracking.estimate_text(mine) == (
        "estimation : 2,6 mérites par point, 4,0 sous le plancher (Emergency Defence)"
    )
    assert current["mine"]["reinforcement"][0] == [iso_utc(START), 0.0, 0]
    assert current["mine"]["reinforcement"][-1][2] == 4_600
    # la carte de défense applique la même règle : Emergency Defence tant qu'il est sous son plancher
    card = french(next(card for card in data["cards"] if card["section"] == "defend_now"))
    assert "Emergency Defence" in " ".join(card["reasons"] + card["actions"])
    # la courbe de progression d'avant garde ses relevés, décodés
    assert [row["status"] for row in data["pp_series"]] == [PROGRESS_READ, PROGRESS_DECODED]
    assert data["pp_series"][-1]["progress"] == pytest.approx(gauge["current"])
    conn.close()


def test_missing_counter_keeps_the_date_of_the_last_personal_comparison(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        _system(
            conn,
            LHS,
            "Aster 42",
            10.0,
            state="Exploited",
            power=LYR,
            progress=0.2,
            reinforcement=70_000,
            undermining=None,
            at=_at(29, 11),
        )
        conn.commit()
        data = strategy.detail(conn, RULES, _prefs(), LHS, NOW)
        assert data["observed_at"] == _at(29, 11)
        assert data["reading"]["undermining"] is None
        mine = data["track"]["mine"]
        assert mine["observed_at"] == _at(29, 6)
        assert mine["system_cp"] == 105_000 and mine["pending_cp"] == LHS_LATER
        assert data["track"]["live"] is None
    finally:
        conn.close()


@pytest.mark.parametrize("counter,anchor", [(77_917, False), (77_917, True), (0, False)])
def test_closed_cycle_and_personal_share_require_a_basis_for_positive_undermining(
    settings: Settings, counter: int, anchor: bool
) -> None:
    conn = _prepare(settings)
    address = 204
    start = cycle_start(CYCLE - 1)
    first, last = start + timedelta(hours=1), start + timedelta(hours=26)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for at, r, u in ((first, 0, counter if anchor else None), (last, None, counter)):
            _obs(
                conn,
                address,
                iso_utc(at),
                state="Stronghold",
                power=LYR,
                progress=0.522083,
                reinforcement=r,
                undermining=u,
            )
        conn.commit()
        past = strategy._load_past(conn, CYCLE, CONTROL, address)[address][CYCLE - 1]
        cycles = tracking.load_cycles(conn, RULES, address, start, START)
        point = cycles[0].points[-1]
        assert point.counter == counter and point.at == last and point.reinforcement is None
        gains = tracking.merits_from([{"at": iso_utc(first), "kind": "undermining", "merits": 460}], RULES)
        share = tracking.system_share(RULES, cycles, gains, "undermining", start, START, closed=True)
        if counter and not anchor:
            assert past[1:] == (None, None, None)
            assert cycles[0].erosion is point.undermining is share.system_cp is share.observed_at is None
            assert share.unmeasured_cp == gains[0].cp
        else:
            assert past[2] == point.undermining == share.system_cp == pytest.approx(5_000 if anchor else 0, abs=1)
            assert share.observed_at == last
    finally:
        conn.close()


def test_partial_pairs_do_not_join_or_cross_the_tick(settings: Settings) -> None:
    conn = _prepare(settings)
    address = 203
    try:
        conn.execute("BEGIN IMMEDIATE")
        for day, hour, r, u in (
            (23, 8, 0, 100_000),
            (23, 10, None, 100_000),
            (23, 11, 0, None),
            (24, 8, 0, None),
            (24, 9, None, 0),
            (25, 9, 0, 100_000),
        ):
            _obs(
                conn,
                address,
                _at(day, hour),
                state="Stronghold",
                power=ALD,
                progress=0.2,
                reinforcement=r,
                undermining=u,
            )
        _system(
            conn,
            address,
            "Test",
            1.0,
            state="Stronghold",
            power=ALD,
            progress=0.2,
            reinforcement=0,
            undermining=100_000,
            at=_at(25, 9),
        )
        conn.commit()
        ctx = strategy._context(conn, RULES, replace(_prefs(), window_hours=24), START + timedelta(hours=26))
        system = ctx.systems[address]
        assert ctx.past[address][CYCLE - 1][1:3] == (0, None)
        data = strategy.detail(conn, RULES, ctx.prefs, address, ctx.now)
        past = next(section for section in data["document"].sections if section.key == "past_cycles")
        assert past.blocks[0][1].rows[0][2:] == ["?", "?", "0"]
        assert strategy._deficits(ctx, system) == (0, 0, 0)
        value = strategy.reading(ctx, system)
        assert value.window_estimated and value.window_covered == 24
        assert value.window_undermining == pytest.approx(value.undermining * 24 / 26)
        assert value.window_reinforcement == 0
    finally:
        conn.close()


def test_your_share_of_the_cycle_is_read_at_the_last_reading(settings: Settings) -> None:
    """Count each award separately and keep gains after the latest observation pending."""
    conn = _prepare(settings)
    prefs = _prefs()
    data = strategy.detail(conn, RULES, prefs, LHS, NOW)
    assert data is not None
    track = data["track"]
    assert track["side"] == "undermining" and track["defender"] == LYR
    assert (track["decoded"], track["unreadable"]) == (2, 1)
    assert [c["cycle"] for c in track["cycles"]] == [CYCLE - 1, CYCLE]
    # la fiche le dit : ce qui a été décodé, ce qui reste écarté
    assert dict(data["document"].facts)["Décodage"] == (
        "2 relevé(s) sous le plancher écrit(s) « enroulé(s) » par le jeu, décodé(s) et jugé(s) ;"
        " 1 relevé(s) illisible(s) écarté(s) (sur 14 jours)"
    )
    assert dict(data["document"].facts)["Marge"].startswith("−")  # la marge d'un système sous son plancher
    mine = track["mine"]
    assert LHS_COUNTED == 24_001 and LHS_LATER == 1_000  # 10 000 + 14 001 : la division d'un bloc donnait 24 002
    assert mine["status"] == tracking.STATUS_OK and mine["merits"] == 115_012
    assert mine["counted_cp"] == LHS_COUNTED and mine["system_cp"] == 105_000
    assert mine["pending_cp"] == LHS_LATER and mine["cp"] == LHS_COUNTED + LHS_LATER
    assert mine["share"] == pytest.approx(LHS_COUNTED / 105_000, abs=1e-6)
    assert mine["system_cp"] == data["reading"]["undermining"]  # le compteur de la lecture de Stratégie
    assert tracking.mine_text(mine) == _thin("≈ 25 001 pts de déstabilisation (115 012 mérites)")
    assert tracking.share_text(mine) == _thin(
        "23 % de la déstabilisation (≈ 24 001 / 105 000 pts) ; ≈ 1 000 pts de plus après le dernier relevé, pas encore comptés"
    )
    assert (
        tracking.estimate_text(mine)
        == "estimation : chaque gain ÷ 4,6 mérites par point, à l'entier inférieur (mesuré)"
    )
    # les mêmes points que la synthèse du cycle et que la colonne « ≈ PC » du Bilan : la règle de
    # `GameRules.control_points`, gain par gain
    assert sum(RULES.control_points(merits) or 0 for merits in (46_003, 64_409, 4_600)) == mine["cp"]
    recap = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(), period="tick", now=NOW)
    lhs = next(s for g in recap["groups"] for s in g["systems"] if s["address"] == LHS)
    assert lhs["cp"]["undermining"] == mine["cp"]
    # ta sape cumulée depuis le tick, un palier par gain, remise à zéro au tick
    steps = track["cycles"][-1]["mine"]["undermining"]
    assert [step[2] for step in steps] == [0, 46_003, 110_412, 115_012]
    assert track["cycles"][0]["mine"] == {}
    # repères BGS : ta mission pour la faction suivie ici, datée, et sa somme depuis le tick
    assert track["faction_actions"] == [
        {"at": _at(26, 15), "field": "influence_up", "amount": 2},
        {"at": _at(26, 15), "field": "missions", "amount": 1},
    ]
    assert track["faction_work"]["missions"] == 1 and track["faction_work"]["influence_up"] == 2
    assert tracking.FACTION_FIELDS == tuple(item.name for item in fields(contribution.FactionWork))
    conn.close()


def test_the_latest_state_joins_the_hourly_history_as_in_the_strategy_reading(settings: Settings) -> None:
    """L'historique ne garde qu'un échantillon par heure ; le dernier état du système, à 11:00, n'y est pas encore.
    La lecture de Stratégie le compte : la piste, ta part, le Bilan et l'encadré aussi, avec le même compteur."""
    conn = _prepare(settings)
    newer = _wrapped("Exploited", P0 + (60_000 - 110_000) / EXPLOITED)
    conn.execute(
        "UPDATE systems SET control_progress = ?, reinforcement = 60000, undermining = 110000, pp_observed_at = ?"
        " WHERE system_address = ?",
        (newer, _at(29, 11), LHS),
    )
    conn.commit()
    data = strategy.detail(conn, RULES, _prefs(), LHS, NOW)
    assert data is not None
    last = data["track"]["cycles"][-1]["points"][-1]
    assert last["at"] == _at(29, 11) and last["undermining"] == 110_000 and last["status"] == PROGRESS_DECODED
    mine = data["track"]["mine"]
    assert mine["system_cp"] == data["reading"]["undermining"] == 110_000
    assert mine["pending_cp"] == 0.0  # les 4 600 mérites de 10:00 sont avant ce relevé
    assert mine["counted_cp"] == LHS_COUNTED + LHS_LATER
    recap = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(), period="tick", now=NOW)
    lhs = next(s for g in recap["groups"] for s in g["systems"] if s["address"] == LHS)
    assert lhs["share"]["undermining"] == mine
    # la courbe de position aussi : elle finit sur la position de l'encadré, et la projection part de son bout
    rows = data["pp_series"]
    assert rows[-1]["at"] == _at(29, 11) and rows[-1]["progress"] == pytest.approx(data["progress"])
    projection = data["track"]["projection"]
    assert (projection["from_at"], projection["from_progress"]) == (rows[-1]["at"], pytest.approx(rows[-1]["progress"]))
    conn.close()


def test_the_counts_of_the_sheet_are_those_of_its_14_days(settings: Settings) -> None:
    """La piste remonte au tick d'avant les 14 jours (pour situer leur début) : un relevé enroulé d'avant ne se compte
    pas dans les 14 jours que la fiche annonce."""
    conn = _prepare(settings)
    conn.execute("BEGIN IMMEDIATE")
    _obs(conn, LHS, _at(12, 8), state="Exploited", power=LYR, progress=_wrapped("Exploited", -0.02),
         reinforcement=0, undermining=7_000)  # fmt: skip
    conn.execute("COMMIT")
    data = strategy.detail(conn, RULES, _prefs(), LHS, NOW)
    assert data is not None
    track = data["track"]
    assert track["since"] == iso_utc(NOW - timedelta(days=14))
    assert [c["cycle"] for c in track["cycles"]] == [CYCLE - 2, CYCLE - 1, CYCLE]  # la piste, depuis le 10/09
    assert track["cycles"][0]["decoded"] == 1 and track["decoded"] == 2  # les 14 jours, eux, n'en ont que deux
    assert all(row["at"] >= track["since"] for row in data["pp_series"])
    conn.close()


def test_a_share_beyond_100_percent_says_the_reading_is_older_than_your_actions(settings: Settings) -> None:
    conn = _prepare(settings)
    data = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(), period="tick", now=NOW)
    eager = next(s for g in data["groups"] for s in g["systems"] if s["address"] == EAGER)
    part = eager["share"]["undermining"]
    assert part["status"] == tracking.STATUS_OVER and part["share"] == pytest.approx(2.0, abs=1e-3)
    text = tracking.share_text(part)
    assert text.startswith(_thin("200 % de la déstabilisation (≈ 2 000 / 1 000 pts)"))
    assert "au-delà de 100 % : relevé EDDN plus ancien que tes actions" in text
    assert tracking.part_text(part).startswith("ta part : 200 % de la déstabilisation")
    # un compteur relevé à 0 que tes points dépassent : jamais « ? % »
    zero = {**part, "counted_cp": 500.0, "system_cp": 0.0, "pending_cp": 0.0, "status": tracking.STATUS_OVER}
    assert tracking.share_text(zero).startswith(
        _thin("> 100 % de la déstabilisation (≈ 500 / 0 pts) ; au-delà de 100 %")
    )
    conn.close()


def test_a_saboteur_alone_is_at_100_percent_without_a_warning() -> None:
    """Seul à déstabiliser un système, tes points gain par gain égalent son compteur au point près (Praea Euq EA-A d53,
    cycle 2959 : 5 896 pour 5 896) : 100 %, sans alerte ; la division d'un bloc donnait 5 899,8 et « au-delà ». Un
    compteur qui retarde vraiment sur tes actions (Col 999 Sector QQ-Q a0-01 à 14:48, rattrapé à 15:59) passe la
    marge et le dit."""
    start = START
    gains = [37, 41, 49, 33, 460]  # de petits gains : la partie entière de chacun compte
    counter = sum(int(merits // RULES.merits_per_control_point) for merits in gains)
    merits = tracking.merits_from(
        [
            {"at": iso_utc(start + timedelta(hours=1 + index)), "kind": "undermining", "merits": m}
            for index, m in enumerate(gains)
        ],
        RULES,
    )
    assert [merit.cp for merit in merits] == [8.0, 8.0, 10.0, 7.0, 100.0] and counter == 133
    cycle = tracking.Cycle(CYCLE, start, start + timedelta(days=7), "Exploited", LYR, EXPLOITED, 0.0)
    cycle.points = [
        tracking.Point(start + timedelta(hours=10), 0.0, counter, counter, 0.1, PROGRESS_READ, "Exploited", LYR)
    ]
    part = tracking.system_share(RULES, [cycle], merits, "undermining", start, start + timedelta(days=1)).as_dict()
    assert part["status"] == tracking.STATUS_OK and part["share"] == pytest.approx(1.0)
    assert tracking.share_text(part) == "100 % de la déstabilisation (≈ 133 / 133 pts)"
    # 460 mérites ÷ 4,6 en flottant valaient 100,00000000000001 : jamais « au-delà » pour un compteur de 100
    cycle.points = [
        tracking.Point(start + timedelta(hours=10), 0.0, 100.0, 100.0, 0.1, PROGRESS_READ, "Exploited", LYR)
    ]
    alone = tracking.system_share(RULES, [cycle], merits[-1:], "undermining", start, start + timedelta(days=1))
    assert alone.status == tracking.STATUS_OK and "au-delà" not in tracking.share_text(alone.as_dict())
    # dans la marge (le plus grand d'un point et de 0,5 % du compteur) : 100 %, jamais plus
    near = {**part, "counted_cp": 134.0, "share": 134 / 133}
    assert tracking.share_pct(134 / 133, tracking.STATUS_OK) == "100 %"
    # un vrai retard : au-delà de la marge, dit comme tel, et « > 100 % » quand l'arrondi dirait 100 %
    cycle.points = [tracking.Point(start + timedelta(hours=10), 0.0, 70.0, 70.0, 0.1, PROGRESS_READ, "Exploited", LYR)]
    late = tracking.system_share(RULES, [cycle], merits, "undermining", start, start + timedelta(days=1))
    assert late.status == tracking.STATUS_OVER and "relevé EDDN plus ancien" in tracking.share_text(late.as_dict())
    assert tracking.share_pct(1.004, tracking.STATUS_OVER) == "> 100 %" and near["status"] == tracking.STATUS_OK
    assert CONTROL.share_tolerance_cp == 1.0 and CONTROL.share_tolerance == pytest.approx(0.005)


def test_an_acquisition_is_a_race_by_power_with_your_share(settings: Settings) -> None:
    conn = _prepare(settings)
    data = strategy.detail(conn, RULES, _prefs(), ACQ, NOW)
    assert data is not None
    track = data["track"]
    assert track["side"] == "acquisition" and track["gauge"] is None
    threshold = CONTROL.acquisition_threshold
    assert [(r["power"], r["points"]) for r in track["race_now"]] == [
        (ALD, pytest.approx(0.10 * threshold)),
        (LYR, pytest.approx(0.05 * threshold)),
        ("Aisling Duval", pytest.approx(0.01 * threshold)),
    ]
    race = track["cycles"][-1]["race"]
    assert race[ALD] == [[_at(25, 12), 0.05 * threshold], [_at(28, 12), 0.10 * threshold]]
    assert track["thresholds"] == {"conflict": CONTROL.conflict_threshold, "acquisition": threshold}
    mine = track["mine"]
    assert mine["kind"] == "acquisition" and mine["cp"] == pytest.approx(_merits_cp(4_000, "acquisition"))
    assert mine["share"] == pytest.approx(_merits_cp(4_000, "acquisition") / (0.10 * threshold))
    assert tracking.share_text(mine) == _thin("8,3 % des points de ta puissance (≈ 1 000 / 12 000 pts)")
    conn.close()


def test_acquisition_uses_the_counter_of_the_power_that_earned_the_merits(settings: Settings) -> None:
    conn = _prepare(settings)
    try:
        cycles = tracking.load_cycles(conn, RULES, ACQ, START, NOW)
        gains = tracking.merits_from(
            [{"at": _at(25, 11), "kind": "acquisition", "merits": 4000, "power": ALD}], RULES, cycles
        )
        historical = tracking.system_share(RULES, cycles, gains, "acquisition", START, NOW, power=LYR)
        assert historical.power == ALD and historical.system_cp == pytest.approx(0.10 * CONTROL.acquisition_threshold)
        other = tracking.merits_from(
            [{"at": _at(25, 13), "kind": "acquisition", "merits": 400, "power": LYR}], RULES, cycles
        )
        mixed = tracking.system_share(RULES, cycles, gains + other, "acquisition", START, NOW, power=ALD)
        assert mixed.merits == 4400 and mixed.unmeasured_cp == mixed.cp
        assert mixed.system_cp is None and mixed.power is None
    finally:
        conn.close()


def test_two_acquisition_cycles_can_measure_different_beneficiaries() -> None:
    cycles, gains = [], []
    for index, power in enumerate((ALD, LYR), 1):
        tick = CYCLE + index - 1
        start = cycle_start(tick)
        seen = start + timedelta(hours=2)
        point = tracking.Point(
            seen, None, None, None, None, PROGRESS_MISSING, "Unoccupied", None, conflict={power: index * 1000.0}
        )
        cycles.append(tracking.Cycle(tick, start, cycle_start(tick + 1), "Unoccupied", None, None, 0, [point]))
        gains.append(tracking.Merit(start + timedelta(hours=1), "acquisition", index * 400, index * 100.0, power=power))
    share = tracking.system_share(RULES, cycles, gains, "acquisition", cycles[0].start, cycles[-1].tick, power=LYR)
    assert share.power is None and share.unmeasured_cp == 0
    assert share.counted_cp == 300 and share.system_cp == 3000


# --- tes parts ailleurs : Ici, le Bilan, Discord ----------------------------------------------------------------------


def test_the_report_gives_your_share_by_system_and_in_total(settings: Settings) -> None:
    conn = _prepare(settings)
    data = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(), period="tick", now=NOW)
    systems = {s["name"]: s for g in data["groups"] for s in g["systems"]}
    assert systems["Sans relevé"]["share"]["undermining"]["status"] == tracking.STATUS_UNMEASURED
    assert tracking.share_text(systems["Sans relevé"]["share"]["undermining"]) == (
        "déstabilisation du système non relevée sur la période"
    )
    assert systems["Maison"]["share"]["reinforcement"]["share"] == pytest.approx(
        _merits_cp(2_600, "reinforcement") / 5_000, abs=1e-3
    )
    # la colonne « ≈ PC » du Bilan : les mêmes points que ta part, Emergency Defence comprise
    maison = systems["Maison"]
    assert maison["cp"]["reinforcement"] == pytest.approx(maison["share"]["reinforcement"]["cp"], abs=0.1)
    assert maison["cp"]["reinforcement"] == pytest.approx(1_000 + 500, abs=0.1)
    # l'en-tête du Bilan : ta sape, et sa part de la sape relevée là où tu as sapé (Aster 42, Pressé) ; les 100 points
    # de « Sans relevé » sont dans le total, hors de la part, et le texte le dit
    total = data["totals"]["share"]["undermining"]
    counted = LHS_COUNTED + _merits_cp(9_200, "undermining")
    assert total["systems"] == 3 and total["measured"] == 2 and total["over"] == 1
    assert total["system_cp"] == pytest.approx(105_000 + 1_000)
    assert total["share"] == pytest.approx(counted / 106_000, abs=1e-6)
    assert total["unmeasured_cp"] == pytest.approx(_merits_cp(460, "undermining"), abs=0.1)
    assert data["totals"]["cp"]["undermining"] == total["cp"] == 27_101
    assert tracking.total_text(total) == _thin(
        "ta déstabilisation : ≈ 27 101 pts, 25 % de la déstabilisation relevée dans les systèmes où tu as déstabilisé ;"
        " dont ≈ 100 pts là où le compteur n'est pas relevé, hors de la part ;"
        " au-delà de 100 % dans 1 système(s) : relevé EDDN plus ancien que tes actions, ou ⌖ cible Powerplay d'Arissa"
        " Lavigny-Duval non relevée"
    )
    assert tracking.total_text(data["totals"]["share"]["reinforcement"]).startswith(
        _thin("ton renforcement : ≈ 1 500 pts, 20 % du renforcement relevé")
    )
    # l'écran Ici : la ligne du système où tu es porte la même part
    here = contribution.at_system(
        conn, RULES, power=ALD, faction=VALE, squad=(), address=LHS, period="tick", now=NOW, local=UTC
    )
    assert here["system"]["share"]["undermining"] == systems["Aster 42"]["share"]["undermining"]
    # le rapport Discord reprend les deux parts en tête, et la part de chaque système
    report = share.activity_report(data, signature="CMDR Test", now=NOW, lang=share.FRENCH)
    head = report["embeds"][0]["description"]
    assert "Tes parts, estimées d'après tes mérites :" in head
    assert (
        _thin(
            "\n• ta déstabilisation : ≈ 27 101 pts, 25 % de la déstabilisation relevée dans les systèmes où tu as déstabilisé ;"
        )
        in head
    )
    assert (
        _thin("\n• ton renforcement : ≈ 1 500 pts, 20 % du renforcement relevé dans les systèmes où tu as renforcé")
        in head
    )
    assert head.index("• ta déstabilisation") < head.index("• ton renforcement") < head.index("• ton acquisition")
    text = share.to_markdown(report, limit=None, lang=share.FRENCH)
    assert _thin("· ta part : 23 % de la déstabilisation (≈ 24 001 / 105 000 pts) ; ≈ 1 000 pts de plus") in text
    assert "· déstabilisation du système non relevée sur la période" in text  # jamais « ta part : » sans part
    assert "Secret" not in json.dumps(report, ensure_ascii=False)
    conn.close()


def test_a_share_whose_points_all_came_after_the_last_reading_waits_for_one(settings: Settings) -> None:
    conn = _prepare(settings)
    # la veille : rien à Aster 42 avant 06:00, et 4 600 mérites à 10:00, après le dernier relevé
    start, end = datetime(2026, 9, 29, 0, tzinfo=UTC), NOW
    data = contribution.summarize(conn, RULES, power=ALD, faction=VALE, squad=(), start=start, end=end)
    lhs = next(s for g in data["groups"] for s in g["systems"] if s["address"] == LHS)
    part = lhs["share"]["undermining"]
    assert part["status"] == tracking.STATUS_PENDING and part["share"] is None
    # la sape relevée de minuit à 06:00 : le compteur à minuit s'interpole entre le relevé de 21:00 (90 000) et celui
    # de 06:00 (105 000), plutôt que de prendre celui de 21:00 et ses trois heures de sape d'avant minuit
    assert part["system_cp"] == pytest.approx(105_000 - (90_000 + 15_000 * 3 / 9)) and part["estimated"]
    assert tracking.share_text(part) == "pas encore dans le relevé EDDN : tes points sont postérieurs au dernier relevé"
    assert tracking.total_text(data["totals"]["share"]["undermining"]) == _thin(
        "ta déstabilisation : ≈ 1 000 pts, pas encore dans les relevés EDDN"
    )
    # une période close : aucun relevé ne viendra plus, et le texte ne dit plus « pas encore »
    closed = contribution.summarize(conn, RULES, power=ALD, faction=VALE, squad=(), start=start, end=end, closed=True)
    lhs = next(s for g in closed["groups"] for s in g["systems"] if s["address"] == LHS)
    assert tracking.share_text(lhs["share"]["undermining"]) == (
        "aucun relevé EDDN après tes actions sur la période : ta part ne se lit pas"
    )
    assert tracking.total_text(closed["totals"]["share"]["undermining"]) == _thin(
        "ta déstabilisation : ≈ 1 000 pts, aucun relevé EDDN après tes actions"
    )
    # la veille entière, close elle aussi (« hier ») : ta part se lit, ce qui suit le dernier relevé « jamais compté »
    yesterday = contribution.load(
        conn, RULES, power=ALD, faction=VALE, squad=(), period="yesterday", now=NOW, local=UTC
    )
    lhs = next(s for g in yesterday["groups"] for s in g["systems"] if s["address"] == LHS)
    assert lhs["share"]["undermining"]["closed"] and "pas encore" not in tracking.share_text(
        lhs["share"]["undermining"]
    )
    # un début de période estimé se dit : les 24 h partent du 28/09 12:00, entre les relevés du 26 et du 28 à 20:00
    day = contribution.load(conn, RULES, power=ALD, faction=VALE, squad=(), period="24h", now=NOW, local=UTC)
    lhs = next(s for g in day["groups"] for s in g["systems"] if s["address"] == LHS)
    assert lhs["share"]["undermining"]["estimated"]
    assert "début de période estimé entre deux relevés" in tracking.share_text(lhs["share"]["undermining"])
    conn.close()


def test_counter_at_is_the_rule_of_the_strategy_windows() -> None:
    points = [
        tracking.Point(START + timedelta(hours=10), 100.0, 1_000.0, 1_000.0, 0.2, PROGRESS_READ, "Exploited", LYR),
        tracking.Point(START + timedelta(hours=20), 300.0, 5_000.0, 5_000.0, 0.2, PROGRESS_READ, "Exploited", LYR),
    ]
    read = lambda point: point.undermining  # noqa: E731
    # l'écart d'échantillonnage vient des règles (`sample_gap_minutes`) : une heure, l'échantillonnage de
    # l'historique
    gap = RULES.control.sample_gap
    assert gap == timedelta(minutes=60) and RULES.control.sample_gap_minutes == 60
    assert tracking.counter_at(points, START, START, read, gap=gap) == (0.0, False)
    assert tracking.counter_at(points, START + timedelta(hours=5), START, read, gap=gap) == (500.0, True)  # interpolée
    # moins d'une heure après un relevé (l'échantillonnage de l'historique) : ce relevé ; au-delà, interpolée jusqu'au
    # suivant, et dite estimée ; après le dernier, le dernier
    assert tracking.counter_at(points, START + timedelta(hours=10, minutes=30), START, read, gap=gap) == (
        1_000.0,
        False,
    )
    assert tracking.counter_at(points, START + timedelta(hours=15), START, read, gap=gap) == (3_000.0, True)
    assert tracking.counter_at(points, START + timedelta(hours=30), START, read, gap=gap) == (5_000.0, False)
    flat = [
        points[0],
        tracking.Point(START + timedelta(hours=20), 100.0, 1_000.0, 1_000.0, 0.2, PROGRESS_READ, "Exploited", LYR),
    ]
    assert tracking.counter_at(flat, START + timedelta(hours=15), START, read, gap=gap) == (
        1_000.0,
        False,
    )  # rien n'a bougé
    assert tracking.counter_at([], START + timedelta(hours=5), START, read, gap=gap) == (0.0, True)
    obs = [strategy.Obs(p.at, p.reinforcement or 0.0, p.undermining or 0.0) for p in points]
    assert strategy._value_at(obs, START + timedelta(hours=5), START, gap) == (500.0, 50.0, True)
    assert tracking._pct(0.00005) == "< 0,1 %" and tracking._pct(0.042) == "4,2 %" and tracking._pct(0.226) == "23 %"


def test_the_sheet_works_without_a_followed_faction_or_any_reading(settings: Settings) -> None:
    """Sans relevé du cycle : son dernier état connu (le 20/09, cycle précédent) reste dans la piste, rien ne se
    projette, ta déstabilisation du cycle est dite non mesurée."""
    conn = _prepare(settings)
    prefs = replace(_prefs(), faction=None)
    data = strategy.detail(conn, RULES, prefs, LOST, NOW)
    assert data is not None
    track = data["track"]
    assert [(c["cycle"], len(c["points"])) for c in track["cycles"]] == [(CYCLE - 1, 1)]
    assert track["gauge"] is None and track["projection"] is None
    assert track["mine"]["status"] == tracking.STATUS_UNMEASURED
    assert track["faction_actions"] == [] and track["faction_work"]["missions"] == 0
    conn.close()


# --- ce qui majore tes mérites sans majorer les points : l'escadron, la cible du jour (point 1, 29/09/2026) --------

TARGET, FOCUSED, KEEP = 201, 202, 203
ZT = "Zemina Torval"


def _squadron_journal() -> list[dict[str, Any]]:
    """A later settings entry applies the selected advantage from the observed membership date."""
    return [
        _ev(_at(24, 8), "Fileheader", part=1, language="French/FR", gameversion="4.4.1.1", build="r1"),
        _ev(_at(24, 8), "LoadGame", Commander="Secret", FID="F1", Ship="Python", Credits=1, Loan=0),
        _jump(_at(24, 9), "Cible", TARGET, ZT, "Fortified"),
        _merits(_at(24, 10), 46_000, 47_000),  # avant ton entrée : ÷ 4,6
        _ev(_at(24, 11), "JoinedSquadron", SquadronName="VALE SURVEY", SquadronID=7038),
        _merits(_at(24, 12), 50_600, 97_600),  # après : ÷ 5,06
        _jump(_at(25, 9), "Ciblée", FOCUSED, ZT, "Fortified"),
        _merits(_at(25, 10), 61_600, 159_200),  # la cible du jour, relevée : ÷ 6,16
        _jump(_at(25, 12), "Tenue", KEEP, "A. Lavigny-Duval", "Fortified"),
        *_paid(_at(25, 13), 2_860, 162_060),  # renfort : ÷ 2,6 × 1,1 (supposé)
        _ev(_at(25, 14), "Shutdown"),
    ]


def _squadron_week(settings: Settings, *, focused: bool = True) -> sqlite3.Connection:
    write_journal(settings.journal_dir, "Journal.2026-09-24T080000.01.log", _squadron_journal())
    assert run_backfill(settings) == 0
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DELETE FROM pp_observations")
    for address, name, x, at0, at1, gained in (
        (TARGET, "Cible", 60.0, _at(24, 9), _at(24, 13), 20_000),
        (FOCUSED, "Ciblée", 70.0, _at(25, 9), _at(25, 11), 10_000),
    ):
        start = 0.2 + gained / FORTIFIED  # sous 25 % de la bande au tick : aucune érosion
        _obs(conn, address, at0, state="Fortified", power=ZT, progress=start, reinforcement=0, undermining=0)
        _obs(conn, address, at1, state="Fortified", power=ZT, progress=0.2, reinforcement=0, undermining=gained)
        _system(conn, address, name, x, state="Fortified", power=ZT, progress=0.2, reinforcement=0,
                undermining=gained, at=at1)  # fmt: skip
    _obs(conn, KEEP, _at(25, 12), state="Fortified", power=ALD, progress=0.2, reinforcement=0, undermining=0)
    _obs(conn, KEEP, _at(25, 14), state="Fortified", power=ALD, progress=0.2 + 1_000 / FORTIFIED,
         reinforcement=1_000, undermining=0)  # fmt: skip
    _system(conn, KEEP, "Tenue", 80.0, state="Fortified", power=ALD, progress=0.2 + 1_000 / FORTIFIED,
            reinforcement=1_000, undermining=0, at=_at(25, 14))  # fmt: skip
    repo.set_squadron_state(conn, {"principal": "powerplay_merits", "changed_at": _at(24, 23)})
    if focused:
        repo.set_system_focus(conn, FOCUSED, "Ciblée", "2026-09-25", True, _at(25, 9))  # le jour de tes gains
    conn.execute("COMMIT")
    return conn


def test_the_squadron_and_the_day_target_raise_your_merits_not_the_points() -> None:
    """Le calcul vérifie que l'avantage d'escadron (+10 %)
    et la cible du jour (Focused Undermining, +25 % ajoutés au +15 % de la déstabilisation) majorent les mérites, pas les points ;
    la vulnérabilité ×1,5 majore les deux (4,6 dans les deux cas)."""
    assert RULES.merits_per_cp("undermining") == pytest.approx(4.6)
    assert RULES.merits_per_cp("undermining", squadron=0.10) == pytest.approx(5.06)
    assert RULES.merits_per_cp("undermining", squadron=0.10, focus=0.25) == pytest.approx(6.16)
    assert RULES.merits_per_cp("reinforcement", squadron=0.10) == pytest.approx(2.86)
    assert RULES.merits_per_cp("reinforcement", emergency=True, squadron=0.10) == pytest.approx(4.4)
    assert RULES.control_points(24_640, squadron=0.10, focus=0.25) == 4_000
    assert RULES.control_points(24_640) == 5_356 and RULES.control_points(24_640, squadron=0.10) == 4_869
    assert RULES.squadron["powerplay_merits"].control_points is False  # le fichier de règles le dit, sourcé
    assert RULES.focus_bonus(ALD, True) == pytest.approx(0.25) and RULES.focus_bonus(ALD, False) == 0.0
    # l'avantage vaut dès ton entrée relevée dans tes journaux, pas dès ta saisie ; jamais avant
    state = {"principal": "powerplay_merits", "joined_at": _at(24, 11), "changed_at": _at(24, 23)}
    assert RULES.squadron_bonus(state, _at(24, 12)) == pytest.approx(0.10)
    assert RULES.squadron_bonus(state, _at(24, 10)) == 0.0
    assert RULES.squadron_bonus({**state, "joined_at": ""}, _at(24, 12)) == 0.0  # sans entrée : la saisie
    assert RULES.squadron_bonus({**state, "principal": "mining"}, _at(24, 12)) == 0.0  # un avantage sans effet


def test_your_points_leave_out_the_squadron_and_the_recorded_day_target(settings: Settings) -> None:
    """Seul à déstabiliser, tes points égalent les compteurs au point près une fois l'avantage d'escadron retiré depuis ton
    entrée (Cible : 10 000 + 10 000 pour 20 000) et la cible du jour relevée (Ciblée : 10 000 pour 10 000) ; ÷ 4,6
    partout, la règle d'avant, ta part passait 100 % (21 000 pour 20 000). Le Bilan, la fiche du système, l'écran Ici,
    le rapport Discord et les cartes disent les mêmes points."""
    from emerit.app import views

    conn = _squadron_week(settings)
    assert repo.squadron_state(conn)["joined_at"] == _at(24, 11)  # relevé dans tes journaux
    data = contribution.load(conn, RULES, power=ALD, faction=None, squad=(), period="tick", now=NOW)
    systems = {s["name"]: s for g in data["groups"] for s in g["systems"]}
    target = systems["Cible"]["share"]["undermining"]
    assert systems["Cible"]["cp"]["undermining"] == target["cp"] == 20_000
    assert _merits_cp(46_000, "undermining") + _merits_cp(50_600, "undermining") == 21_000  # la règle d'avant
    assert target["status"] == tracking.STATUS_OK and target["share"] == pytest.approx(1.0)
    assert tracking.estimate_text(target) == (
        "estimation : chaque gain ÷ 4,6 mérites par point, à l'entier inférieur (mesuré) ; ÷ 5,06 pour tes gains des"
        " périodes où ton escadron avait l'avantage de mérites (il majore tes mérites, pas les points ; mesuré)"
    )
    focused = systems["Ciblée"]["share"]["undermining"]
    assert focused["cp"] == 10_000 and focused["status"] == tracking.STATUS_OK
    assert "÷ 6,16 dans la ⌖ cible Powerplay d'Arissa Lavigny-Duval que tu as relevée" in tracking.estimate_text(
        focused
    )
    keep = systems["Tenue"]["share"]["reinforcement"]
    assert keep["cp"] == pytest.approx(1_000, abs=0.1) and keep["status"] == tracking.STATUS_OK
    assert tracking.estimate_text(keep) == (
        "estimation : 2,6 mérites par point ; × 1,1 pour tes gains des périodes où ton escadron avait l'avantage de"
        " mérites (supposé : il majore tes mérites, pas les points)"
    )
    # la fiche du système, l'écran Ici (« Ton bilan ici », la ligne « Cycle »), Discord : les mêmes points
    detail = strategy.detail(conn, RULES, _prefs(), TARGET, NOW)
    assert detail is not None and detail["track"]["mine"]["cp"] == 20_000
    assert detail["track"]["applied_rates"]["undermining"] == [pytest.approx(4.6), pytest.approx(5.06)]
    here = contribution.at_system(
        conn, RULES, power=ALD, faction=None, squad=(), address=TARGET, period="tick", now=NOW, local=UTC
    )
    assert here["system"]["cp"]["undermining"] == 20_000
    assert views.cycle_view(conn, NOW, RULES, ALD)["control_points"] == 30_000  # la sape seule, gain par gain
    report = share.to_markdown(
        share.activity_report(data, signature="CMDR Test", now=NOW, lang=share.FRENCH), limit=None, lang=share.FRENCH
    )
    assert _thin("déstabilisation 96 600 (≈ 20 000 pts)") in report
    # les cartes chiffrent l'effort en mérites à ton taux d'aujourd'hui, celui auquel la fiche reconvertit tes mérites
    ctx = strategy._context(conn, RULES, _prefs(), NOW)
    assert ctx.merit_rate(ctx.systems[TARGET], "undermining") == pytest.approx(5.06)
    # la cible du 25/09 ne l'est plus forcément aujourd'hui (le 29/09) : le taux d'aujourd'hui est celui du jour relevé
    assert ctx.merit_rate(ctx.systems[FOCUSED], "undermining") == pytest.approx(5.06)
    assert ctx.merit_rate(ctx.systems[KEEP], "reinforcement", emergency=True) == pytest.approx(4.4)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_system_focus(conn, FOCUSED, "Ciblée", RULES.focus.day(NOW), True, iso_utc(NOW))
    conn.execute("COMMIT")
    today = strategy._context(conn, RULES, _prefs(), NOW)
    assert today.merit_rate(today.systems[FOCUSED], "undermining") == pytest.approx(6.16)
    conn.close()


def test_a_share_still_beyond_100_percent_names_the_day_target_you_did_not_record(settings: Settings) -> None:
    """An excess share can suggest an unrecorded targeted day and states the strength of its evidence."""
    conn = _squadron_week(settings, focused=False)
    data = contribution.load(conn, RULES, power=ALD, faction=None, squad=(), period="tick", now=NOW)
    part = next(s for g in data["groups"] for s in g["systems"] if s["name"] == "Ciblée")["share"]["undermining"]
    assert part["cp"] == RULES.control_points(61_600, squadron=0.10) == 12_173
    assert part["status"] == tracking.STATUS_OVER
    # les compteurs la suggèrent (10 000 points pour 10 000 prévus ÷ 6,16, un seul intervalle : preuve probable) : le
    # texte nomme le jour, à confirmer, sans l'affirmer
    assert part["focus_proposed"] == ["2026-09-25"] and part["focus_probable"] == ["2026-09-25"]
    assert tracking.share_text(part) == _thin(
        "122 % de la déstabilisation (≈ 12 173 / 10 000 pts) ; au-delà de 100 % : ⌖ cible Powerplay d'Arissa Lavigny-Duval"
        " peut-être non relevée le 25/09, que les compteurs suggèrent (preuve probable ; son bonus majore tes mérites,"
        " pas les points)"
    )
    # une preuve forte (plusieurs intervalles exacts) s'affirme
    assert tracking.share_text({**part, "focus_probable": []}) == _thin(
        "122 % de la déstabilisation (≈ 12 173 / 10 000 pts) ; au-delà de 100 % : ⌖ cible Powerplay d'Arissa Lavigny-Duval non"
        " relevée le 25/09, que les compteurs montrent (son bonus majore tes mérites, pas les points)"
    )
    # sans proposition (refusée), les deux causes possibles, jamais « un bonus » sans le nommer
    assert tracking.share_text({**part, "focus_proposed": []}) == _thin(
        "122 % de la déstabilisation (≈ 12 173 / 10 000 pts) ; au-delà de 100 % : relevé EDDN plus ancien que tes actions, ou"
        " ⌖ cible Powerplay d'Arissa Lavigny-Duval que tu n'as pas relevée (son bonus majore tes mérites, pas les"
        " points)"
    )
    total = data["totals"]["share"]["undermining"]
    assert tracking.total_text(total).endswith(
        "au-delà de 100 % dans 1 système(s) : relevé EDDN plus ancien que tes actions, ou ⌖ cible Powerplay d'Arissa"
        " Lavigny-Duval non relevée"
    )
    # relevée pour tous tes gains, seule reste la cause du relevé en retard
    assert (
        tracking.over_text({**part, "focus_all": True, "focus_proposed": []})
        == "au-delà de 100 % : relevé EDDN plus ancien que tes actions"
    )
    conn.close()


def test_the_recap_tile_and_head_say_the_same_points() -> None:
    """2 278 mérites de renforcement après ton entrée dans l'escadron : 796,503 points. Arrondis au dixième dans la part
    (796,5) puis au pair à l'affichage, l'en-tête du Bilan disait « ≈ 796 pts » quand la tuile, partie des mêmes points,
    disait « ≈ 797 pts » (Lumen Vale, 25/09/2026)."""
    cp = 2_278 / RULES.merits_per_cp("reinforcement", squadron=0.10)
    part = tracking.Share(
        kind="reinforcement", merits=2_278, cp=cp, counted_cp=cp, system_cp=400_000.0, rate=2.6
    ).as_dict()
    total = tracking.combine([part], "reinforcement")
    assert tracking.mine_text(part).startswith("≈ 797 pts de renforcement")
    assert tracking.total_text(total).startswith("ton renforcement : ≈ 797 pts")
    assert share.merits_line({"reinforcement": 2_278}, {"reinforcement": cp}, share.FRENCH).endswith("(≈ 797 pts)")
