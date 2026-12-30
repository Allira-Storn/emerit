# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Onglet Stratégie (décision D150) : où défendre, où attaquer, où pousser la faction suivie, et pourquoi.

Un petit univers synthétique : des systèmes d'Arissa (dont un sous son plancher, un attaqué, un seul soutien d'un
Exploité), des systèmes adverses (une acquisition neuve à 200 points de marge, un Défendu à carrier), une course
d'acquisition, et les systèmes de M.A. Faction Corp. (contrôle menacé, guerre perdue, retraite, contrôle à portée).
"""

from __future__ import annotations

import bz2
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from emerit import history, i18n, market_selection, share, sheet, strategy, terms
from emerit.bgs import faction_key, jurisdiction_warning, same_faction
from emerit.candidates import carrier_pays_text, squadron_effects
from emerit.cli import cmd_strategy
from emerit.collector import prepare_database
from emerit.config import Settings
from emerit.msg import FRENCH, say
from emerit.powerplay import cycle_id, cycle_start, iso_utc
from emerit.rules import load_rules, parse_rules
from emerit.storage import db, repo
from tests.strategy_text import french

RULES = load_rules()
ALD = "Arissa Lavigny-Duval"
ARCHER = "Jerome Archer"
VALE = "M.A. Faction Corp."
NOW = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)  # un mardi : tick le jeudi 1er octobre à 07:00, dans 43 h
CYCLE = cycle_id(NOW)
START = cycle_start(CYCLE)
# A sample address above the 32-bit range used by Qt item data.
BASE = 9_000_000_000
HOME, FRAGILE, BELOW, LEAF, TARGET, FORTRESS, RACE, WARZONE, TINY, FAR, CAPITAL = (BASE + i for i in range(11))


def _at(hours_ago: float) -> str:
    return iso_utc(NOW - timedelta(hours=hours_ago))


def _system(
    conn: sqlite3.Connection,
    address: int,
    name: str,
    x: float,
    *,
    power: str | None = None,
    state: str | None = None,
    progress: float | None = None,
    reinforcement: int = 0,
    undermining: int = 0,
    observed: str | None = None,
    since: str | None = None,
    conflict: list[dict[str, Any]] | None = None,
    faction: str | None = None,
    government: str | None = "Corporate",
) -> None:
    repo.upsert_system(conn, address, name, x, 0.0, 0.0, "2026-09-20T00:00:00Z", 1_000_000)
    at = observed or _at(1)
    conn.execute(
        "UPDATE systems SET controlling_power = ?, powerplay_state = ?, control_progress = ?, reinforcement = ?,"
        " undermining = ?, pp_observed_at = ?, cycle_id = ?, pp_state_since = ?, conflict_progress = ?,"
        " controlling_faction = ?, government = ?, powers = ? WHERE system_address = ?",
        (
            power,
            state,
            progress,
            reinforcement,
            undermining,
            at,
            cycle_id(datetime.fromisoformat(at.replace("Z", "+00:00"))),
            since or "2026-08-01T00:00:00Z",
            json.dumps(conflict) if conflict else None,
            faction,
            government,
            json.dumps([power] if power else []),
            address,
        ),
    )


def _sample(conn: sqlite3.Connection, address: int, at: str, reinforcement: int, undermining: int) -> None:
    conn.execute(
        "INSERT INTO pp_observations (system_address, observed_at, source, event, controlling_power, powerplay_state,"
        " control_progress, reinforcement, undermining, cycle_id, change_kind)"
        " VALUES (?, ?, 'eddn', 'FSDJump', NULL, NULL, NULL, ?, ?, ?, 'sample')",
        (address, at, reinforcement, undermining, cycle_id(datetime.fromisoformat(at.replace("Z", "+00:00")))),
    )


# allégeance et gouvernement, tels que le jeu les écrit pour chaque faction d'un saut
DETAILS = {
    VALE: ("Independent", "Corporate"),
    "Rivale": ("Empire", "Patronage"),
    "Tierce": ("Federation", "Democracy"),
    "Autre": ("Empire", "Corporate"),
    "Pirates": ("Independent", "Anarchy"),
}


def _factions(conn: sqlite3.Connection, address: int, rows: list[tuple[str, float, list[str]]]) -> None:
    repo.set_system_factions(
        conn,
        address,
        [
            {
                "name": name,
                "influence": influence,
                "state": (states or ["None"])[0],
                "active": states,
                "allegiance": DETAILS[name][0],
                "government": DETAILS[name][1],
            }
            for name, influence, states in rows
        ],
        _at(2),
        "eddn",
    )


def _universe(settings: Settings) -> sqlite3.Connection:
    prepare_database(settings)
    conn = db.connect(settings.db_path)
    conn.execute("BEGIN")
    # chez Arissa : un Bastion solide qui soutient tout à 30 al, un Exploité attaqué, un Fortifié sous son plancher au
    # loin, seul soutien d'un Exploité voisin, et la capitale (ni renforcée ni sapée)
    _system(conn, HOME, "Maison", 0.0, power=ALD, state="Stronghold", progress=0.5, faction=VALE)
    _system(
        conn, FRAGILE, "Fragile", 10.0, power=ALD, state="Exploited", progress=0.02, undermining=5800, faction="Autre"
    )
    # la fenêtre de 24 h finit au dernier relevé (il y a une heure) : elle part du relevé d'il y a 25 h
    _sample(conn, FRAGILE, _at(25), 0, 1000)
    _sample(conn, FRAGILE, _at(1), 0, 5800)
    _system(conn, BELOW, "Sous-Plancher", 100.0, power=ALD, state="Fortified", progress=-0.01, undermining=12_000)
    _sample(conn, BELOW, _at(30), 0, 12_000)  # sapé avant la fenêtre, plus rien depuis
    _system(conn, LEAF, "Feuille", 110.0, power=ALD, state="Exploited", progress=0.4)
    _system(conn, CAPITAL, "Kamadhenu", -200.0, power=ALD, state="Stronghold", progress=-0.5)
    # en face : une acquisition neuve de Jerome Archer à 200 points de marge, à portée du Bastion ; un Bastion à carrier
    _system(conn, TARGET, "Cible", 25.0, power=ARCHER, state="Exploited", progress=0.0006, since=_at(30))
    _system(conn, FORTRESS, "Forteresse", 40.0, power=ARCHER, state="Stronghold", progress=0.001)
    conn.execute(
        "INSERT INTO stations (market_id, system_address, star_system, station_name, is_carrier,"
        " is_stronghold_carrier, first_seen_at, last_seen_at, last_source)"
        " VALUES (77, ?, 'Forteresse', 'X9Z-99Z', 1, 1, ?, ?, 'eddn')",
        (FORTRESS, _at(48), _at(48)),
    )
    # une course d'acquisition : Arissa a franchi le seuil, Aisling Duval suit de près
    _system(
        conn,
        RACE,
        "Course",
        15.0,
        conflict=[
            {"Power": ALD, "ConflictProgress": 1.10},
            {"Power": "Aisling Duval", "ConflictProgress": 0.95},
        ],
    )
    # M.A. Faction Corp. : contrôle menacé chez Arissa, deuxième à portée du contrôle à Fragile, guerre perdue, retraite
    _factions(conn, HOME, [(VALE, 0.40, ["Expansion"]), ("Rivale", 0.37, []), ("Tierce", 0.23, [])])
    _factions(conn, FRAGILE, [("Autre", 0.40, []), (VALE, 0.33, []), ("Tierce", 0.27, [])])
    _system(conn, WARZONE, "Front", 50.0, faction="Pirates", government="Anarchy")
    _factions(conn, WARZONE, [("Pirates", 0.45, ["War"]), (VALE, 0.44, ["War"]), ("Tierce", 0.11, [])])
    _system(conn, TINY, "Minuscule", 60.0, faction="Tierce")
    _factions(conn, TINY, [("Tierce", 0.60, []), ("Rivale", 0.38, []), (VALE, 0.02, [])])
    _system(conn, FAR, "Lointain", 400.0, power=ALD, state="Exploited", progress=0.001)
    repo.set_squadron_state(conn, {"faction": "MA Faction Corp"})  # saisi sans la ponctuation du jeu
    conn.execute("COMMIT")
    return conn


def _history(conn: sqlite3.Connection) -> None:
    """Trois ticks à Maison : M.A. Faction perd 5 points, toutes les autres montent au prorata ; un conflit perdu au Front."""
    history.track(conn, ALD, Settings(journal_dir=Path("."), data_dir=Path("."), power=ALD), RULES, NOW)
    conn.execute("BEGIN")
    for hours, vale, rival, third in ((50, 0.45, 0.34, 0.21), (26, 0.43, 0.35, 0.22), (2, 0.40, 0.37, 0.23)):
        repo.record_faction_history(
            conn,
            HOME,
            [
                {"name": VALE, "influence": vale, "state": "Expansion", "active": ["Expansion"]},
                {"name": "Rivale", "influence": rival, "state": "None", "active": []},
                {"name": "Tierce", "influence": third, "state": "None", "active": []},
            ],
            VALE,
            [],
            _at(hours),
            "eddn",
            True,
        )
    repo.record_faction_history(
        conn,
        WARZONE,
        [{"name": VALE, "influence": 0.44, "state": "War", "active": ["War"]}],
        "Pirates",
        [
            {
                "war_type": "war",
                "status": "active",
                "faction1": VALE,
                "stake1": "Port M.A.",
                "won_days1": 1,
                "faction2": "Pirates",
                "stake2": "Nid",
                "won_days2": 3,
            }
        ],
        _at(3),
        "eddn",
        True,
    )
    conn.execute("COMMIT")


def _prefs(conn: sqlite3.Connection, **changes: Any) -> strategy.Prefs:
    prefs = strategy.load_prefs(conn, RULES, ALD, None)
    return replace(prefs, reference=(0.0, 0.0, 0.0), reference_name="Maison", **changes)


def _cards(view: dict[str, Any], section: str) -> dict[str, dict[str, Any]]:
    for entry in view["sections"]:
        if entry["key"] == section:
            return {card["name"]: card for card in entry["cards"]}
    return {}


def test_targets_keep_observations_and_faction_work_without_a_power(settings: Settings) -> None:
    conn = _universe(settings)
    try:
        _history(conn)
        unknown = 9_000_001
        targets = frozenset({FRAGILE, TARGET, RACE, unknown})
        for address in targets:
            repo.set_strategy_target(conn, "squad", str(address), str(address), _at(1), system_address=address)
        prefs = _prefs(conn, power="", target_systems=targets, squad_systems=targets)
        board = strategy.build(conn, RULES, prefs, NOW, report_targets=sorted(targets))
        assert {row["address"] for row in board["targets"]} == targets
        assert {card["address"] for card in board["report_targets"]} == targets
        assert not next(card for card in board["report_targets"] if card["address"] == unknown)["badges"]
        assert all(card["section"] == "targets" and not card["actions"] for card in board["report_targets"])
        assert all(not _cards(board, key) for key in ("attack_now", "defend_now", "attack_later", "verify_now"))
        assert "Fragile" in _cards(board, "faction_later")
        detail = strategy.detail(conn, RULES, prefs, FRAGILE, NOW, view=board)
        assert detail["reading"] and detail["target"] == "squad" and detail["track"]["side"] is None
        assert [card["section"] for card in detail["cards"]] == ["faction_later"]
        race = strategy.detail(conn, RULES, prefs, RACE, NOW, view=board)
        assert race["conflict_progress"] and not race["hq"] and race["track"]["side"] is None
        assert _cards(strategy.build(conn, RULES, _prefs(conn, target_systems=targets), NOW), "attack_now")
    finally:
        conn.close()


def test_the_faction_typed_for_the_squadron_is_found_despite_punctuation(settings: Settings) -> None:
    conn = _universe(settings)
    assert faction_key("M.A. Faction Corp.") == faction_key("MA Faction Corp") == "mafactioncorp"
    assert same_faction("MA Faction Corp", VALE) and not same_faction("", "")
    assert strategy.followed_faction(conn) == ("MA Faction Corp", VALE)
    assert strategy.resolve_faction(conn, "inconnue") is None
    # l'avantage de faction de l'escadron vaut désormais dans les systèmes de M.A. Faction Corp. (il ne jouait nulle part)
    state = {"faction": "MA Faction Corp", "faction_advantage": "powerplay_merits"}
    assert squadron_effects(state, RULES, system_faction=VALE).merits > 0
    assert squadron_effects(state, RULES, system_faction="Autre").merits == 0
    conn.close()


def test_faction_lookup_only_normalizes_unindexed_rows_and_prefers_the_current_exact_spelling(
    conn, settings, monkeypatch
):
    from emerit.app.engine import AppEngine

    engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    for address, name in enumerate(("X.Y.", "X.Y.", "X-Y", "Other"), start=1):
        repo.set_system_factions(conn, address, [{"name": name}], "2026-01-02", "synthetic")
    queried = []

    def counted(name):
        queried.append(name)
        return faction_key(name)

    monkeypatch.setattr(strategy, "faction_key", counted)
    assert engine._resolve_faction(conn, "xy") == "X.Y."
    assert queried == ["xy"]
    conn.executemany(
        "INSERT INTO system_factions(system_address,faction,observed_at) VALUES(?, 'X-Y', '2026-01-02')", [(5,), (6,)]
    )
    queried.clear()
    assert engine._resolve_faction(conn, "xy") == "X-Y"
    assert queried == ["xy", "X-Y", "X-Y"]
    repo.set_system_factions(conn, 7, [{"name": "xy"}], "2026-01-03", "synthetic")
    repo.set_system_factions(conn, 7, [{"name": "Replacement"}], "2026-01-01", "synthetic")
    assert engine._resolve_faction(conn, "xy") == "xy"
    repo.set_system_factions(conn, 7, [{"name": "Replacement"}], "2026-01-04", "synthetic")
    assert engine._resolve_faction(conn, "xy") == "X-Y"


def test_the_reading_measures_the_window_and_projects_to_the_tick(settings: Settings) -> None:
    conn = _universe(settings)
    ctx = strategy._context(conn, RULES, _prefs(conn), NOW)
    value = strategy.reading(ctx, ctx.systems[FRAGILE])
    assert value is not None and value.current
    assert value.margin == pytest.approx(0.02 * 350_000)  # progression × bande
    assert value.window_undermining == 4800 and value.window_reinforcement == 0
    assert value.window_covered == pytest.approx(24.0) and not value.window_estimated
    assert value.pace == pytest.approx(4800 / 24)
    assert value.until_floor == pytest.approx(7000 / (4800 / 24))  # 35 h : avant le tick, dans les 48 h
    assert value.hours_left == pytest.approx(44.0)
    assert value.projected == pytest.approx(7000 - 4800 / 24 * 44)
    # une progression aberrante (Wregoe DJ-X c28-45 : 6 607) n'est pas jugée
    ctx.systems[FRAGILE].progress = 6607.0
    assert strategy.reading(ctx, ctx.systems[FRAGILE]) is None
    conn.close()


def test_a_pace_does_not_move_without_a_new_reading(settings: Settings) -> None:
    """La fenêtre finit au dernier relevé : rejouée à des « maintenant » successifs sans relevé nouveau, la même série
    garde sa déstabilisation, son renforcement, son rythme et sa projection au tick ; seule l'échéance, comptée d'ici, approche. Une
    fenêtre qui finissait à maintenant perdait ses premières heures et divisait le reste par une couverture de plus en
    plus courte : Crucis Sector FW-W b1-7 passait de 223 à 535 pts/h en huit heures sans relevé (29/09/2026)."""
    conn = _universe(settings)
    # toute la sape arrive dans les douze dernières heures avant le relevé : la fenêtre glissante la voyait accélérer
    conn.execute("BEGIN")
    _sample(conn, FRAGILE, _at(13), 0, 1000)
    conn.execute("COMMIT")
    prefs = _prefs(conn)
    seen = []
    for hours in (0, 2, 4, 8, 20):
        ctx = strategy._context(conn, RULES, prefs, NOW + timedelta(hours=hours))
        value = strategy.reading(ctx, ctx.systems[FRAGILE])
        assert value is not None and value.current and value.age_hours == pytest.approx(1 + hours)
        seen.append(
            (
                value.window_undermining,
                value.window_reinforcement,
                value.window_covered,
                value.window_estimated,
                value.pace,
                value.pace_source,
                value.projected,
                value.until_floor,
            )
        )
        # l'épuisement de la marge part de l'heure du relevé : d'ici, il approche d'autant d'heures
        assert strategy._until_floor_now(value) == pytest.approx(7000 / 200 - 1 - hours)
    assert all(entry == seen[0] for entry in seen)
    assert seen[0][:6] == (4800, 0, pytest.approx(24.0), False, pytest.approx(200.0), "24 h")
    # la carte garde son rythme ; seule l'échéance avance
    early = str(_cards(strategy.build(conn, RULES, prefs, NOW), "defend_now")["Fragile"]["headline"])
    later = str(
        _cards(strategy.build(conn, RULES, prefs, NOW + timedelta(hours=8)), "defend_now")["Fragile"]["headline"]
    )
    assert early == "tombe dans 34 h au rythme des 24 h (déstabilisation nette 200 pts/h)"
    assert later == "tombe dans 26 h au rythme des 24 h (déstabilisation nette 200 pts/h)"
    conn.close()


def test_the_dashboard_says_where_to_defend_and_where_to_attack(settings: Settings) -> None:
    conn = _universe(settings)
    view = strategy.build(conn, RULES, _prefs(conn), NOW)
    defend = french(_cards(view, "defend_now"))
    # 35 h de marge au rythme de la fenêtre, comptées depuis le relevé d'il y a une heure : 34 h d'ici, et le tick
    # dans 43 h, deux durées qui partent du même moment
    fragile = defend["Fragile"]
    assert fragile["severity"] == "critique" and fragile["headline"].startswith("tombe dans 34 h")
    assert any("la marge s'épuise dans 34 h, avant le tick (dans 43 h)" in reason for reason in fragile["reasons"])
    below = defend["Sous-Plancher"]
    assert below["severity"] == "critique" and "descend en Consolidé" not in below["headline"]
    assert below["headline"] == "sous son plancher : descend en Exploité au tick"
    assert any("Feuille" in reason for reason in below["reasons"])  # seul soutien de l'Exploité voisin
    assert any("Emergency Defence" in reason for reason in below["reasons"])
    # un jour et demi plus tard, son relevé est vieux : « à confirmer sur place », le mot du glossaire, et non le nom
    # d'une autre section (« À vérifier sur place »)
    later = french(_cards(strategy.build(conn, RULES, _prefs(conn), NOW + timedelta(hours=30)), "defend_now"))
    stale = [r for r in later["Sous-Plancher"]["reasons"] if r.startswith("Relevé vieux de")]
    assert stale and stale[0].endswith(" : à confirmer sur place.")
    assert ["Renforcement utile", "6 500 pts ≈ 26 000 mérites"] in below["metrics"]  # 4 mérites/pt sous le plancher
    assert "Kamadhenu" not in defend and "Maison" not in defend  # capitale immunisée, Bastion solide
    attack = french(_cards(view, "attack_now"))
    target = attack["Cible"]
    assert target["headline"] == "tombe au tick pour ≈ 211 pts de déstabilisation nette"
    assert ["À déstabiliser", "211 pts nets ≈ 971 mérites"] in target["metrics"]
    assert any("reprise possible" in reason for reason in target["reasons"])
    assert any("Commettre des crimes" in reason for reason in target["reasons"])  # vulnérabilités de Jerome Archer
    assert "Forteresse" not in attack  # un carrier forteresse annule presque toute la sape
    race = french(_cards(view, "acquire_now")["Course"])
    assert race["severity"] == "élevée" and race["headline"] == "acquis au tick si l'avance tient (+18 000 pts)"
    summary = view["power_summary"]
    # la capitale compte parmi les systèmes, sans être jugée : ni sous le plancher ni en chute (décision 5)
    assert summary["below_floor"] == 1 and summary["systems"] == 6
    assert (summary["defend"], summary["verify"]) == (len(defend), 0) == (2, 0)
    assert view["cycle"]["hours_to_tick"] == pytest.approx(43.0)
    # rayon d'action : le lointain disparaît, sauf épinglé
    near = strategy.build(conn, RULES, _prefs(conn, radius_ly=200.0), NOW)
    assert "Lointain" not in _cards(near, "defend_later")
    pinned = strategy.build(conn, RULES, _prefs(conn, radius_ly=200.0, target_systems=frozenset({FAR})), NOW)
    assert _cards(pinned, "defend_later")["Lointain"]["pinned"]
    # puissances ciblées : les autres sortent des listes d'attaque
    other = strategy.build(conn, RULES, _prefs(conn, target_powers=frozenset({"Yuri Grom"})), NOW)
    assert "Cible" not in _cards(other, "attack_now")
    conn.close()


def test_a_pinned_fortress_card_cites_only_what_its_carrier_lets_pay(settings: Settings) -> None:
    """I3 : sur la carte d'une cible épinglée qui a un carrier forteresse, la raison vient du catalogue (ce qui y
    résiste et déstabilise cette puissance) et la consigne ne cite aucune activité que le carrier annule, pas plus que
    l'effort ne se chiffre sur elles."""
    conn = _universe(settings)
    view = strategy.build(conn, RULES, _prefs(conn, target_systems=frozenset({FORTRESS})), NOW)
    card = french(next(c for entry in view["sections"] for c in entry["cards"] if c["name"] == "Forteresse"))
    assert card["section"] in ("attack_now", "attack_later")
    assert (
        f"Porte-vaisseaux de forteresse de {ARCHER} connu : {carrier_pays_text(RULES, ARCHER, strategy.TERMS)}."
        in card["reasons"]
    )
    assert not any("Power kills" in reason for reason in card["reasons"])  # l'ancienne phrase codée en dur
    # les cartes nomment les activités dans les termes des cartes (`strategy.TERMS`), quel que soit le réglage
    cancelled = [
        terms.term("activity", a.key, strategy.TERMS)
        for a in RULES.activities.values()
        if not a.works_with_stronghold_carrier
    ]
    cited = " ".join(card["actions"]) + " ".join(card["reasons"][:-1])
    assert [label for label in cancelled if label in " ".join(card["actions"])] == []
    # éthos d'Arissa, qui résiste au carrier
    assert terms.term("activity", "power_kills", strategy.TERMS) in " ".join(card["actions"])
    assert not any(r.startswith(f"{ARCHER} est vulnérable à") for r in card["reasons"])  # ses deux vulnérabilités
    assert "Profite des vulnérabilités" not in cited  # sont annulées par son carrier
    conn.close()


def test_the_followed_faction_gets_its_urgencies_and_opportunities(settings: Settings) -> None:
    conn = _universe(settings)
    _history(conn)
    view = strategy.build(conn, RULES, _prefs(conn), NOW)
    assert view["faction"] == VALE
    now = french(_cards(view, "faction_now"))
    home = now["Maison"]
    assert home["severity"] == "élevée"
    assert home["headline"] == "−3,0 pt infl. au dernier tick"
    assert any("Plusieurs rivales gagnent" in reason for reason in home["reasons"])
    # la rivale est nommée avec son allégeance et son gouvernement, qui disent la nature d'un conflit
    assert any(
        reason.startswith(
            f"Contrôle avec +3,0 pt infl. d'avance sur Rivale (Empire, {terms.term('government', 'Patronage', 'fr')})"
        )
        and reason.endswith("conflit possible : guerre.")
        for reason in home["reasons"]
    )
    front = now["Front"]
    assert (
        front["severity"] == "critique"
        and front["headline"] == f"{terms.term('war_type', 'war', 'fr')} contre Pirates : 1–3 (en cours)"
    )
    assert any("Port M.A." in reason for reason in front["reasons"])
    assert now["Minuscule"]["headline"].startswith("risque de retrait")
    later = french(_cards(view, "faction_later"))
    assert later["Fragile"]["severity"] == "opportunité"
    assert later["Fragile"]["headline"].startswith("contrôle à portée")
    # deux Corporate : le conflit pour le contrôle serait une élection
    assert any(
        f"Autre (Empire, {terms.term('government', 'Corporate', 'fr')}) ; conflit possible : élection" in r
        for r in later["Fragile"]["reasons"]
    )
    summary = view["faction_summary"]
    assert (summary["present"], summary["controlled"], summary["conflicts"]) == (4, 1, 1)
    assert (summary["days_won"], summary["days_lost"]) == (1, 3)
    conn.close()


@pytest.mark.parametrize(
    "first, second, expected",
    [
        ("Democracy", "Communism", "election"),
        ("Confederacy", "Cooperative", "election"),
        ("Dictatorship", "Feudal", "election"),
        ("Patronage", "Prison Colony", "election"),
        ("$government_PrisonColony;", "Société féodale", "election"),
        ("Corporate", "$government_Corporate;", "election"),
        ("Corporate", "Democracy", "war"),
        ("Confederacy", "Patronage", "war"),
        ("Anarchy", "Feudal", "war"),
        ("Anarchy", "Anarchy", "war"),
        ("Theocracy", "Democracy", "either"),
        ("Theocracy", "Patronage", "either"),
        ("Theocracy", "Theocracy", "either"),
        ("Prison", "Patronage", "either"),
        ("Criminal", "Anarchy", "either"),
        ("Unknown", "Anarchy", "either"),
        (None, "Corporate", "either"),
    ],
)
def test_government_forecast_is_symmetric(first, second, expected):
    for left, right in ((first, second), (second, first)):
        assert strategy._conflict_kind(left, right, RULES.strategy.bgs) == expected


def test_private_conflict_rules_do_not_inherit_missing_groups():
    legacy = parse_rules({"strategy": {"bgs": {"margin_alert": 0.04}}}).strategy.bgs
    assert legacy.margin_alert == 0.04
    assert strategy._conflict_kind("Corporate", "Corporate", legacy) == "either"
    assert strategy._conflict_kind("Anarchy", "Anarchy", legacy) == "either"
    custom = parse_rules({"strategy": {"bgs": {"election_groups": [["Patronage", "Corporate"]]}}}).strategy.bgs
    assert strategy._conflict_kind("Patronage", "Corporate", custom) == "election"
    assert strategy._conflict_kind("Patronage", "Democracy", custom) == "either"
    with pytest.raises(ValueError, match="government"):
        parse_rules({"strategy": {"bgs": {"election_groups": [["NotInCatalogue"]]}}})
    with pytest.raises(ValueError, match="combat_only"):
        parse_rules({"strategy": {"bgs": {"election_groups": [["Corporate"]], "combat_only": ["Corporate"]}}})


def test_conflict_forecast_agrees_on_the_card_and_in_the_approach(settings, monkeypatch):
    monkeypatch.setitem(DETAILS, VALE, ("Independent", "Democracy"))
    monkeypatch.setitem(DETAILS, "Rivale", ("Empire", "Cooperative"))
    conn = _universe(settings)
    try:
        _history(conn)
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        home = _cards(view, "faction_now")["Maison"]
        (approach,) = strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3)
        assert approach["conflict"] == "election"
        for code, forecast in (("fr", "élection"), ("en", "election")):
            lang = i18n.lang(code)
            assert any(forecast in say(r.text, lang) for r in home["reasons"])
            assert forecast in share.approach_alert([approach], NOW, lang=lang)["embeds"][0]["description"]
            assert all(forecast not in say(action, lang).lower() for action in home["actions"])
    finally:
        conn.close()


@pytest.mark.parametrize("phase", ["active", "pending"])
def test_received_election_overrides_the_war_forecast_without_losing_the_gap(settings, phase):
    conn = _universe(settings)
    try:
        _history(conn)
        with db.write_transaction(conn):
            repo.record_faction_history(
                conn,
                HOME,
                [],
                VALE,
                [{"war_type": "election", "status": phase, "faction1": "Rivale", "faction2": VALE}],
                _at(1),
                "eddn",
                True,
            )
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        home = _cards(view, "faction_now")["Maison"]
        (approach,) = strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3)
        assert approach["level"] == 2 and approach["gap"] == pytest.approx(0.03)
        assert approach["conflict"] is None
        for code in ("fr", "en"):
            lang = i18n.lang(code)
            headline = say(home["headline"], lang)
            assert terms.term("war_type", "election", code) in headline and "Rivale" in headline
            assert say(strategy._conflict_status(phase == "active"), lang) in headline
            reasons = [say(r.text, lang) for r in home["reasons"]]
            assert any("Rivale" in reason and lang.pts(0.03, True) in reason for reason in reasons)
            assert not any(terms.term("war_type", "war", code) in reason for reason in reasons)
            message = share.approach_alert([approach], NOW, lang=lang)["embeds"][0]["description"]
            assert "Rivale" in message and terms.term("war_type", "war", code) not in message
            assert ("Écart faible" if code == "fr" else "Small gap") in message
    finally:
        conn.close()


def test_an_engaged_rival_does_not_create_a_conflict_for_the_followed_faction(settings):
    conn = _universe(settings)
    try:
        _history(conn)
        before = _cards(strategy.build(conn, RULES, _prefs(conn), NOW), "faction_now")["Maison"]
        with db.write_transaction(conn):
            repo.record_faction_history(
                conn,
                HOME,
                [],
                VALE,
                [{"war_type": "war", "status": "active", "faction1": "Rivale", "faction2": "Tierce"}],
                _at(1),
                "eddn",
                True,
            )
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        after = _cards(view, "faction_now")["Maison"]
        for key in ("priority", "headline", "actions", "observed_at"):
            assert after[key] == before[key]
        assert any("Rivale" in str(reason.text) for reason in after["reasons"])
        assert not any("conflit possible" in str(reason.text) for reason in after["reasons"])
        assert all(conflict["address"] != HOME for conflict in view["bgs_conflicts"])
        (approach,) = strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3)
        assert approach["rival"] == "Rivale" and approach["conflict"] is None
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("active", "pending", "headline"),
    [([], [], "risque de retrait"), (["Retreat"], [], "retrait en cours"), ([], ["Retreat"], "retrait en attente")],
)
def test_retreat_requires_a_reported_phase(settings, active, pending, headline):
    conn = _universe(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE system_factions SET active_states=?, pending_states=? WHERE system_address=? AND faction=?",
            (json.dumps(active), json.dumps(pending), TINY, VALE),
        )
        conn.execute("COMMIT")
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        tiny = french(_cards(view, "faction_now")["Minuscule"])
        assert tiny["headline"].startswith(headline)
        assert "conflit possible" not in str(tiny["reasons"]) and "Tierce" in str(tiny["reasons"])
        assert any("non native" in line for line in tiny["reasons"])
        assert "cinquième" not in str(tiny["reasons"])
        assert view["faction_summary"]["retreat_risk"] == 1
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE system_factions SET influence=NULL WHERE system_address=? AND faction=?", (TINY, VALE))
        conn.execute("COMMIT")
        summary = strategy.build(conn, RULES, _prefs(conn), NOW)["faction_summary"]
        assert summary["present"] == 4 and summary["retreat_risk"] == 0
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("kind", "status", "hours", "state", "expected"),
    [
        ("war", "pending", 1, "War", "attends"),
        ("unknown", "pending", 1, "War", "vérifie"),
        ("war", "pending", 3, None, "vérifie"),
        ("war", "active", 1, "War", "zones de conflit"),
        ("civilwar", "active", 1, "CivilWar", "zones de conflit"),
        ("election", "active", 1, "Election", "non combattantes"),
        ("unknown", "active", 1, "War", "vérifie"),
        ("war", "active", 25, "War", "vérifie"),
        ("war", "active", 3, "War", "vérifie"),
        ("war", "active", 2, "War", "zones de conflit"),
        ("war", "active", 1, "Election", "vérifie"),
        ("war", "active", 1, None, "vérifie"),
    ],
)
def test_conflict_advice_requires_current_matching_sides(settings, kind, status, hours, state, expected):
    conn = _universe(settings)
    try:
        _history(conn)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE conflict_history SET war_type=?, status=?, first_seen_at=?, last_seen_at=? WHERE system_address=?",
            (kind, status, _at(hours), _at(hours), WARZONE),
        )
        conn.execute(
            "UPDATE system_factions SET active_states=?,pending_states=?,recovering_states=?,observed_at=? "
            "WHERE system_address=? AND faction IN (?,?)",
            (
                json.dumps([state] if state and status == "active" else []),
                json.dumps([state] if state and status == "pending" else []),
                json.dumps([] if state else ["War"]),
                _at(2),
                WARZONE,
                VALE,
                "Pirates",
            ),
        )
        conn.execute("COMMIT")
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        card = french(_cards(view, "faction_now")["Front"])
        assert "Pirates" in card["headline"] and "1–3" in card["headline"]
        assert expected in card["actions"][0].lower()
        assert ("zones de conflit" in str(card["actions"])) == (expected == "zones de conflit")
        assert "premier à quatre" not in str(card["reasons"])
    finally:
        conn.close()


@pytest.mark.parametrize(("percent", "forecast"), [(0.0699, False), (0.07, False), (0.0701, True)])
def test_low_influence_keeps_the_gap_without_announcing_a_conflict(settings, percent, forecast):
    conn = _universe(settings)
    try:
        with db.write_transaction(conn):
            conn.execute(
                "UPDATE system_factions SET influence=? WHERE system_address=? AND faction=?", (percent, TINY, VALE)
            )
        systems = strategy._faction_systems(conn, VALE, NOW, days=14)
        system = systems[TINY]
        rows = {row.faction: row for row in system.rows}
        for left, right in ((VALE, "Tierce"), ("Tierce", VALE)):
            assert (
                strategy._conflict_forecast(system, rows[left], rows[right], None, RULES.strategy.bgs) is not None
            ) == forecast
    finally:
        conn.close()


@pytest.mark.parametrize("hour", [1, 2, 3])
@pytest.mark.parametrize("both", [True, False])
def test_a_recovery_supersedes_the_unpaired_pending_state(settings, hour, both):
    conn = _universe(settings)
    try:
        with db.write_transaction(conn):
            conn.execute(
                "UPDATE system_factions SET pending_states=active_states, active_states=? WHERE system_address=?",
                (json.dumps(["Boom"]), WARZONE),
            )
            if not both:
                conn.execute(
                    "UPDATE system_factions SET pending_states='[]' WHERE system_address=? AND faction=?",
                    (WARZONE, "Pirates"),
                )
            repo.record_faction_history(
                conn,
                WARZONE,
                [],
                "Pirates",
                [{"war_type": "war", "status": "recovering", "faction1": "Pirates", "faction2": VALE}],
                _at(hour),
                "eddn",
                True,
            )
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        front = _cards(view, "faction_now")["Front"]
        row = next(r for r in strategy.faction_rows(conn, RULES, _prefs(conn), NOW) if r["name"] == "Front")
        assert not view["bgs_conflicts"]
        assert row["active"] == ["Boom"]
        archived = conn.execute(
            "SELECT pending_states FROM system_factions WHERE system_address=? AND faction=?", (WARZONE, VALE)
        ).fetchone()
        assert json.loads(archived[0]) == ["War"]
        for code, warning, pending in (
            ("fr", "Conflit à vérifier", "en attente"),
            ("en", "Conflict phase unconfirmed", "pending"),
        ):
            lang = i18n.lang(code)
            title = say(front["headline"], lang)
            field = share._bgs_field(front, NOW, lang)["value"]
            forecast = "conflit possible" if code == "fr" else "Possible conflict"
            assert all(forecast not in say(reason.text, lang) for reason in front["reasons"])
            if hour <= 2:
                assert warning in title and warning in field and warning in say(row["conflict"], lang)
                assert pending not in title and pending not in field
                assert "War" not in row["pending"]
                assert "vérifie" in french(front)["actions"][0].lower()
            else:
                assert warning not in title and pending in title
                assert "War" in row["pending"]
                assert "attends" in french(front)["actions"][0].lower()
    finally:
        conn.close()


def test_no_battle_advice_from_a_pending_state_alone(settings):
    conn = _universe(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE system_factions SET pending_states=active_states, active_states='[]' WHERE system_address=?",
            (WARZONE,),
        )
        conn.execute("COMMIT")
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        front = french(_cards(view, "faction_now")["Front"])
        assert "attends" in front["actions"][0].lower()
        assert "zones de conflit" not in str(front["actions"])
    finally:
        conn.close()


def test_several_expansion_candidates_are_not_a_guaranteed_departure(settings):
    conn = _universe(settings)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for address, influence in ((HOME, 0.75), (TINY, 0.81)):
            conn.execute("UPDATE systems SET controlling_faction=? WHERE system_address=?", (VALE, address))
            conn.execute(
                "UPDATE system_factions SET influence=CASE WHEN faction=? THEN ? ELSE ? END WHERE system_address=?",
                (VALE, influence, (1 - influence) / 2, address),
            )
        conn.execute("COMMIT")
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        assert view["faction_summary"]["expansion_sources"] == 2
        for name in ("Maison", "Minuscule"):
            text = " ".join(french(_cards(view, "faction_later")[name])["reasons"])
            assert "2 systèmes candidats" in text
            assert "au hasard" not in text and "taxe" not in text
    finally:
        conn.close()


def test_tied_conflict_reports_do_not_restore_a_government_forecast(settings):
    conn = _universe(settings)
    try:
        _history(conn)
        with db.write_transaction(conn):
            for kind in ("war", "election"):
                repo.record_faction_history(
                    conn,
                    HOME,
                    [],
                    VALE,
                    [{"war_type": kind, "status": "active", "faction1": "Rivale", "faction2": VALE}],
                    _at(1),
                    "eddn",
                    True,
                )
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        home = french(_cards(view, "faction_now")["Maison"])
        assert not any("conflit possible" in text for text in home["reasons"])
        assert "vérifie" in home["actions"][0].lower()
        (approach,) = strategy.approaches(conn, RULES, VALE, NOW, gap=0.10, trend_days=3)
        assert approach["conflict"] is None
    finally:
        conn.close()


def test_simultaneous_states_without_a_pair_require_verification(settings):
    conn = _universe(settings)
    try:
        with db.write_transaction(conn):
            conn.execute(
                "UPDATE system_factions SET pending_states=? WHERE system_address=?",
                (json.dumps(["Election"]), WARZONE),
            )
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        front = french(_cards(view, "faction_now")["Front"])
        assert "vérifie" in front["actions"][0].lower()
        assert "attends" not in front["actions"][0].lower()
    finally:
        conn.close()


@pytest.mark.parametrize("value", [0.02, 0.61])
def test_no_assumption_of_non_control_when_controller_unknown(settings, value):
    conn = _universe(settings)
    try:
        with db.write_transaction(conn):
            conn.execute("UPDATE systems SET controlling_faction=NULL WHERE system_address=?", (TINY,))
            conn.execute(
                "UPDATE system_factions SET influence=? WHERE system_address=? AND faction=?", (value, TINY, VALE)
            )
        view = strategy.build(conn, RULES, _prefs(conn), NOW)
        assert view["faction_summary"]["retreat_risk"] == 0
        assert view["faction_summary"]["present"] == 4
        for section in ("faction_now", "faction_later"):
            assert "Minuscule" not in _cards(view, section)
    finally:
        conn.close()


def test_faction_government_does_not_break_ties_by_row_order(settings):
    conn = _universe(settings)
    try:
        systems = strategy._faction_systems(conn, VALE, NOW, days=14)
        governments = iter(("Democracy", "Corporate", "Democracy", "Corporate"))
        for system in systems.values():
            for row in system.rows:
                if row.faction == VALE:
                    row.government = next(governments)
        for ordered in (systems, dict(reversed(list(systems.items())))):
            assert strategy._faction_government(ordered, VALE) is None
    finally:
        conn.close()


def test_a_conflict_without_history_is_read_from_the_states(settings: Settings) -> None:
    conn = _universe(settings)
    view = strategy.build(conn, RULES, _prefs(conn), NOW)
    front = french(_cards(view, "faction_now")["Front"])
    assert front["headline"] == f"{terms.term('war_type', 'war', 'fr')} en cours, score inconnu"
    assert not any("conflit possible" in text for text in front["reasons"])
    conn.close()


def test_each_summary_opens_a_sortable_page(settings: Settings) -> None:
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN IMMEDIATE")
    repo.set_strategy_target(conn, "squad", str(FAR), "Lointain", _at(5), system_address=FAR)
    conn.execute("COMMIT")
    prefs = _prefs(conn)
    view = strategy.build(conn, RULES, prefs, NOW)
    power = french(strategy.table(conn, RULES, prefs, "power", NOW))
    names = [row["cells"][0][0] for row in power["rows"]]
    assert names[:2] == ["Sous-Plancher", "Fragile"]  # la projection au tick la plus basse d'abord
    assert "Kamadhenu" not in names and "★ Lointain" in names
    assert all(isinstance(row["address"], int) and row["address"] > 2**31 for row in power["rows"])
    tick = french(strategy.table(conn, RULES, prefs, "tick", NOW))
    changes = {row["cells"][0][0]: row["cells"][3][0] for row in tick["rows"]}
    assert changes == {
        "Sous-Plancher": "descend en Exploité",
        "Fragile": "redevient inoccupé",
        "Course": f"acquis par {ALD}",
    }
    faction = french(strategy.table(conn, RULES, prefs, "faction", NOW))
    rows = {row["cells"][0][0]: [cell[0] for cell in row["cells"]] for row in faction["rows"]}
    assert faction["rows"][0]["cells"][0][0] == "Maison"  # ses contrôles d'abord, le plus mince en tête
    # « Écart » en deux colonnes (lot B, tranche 7) : l'écart en points d'influence, puis la rivale
    assert rows["Maison"][1:7] == [
        "40,0 %",
        "contrôle",
        "+3,0 pt infl.",
        f"Rivale (Empire, {terms.term('government', 'Patronage', 'fr')})",
        "−3,0 pt infl.",
        "−5,0 pt infl.",
    ]
    assert rows["Front"][9] == f"{terms.term('war_type', 'war', 'fr')} 1–3 contre Pirates"
    targets = french(strategy.table(conn, RULES, prefs, "targets", NOW, view=view))
    assert [[cell[0] for cell in row["cells"][:2]] for row in targets["rows"]] == [["Lointain", "★ d'escadron"]]
    assert targets["title"] == "Cibles" and "1 cible(s) d'escadron ★" in targets["subtitle"]
    assert "adversaires suivis : tous." in targets["subtitle"]  # aucun adversaire coché : tous, comme la puce
    with pytest.raises(ValueError):
        strategy.table(conn, RULES, prefs, "inconnue", NOW)
    conn.close()


def _runs(*changes: tuple[datetime, datetime, float]) -> list[strategy.Run]:
    """Suites de relevés d'une faction : chaque (dernier relevé ancien, premier nouveau, nouvelle influence) ouvre une
    suite ; la première part d'une influence de 0,30."""
    runs = [strategy.Run(changes[0][0] - timedelta(hours=1), changes[0][0], 0.30, [], [], True)]
    for index, (_before, after, value) in enumerate(changes):
        last = changes[index + 1][0] if index + 1 < len(changes) else after
        runs.append(strategy.Run(after, last, value, [], [], True))
    return runs


def _tick(*changes: tuple[datetime, datetime, float]) -> tuple[str, float] | None:
    system = strategy.FactionSystem(
        1, "Maison", None, VALE, "Corporate", 1, None, None, [], runs={VALE: _runs(*changes)}
    )
    return strategy.tick_estimate(system)


def _at_day(day: int, hour: float) -> datetime:
    return datetime(2026, 9, day, tzinfo=UTC) + timedelta(hours=hour)


def test_the_bgs_tick_is_placed_between_readings(settings: Settings) -> None:
    runs = {
        VALE: [
            strategy.Run(
                datetime(2026, 9, 26, 10, tzinfo=UTC), datetime(2026, 9, 27, 13, tzinfo=UTC), 0.40, [], [], True
            ),
            strategy.Run(
                datetime(2026, 9, 27, 15, tzinfo=UTC), datetime(2026, 9, 28, 13, 30, tzinfo=UTC), 0.41, [], [], True
            ),
            strategy.Run(
                datetime(2026, 9, 28, 14, 30, tzinfo=UTC), datetime(2026, 9, 29, 9, tzinfo=UTC), 0.42, [], [], True
            ),
        ]
    }
    system = strategy.FactionSystem(1, "Maison", None, VALE, "Corporate", 1, None, None, [], runs=runs)
    tick = strategy.tick_estimate(system)
    # 13:00–15:00 un jour, 13:30–14:30 le lendemain : le tick tombe dans leur recoupement
    assert tick is not None and tick[0] == "14:00" and tick[1] == pytest.approx(0.5)


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_influence_readings_use_the_last_agreed_time_for_the_tick_and_the_trend(reverse):
    def run(first, last, value):
        return strategy.Run(_at_day(20, first), _at_day(20, last), value, [], [], True)

    readings = [run(8, 10, 0.4), run(8, 8, 0.4), run(11, 12, 0.5)]
    if reverse:
        readings.reverse()
    system = strategy.FactionSystem(1, "Home", None, VALE, None, 1, None, None, [], runs={VALE: readings})
    expected = _at_day(20, 10), _at_day(20, 11)
    assert strategy.tick_intervals(system) == {expected}
    assert strategy.influence_changes(readings) == [(*expected, 0.4, 0.5)]
    assert strategy.influence_at(readings, _at_day(20, 10.5)) == 0.4
    readings.append(run(11, 11, 0.6))
    assert strategy.influence_at(readings, _at_day(20, 11)) is None
    assert strategy.influence_at(readings, _at_day(20, 11.5)) is None
    assert strategy.influence_at(readings, _at_day(20, 12)) == 0.5
    assert not strategy.tick_intervals(system) and not strategy.influence_changes(readings)


def test_wide_readings_still_place_the_tick_when_they_overlap() -> None:
    # trois jours, trois changements bornés à 8 h près seulement, qui ne se recoupent qu'entre 14:00 et 15:00
    tick = _tick(
        (_at_day(20, 7.0), _at_day(20, 15.0), 0.31),
        (_at_day(21, 14.0), _at_day(21, 22.0), 0.32),
        (_at_day(22, 10.0), _at_day(22, 18.0), 0.33),
    )
    assert tick is not None and tick[0] == "14:30" and tick[1] == pytest.approx(0.5)
    # passé minuit : 22:00–02:00 et 01:00–05:00, tick entre 01:00 et 02:00
    tick = _tick((_at_day(20, 22.0), _at_day(21, 2.0), 0.31), (_at_day(22, 1.0), _at_day(22, 5.0), 0.32))
    assert tick is not None and tick[0] == "01:30"


def test_an_odd_reading_is_outvoted_and_a_split_one_gives_nothing() -> None:
    agreeing = [
        (_at_day(20, 13.0), _at_day(20, 15.0), 0.31),
        (_at_day(21, 13.5), _at_day(21, 14.5), 0.32),
        (_at_day(22, 12.0), _at_day(22, 16.0), 0.33),
    ]
    odd = (_at_day(23, 2.0), _at_day(23, 3.0), 0.34)
    assert _tick(*agreeing, odd) == ("14:00", pytest.approx(0.5))  # trois contre un
    # deux contre deux : deux heures possibles, rien de sûr
    split = [agreeing[0], agreeing[1], odd, (_at_day(24, 2.5), _at_day(24, 3.5), 0.35)]
    assert _tick(*split) is None
    # d'accord mais trop larges : une marge de cinq heures n'aide personne
    assert _tick((_at_day(20, 9.0), _at_day(20, 19.0), 0.31), (_at_day(21, 9.0), _at_day(21, 19.0), 0.32)) is None
    # un seul changement ne suffit pas
    assert _tick(agreeing[0]) is None


def test_a_stale_reading_is_not_a_tick() -> None:
    # 0,31 à 14:00, puis un client en retard renvoie 0,30 à 03:00 et 0,31 revient à 04:00 : ce va-et-vient n'est pas
    # un tick ; restent les deux vrais changements d'heure voisine
    tick = _tick(
        (_at_day(20, 13.0), _at_day(20, 15.0), 0.31),
        (_at_day(21, 2.5), _at_day(21, 3.0), 0.30),
        (_at_day(21, 3.5), _at_day(21, 4.0), 0.31),
        (_at_day(21, 13.5), _at_day(21, 14.5), 0.32),
    )
    assert tick == ("14:00", pytest.approx(0.5))


def test_the_tick_is_read_on_thirty_days_without_touching_the_trends(settings: Settings) -> None:
    """L'heure du tick se lit sur `tick_history_days` (30 jours) : trois changements vieux de trois semaines, bornés
    entre 13:00 et 15:00, la situent ; les tendances, elles, restent sur 14 jours (D156)."""
    conn = _universe(settings)
    _history(conn)
    conn.execute("BEGIN")
    for days_ago, before, after in ((22, 0.45, 0.46), (21, 0.46, 0.47), (20, 0.47, 0.48)):
        day = NOW - timedelta(days=days_ago)
        for hour, value in ((13, before), (15, after)):
            repo.record_faction_history(
                conn,
                HOME,
                [{"name": VALE, "influence": value, "state": "None", "active": []}],
                VALE,
                [],
                iso_utc(day.replace(hour=hour, minute=0)),
                "archive",
                True,
            )
    conn.execute("COMMIT")
    prefs = _prefs(conn)
    rows = {row["name"]: row for row in strategy.faction_rows(conn, RULES, prefs, NOW)}
    assert rows["Maison"]["tick"] == ("14:00", pytest.approx(1.0))  # fenêtre de 13:00 à 15:00
    assert rows["Maison"]["delta_week"] == pytest.approx(-0.05)  # les tendances n'ont pas bougé
    card = next(
        c
        for s in french(strategy.build(conn, RULES, prefs, NOW))["sections"]
        for c in s["cards"]
        if c["key"].startswith("bgs:") and c["name"] == "Maison"
    )
    assert card["bgs_tick"] == "14:00" and any(
        "Rends tes missions avant 13:00 UTC" in action for action in card["actions"]
    )
    # sur 14 jours seulement, ces changements sont hors de la fenêtre : pas d'heure
    short = replace(RULES, strategy=replace(RULES.strategy, bgs=replace(RULES.strategy.bgs, tick_history_days=14)))
    assert {row["name"]: row for row in strategy.faction_rows(conn, short, prefs, NOW)}["Maison"]["tick"] is None
    conn.close()


@pytest.mark.parametrize(
    "mine,controller,third,gap,rank",
    [(33, 40, 27, -7, 2), (33, 27, 40, 6, 2), (33, 33, 34, 0, 2), (40, 33, 27, 7, 1)],
)
def test_influence_gap_and_control_are_independent(settings, mine, controller, third, gap, rank):
    from emerit import i18n, share

    conn = _universe(settings)
    try:
        with db.write_transaction(conn):
            for name, value in ((VALE, mine), ("Autre", controller), ("Tierce", third)):
                conn.execute(
                    "UPDATE system_factions SET influence=? WHERE system_address=? AND faction=?",
                    (value / 100, FRAGILE, name),
                )
        prefs = _prefs(conn, target_systems=frozenset({FRAGILE}))
        row = next(r for r in strategy.faction_rows(conn, RULES, prefs, NOW) if r["address"] == FRAGILE)
        assert not row["controlling"] and row["rival"] == "Autre" and row["rank"] == rank
        assert row["gap"] == pytest.approx(gap / 100)
        card = _cards(strategy.build(conn, RULES, prefs, NOW), "faction_later")["Fragile"]
        for code, points, comparison, headline in (
            ("fr", f"{abs(gap)},0 pt infl.", "à {0} du contrôleur Autre", "contrôle à portée, écart de {0} avec Autre"),
            (
                "en",
                f"{abs(gap)}.0 inf. pts",
                "gap to the controlling faction Autre",
                "control within reach · gap to Autre — {0}",
            ),
        ):
            lang = i18n.lang(code, strict=True)
            assert any(
                comparison.format(points) in say(r.text, lang) and points in say(r.text, lang) for r in card["reasons"]
            )
            if rank == 2:
                assert say(card["headline"], lang) == headline.format(points)
            table = share.faction_table([row], lang=lang)
            assert lang.decimal(gap, signed=True).replace("-", "−") in table
    finally:
        conn.close()


def test_the_detail_explains_a_system(settings: Settings) -> None:
    conn = _universe(settings)
    _history(conn)
    prefs = _prefs(conn)
    view = strategy.build(conn, RULES, prefs, NOW)
    data = strategy.detail(conn, RULES, prefs, HOME, NOW, view=view)
    assert data is not None and data["name"] == "Maison"
    assert [f["faction"] for f in data["factions"]] == [VALE, "Rivale", "Tierce"]
    assert [(f["allegiance"], f["government"]) for f in data["factions"]] == [
        ("Independent", "Corporate"),
        ("Empire", "Patronage"),
        ("Federation", "Democracy"),
    ]
    factions = sheet.section_by_key(data["document"], "factions")
    assert factions is not None and factions.title == "Factions"
    table = factions.blocks[0]
    assert table[1].columns[:3] == ("Faction", "Allégeance", "Gouvernement")
    # les termes de la fiche sont marqués pour leur infobulle (`sheet.marked_term`) ; leur texte, celui des cartes
    assert [sheet.plain(cell) for cell in table[1].rows[1][:3]] == [
        "Rivale",
        "Empire",
        terms.term("government", "Patronage", "fr"),
    ]
    assert data["factions"][0]["followed"] and data["factions"][0]["delta_tick"] == pytest.approx(-0.03)
    assert len(data["influence_series"][VALE]) >= 3
    assert [s["name"] for s in data["dependents"]] == ["Fragile"]  # le Bastion est le seul soutien de Fragile
    titles = [section.title for section in data["document"].sections]
    assert any(title.startswith("−3,0 pt infl. au dernier tick") for title in titles)
    assert "Factions" in titles
    conn.close()


# --- décision 6 : la règle de la victime chez la faction suivie ------------------------------------------------------

PORT_OWNER_SQL = (
    "INSERT INTO stations (market_id, system_address, star_system, station_name, station_type, is_carrier,"
    " is_stronghold_carrier, first_seen_at, last_seen_at, last_source, controlling_faction)"
    " VALUES (?, ?, 'Cible', 'Cible Port', 'Coriolis', 0, 0, ?, ?, 'journal', ?)"
)


def _jurisdiction_universe(settings: Settings, port_owner: str = VALE) -> sqlite3.Connection:
    """La cible de Jerome Archer passe sous le contrôle de M.A. Faction Corp., qui possède aussi son port ; la
    dernière table de candidats y chiffre les holo-écrans devant les agents de puissance, le minage et les crimes."""
    conn = _universe(settings)
    with repo.candidate_write_transaction(conn):
        conn.execute("UPDATE systems SET controlling_faction = ? WHERE system_address IN (?, ?)", (VALE, TARGET, RACE))
        conn.execute(PORT_OWNER_SQL, (78, TARGET, _at(5), _at(5), port_owner))
        scores = [
            {"key": "holoscreen_hacking", "label": "Piratage d'holo-écrans", "merits_per_hour": 17254.6},
            {"key": "power_kills", "label": "Tuer des vaisseaux de puissance", "merits_per_hour": 9148.1},
            {"key": "sell_mined_resources", "label": "Vendre du minerai extrait", "merits_per_hour": 7552.2},
            {"key": "commit_crimes", "label": "Commettre des crimes", "merits_per_hour": 2154.6},
        ]
        run_id = repo.insert_candidate_run(
            conn,
            generated_at=_at(3),
            power=ALD,
            mode="undermining",
            reference_system="Maison",
            parameters={market_selection.PARAMETER: market_selection.load(conn).stamp},
            candidate_count=1,
        )
        evidence = {
            "pp_activity": "undermining",
            "activity_scores": scores,
            "chosen_activities": [s["key"] for s in scores],
            # une table d'avant la règle : elle retenait les holo-écrans du port de la faction suivie
            "best_activity": "holoscreen_hacking",
            "best_activity_label": "Piratage d'holo-écrans",
            "merits_per_hour_est": 17254.6,
        }
        repo.insert_candidate(
            conn,
            run_id,
            1,
            {"system_address": TARGET, "system_name": "Cible", "status": "à vérifier", "evidence": evidence},
        )
    return conn


def test_the_followed_factions_jurisdiction_follows_the_victim(settings: Settings) -> None:
    """Décision 6 : chez M.A. Faction Corp., en déstabilisation, « Commettre des crimes » (ses policiers et ses vaisseaux) et le
    piratage de son port sortent de la consigne, des vulnérabilités à exploiter et de l'effort, avec leur motif ; les
    agents de puissance restent, toujours avec l'avertissement ; l'effort dit le crime et la meilleure activité sans
    crime."""
    conn = _jurisdiction_universe(settings)
    prefs = _prefs(conn)
    view = strategy.build(conn, RULES, prefs, NOW, admitted_ranking_run=int(repo.latest_candidate_run(conn)["run_id"]))
    raw = _cards(view, "attack_now")["Cible"]
    card = french(raw)
    warning = (
        "⚠ M.A. Faction Corp. fait la loi ici : ne tire que sur les agents de Jerome Archer, jamais sur la police ni"
        " sur ses vaisseaux."
    )
    assert card["jurisdiction"] == VALE and card["warnings"] == [warning]
    assert strategy.card_warnings(raw) == [warning] == strategy.card_warnings(card)
    assert "ne tire que sur les agents d'Aisling Duval," in jurisdiction_warning(VALE, "Aisling Duval")
    assert card["avoided"] == ["holoscreen_hacking", "commit_crimes"]
    actions = " ".join(card["actions"])
    assert "Élimination de vaisseaux de puissance" in actions  # gardée, avec l'avertissement
    assert "Commettre des crimes" not in actions and "Piratage d'écrans holographiques" not in actions
    assert "Profite des vulnérabilités de Jerome Archer : Récupération de marchandises spécifiques." in card["actions"]
    reasons = card["reasons"]
    assert (
        "Commettre des crimes : écartée ici, les victimes seraient la police ou les vaisseaux de M.A. Faction Corp."
        in (reasons)
    )
    assert any(
        r.startswith("Piratage d'écrans holographiques : écartée ici, le port appartient à M.A. Faction Corp.")
        for r in reasons
    )
    assert "Jerome Archer est vulnérable à : Récupération de marchandises spécifiques (+50 % de mérites)." in reasons
    assert not any("pas de meurtres ici" in r for r in reasons)  # l'ancienne phrase, inexacte pour les agents
    # The jurisdiction warning remains, while a rival agent is a Powerplay war target.
    effort = dict(card["metrics"])["Effort"]
    assert effort == "≈ 6 min à 9 148 mérites/h (Élimination de vaisseaux de puissance)"
    assert "7 552" not in effort.split("·")[0]
    assert card["jurisdiction_help"].startswith("Élimination de vaisseaux de puissance : La juridiction et la cible")
    assert "Sources : " in card["jurisdiction_help"] and "Law & Disorder" in card["jurisdiction_help"]
    # la fiche, le terminal et Discord portent l'avertissement entier
    detail = strategy.detail(conn, RULES, prefs, TARGET, NOW, view=view)
    text = sheet.render_text(detail["document"])
    assert warning in text and "Sources : " in text
    assert warning in strategy.text_report(view)
    assert warning in share.card_message(raw, lang=share.FRENCH)["embeds"][0]["description"]
    # l'acquisition aussi : tuer y est un crime, et un système inoccupé n'a pas de puissance à nommer
    race = french(_cards(view, "acquire_now")["Course"])
    assert race["warnings"] == [
        "⚠ M.A. Faction Corp. fait la loi ici : ne tire que sur les agents des autres puissances, jamais sur la police"
        " ni sur ses vaisseaux."
    ]
    assert "Piratage d'écrans holographiques" in " ".join(race["actions"])  # aucun port connu à la faction suivie ici
    # la fenêtre dit l'avertissement dans sa langue
    english = i18n.lang("en", strict=True)
    assert strategy.card_warnings(raw, english) == [
        "⚠ M.A. Faction Corp. holds jurisdiction here: shoot Jerome Archer's agents only, never the police or its"
        " ships."
    ]
    assert strategy.card_warnings(race, english) == [
        "⚠ M.A. Faction Corp. holds jurisdiction here: shoot other powers' agents only, never the police or its ships."
    ]
    conn.close()


def test_an_acquisition_card_says_the_mining_plan_the_evaluation_leads_with(settings: Settings) -> None:
    """Show the selected mining route, buyer and confidence on an acquisition card."""
    conn = _universe(settings)
    with repo.candidate_write_transaction(conn):
        run_id = repo.insert_candidate_run(
            conn, generated_at=_at(3), power=ALD, mode="acquisition", reference_system="Maison",
            parameters={market_selection.PARAMETER: market_selection.load(conn).stamp},
            candidate_count=1,
        )  # fmt: skip
        evidence = {
            "pp_activity": "acquisition",
            "activity_scores": [
                {"key": "sell_mined_resources", "label": "Vendre du minerai extrait", "merits_per_hour": 36840.0}
            ],
            "chosen_activities": ["sell_mined_resources"],
            "best_activity": "sell_mined_resources",
            "best_activity_label": "Vendre du minerai extrait",
            "merits_per_hour_est": 36840.0,
            "score_confidence": "B",
            "best_method": "planetary",
            "site_label": "Opal Plain (roch)",
            "acquisition_source": {"name": "Iris Vale", "state": "Fortified", "distance_ly": 21.5},
        }
        repo.insert_candidate(
            conn,
            run_id,
            1,
            {"system_address": RACE, "system_name": "Course", "status": "à vérifier", "best_commodity": "thortveitite",
             "best_station": "Willow Colony", "evidence": evidence},
        )  # fmt: skip
    race = french(
        _cards(strategy.build(conn, RULES, _prefs(conn), NOW, admitted_ranking_run=run_id), "acquire_now")["Course"]
    )
    rate = strategy._num(36840.0)
    assert strategy.local_actions(race)[0] == (
        f"Miner {terms.term('commodity', 'thortveitite')} à Iris Vale (au Rhino sur Opal Plain (roch)) et la vendre ici à Willow"
        f" Colony : ≈ {rate} mérites/h (confiance B), en tête de l'évaluation."
    )
    assert strategy.local_actions(race)[1].startswith("Acquisition")  # l'éthos reste, ensuite
    assert dict(race["metrics"])["Effort"].endswith(f"à {rate} mérites/h (Vente de ressources minées)")
    conn.close()


def test_the_card_shows_the_jurisdiction_warning_whole(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """La carte montre l'avertissement sur une ligne à lui, jamais coupée comme les raisons, dans la langue de la
    fenêtre, et son explication en infobulle."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel

    from emerit.app.strategy_qt import CardWidget

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _jurisdiction_universe(settings)
    card = _cards(strategy.build(conn, RULES, _prefs(conn), NOW), "attack_now")["Cible"]
    conn.close()
    _app = QApplication.instance() or QApplication([])
    i18n.install("en")
    try:
        widget = CardWidget(card)
        labels = {label.text(): label for label in widget.findChildren(QLabel)}
        english = (
            "⚠ M.A. Faction Corp. holds jurisdiction here: shoot Jerome Archer's agents only, never the police or its"
            " ships."
        )
        # l'explication aussi, dans la langue de la fenêtre et ses termes d'affichage
        help_text = say(card["jurisdiction_help"], i18n.interface(), terms.language())
        assert english in labels and labels[english].toolTip() == help_text
        assert help_text.startswith(
            f"{terms.term('activity', 'power_kills')}: The jurisdiction and the target determine the offence"
        )
        widget.deleteLater()
    finally:
        i18n.install("fr")


def test_a_port_of_another_faction_keeps_the_holoscreens(settings: Settings) -> None:
    """Le piratage n'est écarté que si la faction suivie possède les ports du système : un port d'une autre faction le
    laisse possible, et l'effort se chiffre alors sur lui ; « Commettre des crimes » reste écartée. Ce crime-là, le
    propriétaire du port l'enregistre (8 crimes enregistrés par lui à Ega), pas la faction qui fait la loi."""
    conn = _jurisdiction_universe(settings, port_owner="Autre")
    view = strategy.build(
        conn, RULES, _prefs(conn), NOW, admitted_ranking_run=int(repo.latest_candidate_run(conn)["run_id"])
    )
    card = french(_cards(view, "attack_now")["Cible"])
    assert card["avoided"] == ["commit_crimes"]
    assert "Piratage d'écrans holographiques" in " ".join(card["actions"])
    effort = dict(card["metrics"])["Effort"]
    assert effort.startswith("≈ 3 min à 17 255 mérites/h (Piratage d'écrans holographiques, crime enregistré par le")
    assert "propriétaire du port)" in effort and "M.A. Faction" not in effort
    assert effort.endswith("· sans crime : ≈ 6 min à 9 148 mérites/h (Élimination de vaisseaux de puissance)")
    conn.close()


def test_your_own_systems_keep_every_kill_legal(settings: Settings) -> None:
    """Chez ta puissance, abattre un agent ennemi est légal : aucun avertissement, rien d'écarté, et la carte de
    défense le dit au lieu de parler d'une déstabilisation par meurtres."""
    conn = _jurisdiction_universe(settings)
    view = strategy.build(conn, RULES, _prefs(conn, target_systems=frozenset({HOME})), NOW)
    home = french(_cards(view, "defend_later")["Maison"])
    assert not home["warnings"] and home["jurisdiction"] is None and home["avoided"] == []
    assert (
        "Contrôlé par M.A. Faction Corp. : l'avantage de faction de l'escadron y vaut ; abattre les agents ennemis y"
        " est légal." in home["reasons"]
    )
    assert not any("meurtres" in reason for reason in home["reasons"])
    # ailleurs qu'en sape ou en acquisition, la règle ne touche rien ; sans faction suivie non plus
    assert RULES.followed_conduct("reinforcement", system=True, port=True) == {}
    assert RULES.followed_conduct("undermining", system=True, port=False) == {
        "power_kills": "warn",
        "commit_crimes": "avoid",
    }
    assert RULES.followed_conduct("acquisition", system=False, port=True) == {"holoscreen_hacking": "avoid"}
    plain = strategy.build(conn, RULES, _prefs(conn, faction=None), NOW)
    assert not _cards(plain, "attack_now")["Cible"]["warnings"]
    conn.close()


def test_the_zone_follows_the_faction_and_the_targets(settings: Settings, tmp_path: Path) -> None:
    conn = _universe(settings)
    history.track(conn, ALD, settings, RULES, NOW)
    conn.execute("BEGIN")
    repo.set_strategy_target(conn, "perso", str(FAR), "Lointain", _at(1), system_address=FAR)
    conn.execute("COMMIT")
    extras = strategy.zone_extras(conn, VALE)
    assert {WARZONE, TINY, FAR} <= extras
    size, added = history.update_zone(conn, ALD, RULES, NOW, extra=extras)
    assert {WARZONE, TINY} <= added and FAR not in added  # le lointain est à Arissa : déjà dans la zone
    assert size == len(repo.zone_addresses(conn, [ALD]))
    # un système entré dans la zone est rattrapé sur les journées déjà en cache, sans téléchargement
    day = "2026-09-24"
    folder = settings.data_dir / history.ARCHIVE_DIR / day
    folder.mkdir(parents=True)
    jump = {
        "timestamp": "2026-09-24T10:00:00Z",
        "event": "FSDJump",
        "StarSystem": "Minuscule",
        "SystemAddress": TINY,
        "StarPos": [60.0, 0.0, 0.0],
        "SystemFaction": {"Name": "Tierce"},
        "Factions": [{"Name": "Tierce", "Influence": 0.6}, {"Name": VALE, "Influence": 0.03}],
    }
    line = json.dumps({"header": {"gameversion": "4.4.1.1"}, "message": jump})
    for event in history.ARCHIVE_EVENTS:
        name = f"Journal.{event}-{day}.jsonl.bz2"
        (folder / name).write_bytes(bz2.compress((line + "\n").encode("utf-8") if event == "FSDJump" else b""))
    assert history.backfill(conn, settings, {TINY}, [day, "2026-09-23"]) == (1, 1)
    rows = conn.execute("SELECT faction FROM faction_history WHERE system_address = ?", (TINY,)).fetchall()
    assert {row[0] for row in rows} == {"Tierce", VALE}
    conn.close()


def test_the_command_sets_targets_and_prints(settings: Settings, capsys: Any) -> None:
    conn = _universe(settings)
    conn.close()
    assert cmd_strategy(settings, "squad", "Cible") == 0
    assert cmd_strategy(settings, "perso", "Lointain") == 0
    assert cmd_strategy(settings, "target", ARCHER, track=True, ask=lambda _q: "o") == 0
    assert cmd_strategy(settings, "target", ALD) == 3  # ta propre puissance ne se cible pas
    conn = db.connect_readonly(settings.db_path)
    targets = {(row["kind"], row["label"]) for row in repo.strategy_targets(conn)}
    tracked = {row["power"] for row in repo.tracked_powers(conn)}
    conn.close()
    assert targets == {("squad", "Cible"), ("perso", "Lointain"), ("power", ARCHER)} and ARCHER in tracked
    capsys.readouterr()
    assert cmd_strategy(settings, None, limit=3, now=NOW) == 0  # l'instant de l'univers d'essai, pas l'horloge
    out = capsys.readouterr().out
    assert "À faire tomber ce cycle" in out and "★ Cible" in out and "☆ Lointain" in out
    assert cmd_strategy(settings, "show", "Maison", now=NOW) == 0
    assert "STRATÉGIE : Maison" in capsys.readouterr().out
    # une cible ne se garde que d'une sorte : passer Lointain en cible d'escadron le retire des cibles perso
    assert cmd_strategy(settings, "pin", "Lointain") == 0  # ancien nom de « squad »
    conn = db.connect_readonly(settings.db_path)
    assert repo.target_systems(conn) == {TARGET: "squad", FAR: "squad"}
    conn.close()
    assert cmd_strategy(settings, "drop", "Cible") == 0 and cmd_strategy(settings, "unpin", "Lointain") == 0
    assert cmd_strategy(settings, "untarget", ARCHER) == 0
    conn = db.connect_readonly(settings.db_path)
    assert repo.strategy_targets(conn) == []
    conn.close()


def test_the_engine_serves_the_tab(settings: Settings) -> None:
    from emerit.app.engine import AppEngine

    conn = _universe(settings)
    conn.close()
    engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    view = engine.strategy()
    assert view["faction"] == VALE and view["faction_typed"] == "MA Faction Corp"
    assert "Fragile" in _cards(view, "defend_now")
    engine.target_system("Lointain", "squad")
    engine.target_system("Maison", "perso")
    engine.target_power(ARCHER, track=True)
    engine.set_strategy_filters(100.0, 6)
    engine.set_strategy_faction("Rivale")
    view = engine.strategy()
    assert view["faction"] == "Rivale" and view["radius_ly"] == 100.0 and view["window_hours"] == 6
    assert view["target_powers"] == [ARCHER] and ARCHER in view["tracked_powers"]
    assert [(t["name"], t["kind"]) for t in view["targets"]] == [("Lointain", "squad"), ("Maison", "perso")]
    detail = engine.strategy_detail(FAR)
    assert detail is not None and detail["pinned"] and detail["target"] == "squad"
    engine.target_system("Maison", None, address=HOME)
    assert [t["name"] for t in engine.strategy()["targets"]] == ["Lointain"]
    with pytest.raises(ValueError):
        engine.target_power(ALD)
    with pytest.raises(ValueError):
        engine.set_strategy_filters(None, 5)
    with pytest.raises(ValueError):
        engine.target_system("Inconnu", "squad")
    with pytest.raises(ValueError):
        engine.target_system("Lointain", "autre")
    assert "Rivale" in engine.strategy_faction_names()
    engine.stop()


@pytest.mark.parametrize(
    ("hours", "text"),
    [
        (-2.0, "0 min"),
        (0.0, "0 min"),
        (0.5, "30 min"),
        (0.99, "59 min"),
        (0.995, "1 h"),  # 59,7 min : « 1 h », pas « 60 min »
        (1.0, "1 h"),
        (6.4, "6 h"),
        (43.0, "43 h"),
        (47.4, "47 h"),
        (47.6, "2 j"),
        (48.0, "2 j"),
        (62.0, "2 j 14 h"),
        (95.4, "3 j 23 h"),
        (95.6, "4 j"),  # 3 j 23,6 h : « 4 j », pas « 3 j 24 h »
        (96.0, "4 j"),
        (96.6, "4 j 1 h"),
        (167.7, "7 j"),
    ],
)
def test_a_duration_carries_its_rounding_to_the_unit_above(hours: float, text: str) -> None:
    """« tick dans 3 j 24 h » : les heures s'arrondissaient après le découpage en jours, sans reporter."""
    pytest.importorskip("PySide6")
    from emerit.app import strategy_qt

    assert strategy._hours(hours) == text
    assert strategy_qt._hours(hours) == text


@pytest.mark.parametrize(
    ("hours", "text"),
    [
        (-1.0, "0 min"),
        (0.5, "30 min"),
        (0.995, "1 h"),  # 59,7 min : « 1 h », pas « 60 min »
        (6.4, "6 h"),
        (47.4, "47 h"),
        (47.6, "2 j"),  # « 2 j », pas « 48 h »
        (72.0, "3 j"),
    ],
)
def test_an_age_carries_its_rounding_to_the_unit_above(hours: float, text: str) -> None:
    """Le fait « Relevé » de la fiche et le pied des cartes suivent la même règle que les durées."""
    pytest.importorskip("PySide6")
    from emerit.app import strategy_qt

    assert strategy._age(hours) == f"il y a {text}"
    assert strategy_qt._age_text(hours) == f"relevé il y a {text}"


def test_the_tab_shows_cards_and_opens_a_system(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow
    from emerit.app.strategy_qt import CardWidget

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    conn = _universe(settings)
    conn.close()
    app = QApplication.instance() or QApplication([])
    engine = AppEngine(replace(settings, reference_system="Maison"), enable_journal=False, enable_eddn=False)
    engine.clock = lambda: NOW
    window = MainWindow(engine, engine.settings)
    try:
        page = window.strategy_page
        window.tabs.setCurrentWidget(page)
        page.refresh(force=True)
        names = {card.card["name"] for card in page.findChildren(CardWidget)}
        assert {"Fragile", "Sous-Plancher", "Cible", "Course"} <= names
        # la ligne d'état de Maintenant (← la tuile Cycle) : le cycle, son tick, les données, d'où partent les distances
        status = page.status_line.text()
        assert status.startswith("Cycle ") and "tick PP jeudi" in status and "distances depuis Maison" in status
        # un vrai clic, routé par la fenêtre comme la souris, sur le texte de la carte
        window.resize(1400, 900)
        window.show()
        app.processEvents()
        # la grille suit la largeur : deux colonnes à 1 400 px, les cartes refaites
        assert page.now_board.columns == 2
        card = next(card for card in page.findChildren(CardWidget) if card.address == FRAGILE and card.more_button)
        # les boutons de la carte reçoivent leurs clics et ne l'ouvrent pas (lot B, tranche 6) : ⧉ copie le nom,
        # « + n raisons » les déplie sur place, « ★ ▾ » ouvre le menu du système (en dernier : il prend la souris)
        for button in (card.copy_button, card.more_button, card.menu_button):
            where = button.mapTo(window, button.rect().center())
            QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
            app.processEvents()
            assert window.tabs.currentWidget() is page, button.text()
        assert QApplication.clipboard().text() == "Fragile"
        assert card.unfolded and card.reasons_label is not None and card.reasons_label.isVisibleTo(card)
        assert card.open_menu is not None and card.open_menu.isVisible()
        assert any(action.text().startswith("Partager sur Discord") for action in card.open_menu.actions())
        card.open_menu.hide()
        # le reste du cadre l'ouvre : un vrai clic, routé par la fenêtre comme la souris, sur le texte de la carte (son
        # effort, en texte riche, et son constat)
        for label in (card.effort_label, card.headline_label):
            assert label is not None and label.textFormat() in (Qt.TextFormat.RichText, Qt.TextFormat.PlainText)
        label = card.effort_label or card.headline_label
        where = label.mapTo(window, label.rect().center())
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        app.processEvents()
        assert window.tabs.currentWidget() is window.consulted and window.consulted.followed[0] == FRAGILE
        assert window.consulted.facet() == "powerplay"
        window.go_back()
        assert window.tabs.currentWidget() is page
        before = card
        page.refresh(force=True)
        app.processEvents()
        card = next(card for card in page.findChildren(CardWidget) if card.address == FRAGILE and card.more_button)
        assert card is before and card.unfolded and card.reasons_label.isVisibleTo(card)
        where = card.headline_label.mapTo(window, card.headline_label.rect().center())
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        app.processEvents()
        assert window.tabs.currentWidget() is window.consulted and window.consulted.followed[0] == FRAGILE
        window.go_back()
        assert window.tabs.currentWidget() is page and page.current_key() == "now" and page.current_table() is None
        # une synthèse ouvre sa page, une ligne ouvre la fiche, « Retour » remonte d'un cran. Le clic vise le titre de
        # la tuile : son centre tombe, selon les polices, sur l'un des nombres cliquables (« 2 à défendre »), qui
        # ouvre sa liste et non la page (Segoe UI de Windows, 29/09/2026)
        tile = page.summary_power
        assert tile.title.isVisible() and not any(
            label.geometry().intersects(tile.title.geometry()) for label, _ in tile.parts
        )
        where = tile.title.mapTo(window, tile.title.rect().center())
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        app.processEvents()
        assert page.current_key() == "power" and page.table_kind == "power" and page.table.rowCount() >= 2
        assert page.table.item(0, 0).text() == "Sous-Plancher"
        cell = page.table.visualItemRect(page.table.item(1, 0)).center()
        where = page.table.viewport().mapTo(window, cell)
        QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, where)
        app.processEvents()
        assert window.tabs.currentWidget() is window.consulted and window.consulted.followed[0] == FRAGILE
        window.go_back()
        assert window.tabs.currentWidget() is page and page.table_kind == "power"
        page.back()
        assert page.current_key() == "now" and page.current_table() is None
        page.target_address(FRAGILE, "Fragile", "squad")
        assert page.view is not None and [t["name"] for t in page.view["targets"]] == ["Fragile"]
        # la rangée « Tes cibles » de Maintenant (lot B, tranche 5) : la cible, sa carte la plus grave
        assert [card.target["name"] for card in page.targets_cards] == ["Fragile"]
        assert page.targets_all.text() == "Toutes (1) ›" and page.targets_empty.isHidden()
    finally:
        window.timer.stop()
        engine.unsubscribe(window.listener)
        window.close()
        engine.stop()
        app.processEvents()


def test_each_faction_keeps_its_allegiance_and_government(settings: Settings) -> None:
    """Le jeu écrit l'allégeance et le gouvernement de chaque faction d'un saut ; Emerit les jetait (25/09/2026 : « je ne
    vois pas leur allégeance »). Une ligne par faction, le relevé le plus récent gagne, l'archive rejouée comprise."""
    from emerit.observations import ops_from_journal_event

    prepare_database(settings)
    conn = db.connect(settings.db_path)

    def jump(at: str, allegiance: str) -> None:
        event = {
            "timestamp": at,
            "event": "FSDJump",
            "StarSystem": "Eurybia",
            "SystemAddress": BASE,
            "StarPos": [51.4, -54.4, -30.5],
            "SystemFaction": {"Name": "Eurybia Blue Mafia"},
            "SystemGovernment": "$government_Anarchy;",
            "Factions": [
                {"Name": "Eurybia Blue Mafia", "Influence": 0.5, "Allegiance": "Independent", "Government": "Anarchy"},
                {
                    "Name": "Eurybia Empire Consulate",
                    "Influence": 0.5,
                    "Allegiance": allegiance,
                    "Government": "Patronage",
                },
            ],
        }
        ops = ops_from_journal_event(event, source="eddn", gateway_at=None, settings=settings, enforce_scope=False)
        conn.execute("BEGIN IMMEDIATE")
        repo.apply_many(conn, ops)
        conn.execute("COMMIT")

    jump("2026-09-24T10:00:00Z", "Empire")
    jump("2026-09-23T10:00:00Z", "Federation")  # plus ancien : ne remplace rien
    details = repo.faction_details(conn, ["Eurybia Blue Mafia", "Eurybia Empire Consulate", "Inconnue"])
    assert details == {
        "Eurybia Blue Mafia": ("Independent", "Anarchy"),
        "Eurybia Empire Consulate": ("Empire", "Patronage"),
    }
    conn.close()


def test_schema_31_forgets_the_archive_days_replayed_without_allegiance(tmp_path: Path) -> None:
    from emerit.storage import schema

    conn = db.connect(tmp_path / "v30.sqlite3")
    for version in range(1, 31):
        step = schema.MIGRATIONS[version]
        if callable(step):
            step(conn)
        else:
            conn.executescript(step)
    conn.execute("PRAGMA user_version = 30")
    conn.execute(
        "INSERT INTO archive_days (day, power, ingested_at, messages, kept) VALUES ('2026-09-24', ?, 'x', 1, 1)", (ALD,)
    )
    schema.initialize(conn)
    assert conn.execute("SELECT COUNT(*) FROM archive_days").fetchone()[0] == 0  # rejouées depuis le cache
    assert conn.execute("SELECT COUNT(*) FROM factions").fetchone()[0] == 0
    conn.close()


def test_the_power_territory_never_reads_zero_systems_in_empty_parentheses() -> None:
    """Relevé du 28/09/2026 : sur une base vide, la tuile de puissance disait « 0 systèmes () »."""

    def text(count: int, by_state: dict[str, int]) -> str:
        return strategy.systems_text(count, by_state, FRENCH, "fr")

    assert text(0, {}) == "aucun système relevé"
    assert text(1, {"Stronghold": 1}) == "1 système (Défendu 1)"
    assert text(3, {}) == "3 systèmes"
    assert text(3, {"Exploited": 2, "Fortified": 0, "Stronghold": 1}) == "3 systèmes (Exploité 2, Défendu 1)"
    # l'écran passe ses termes : ceux du client anglais disent « Stronghold »
    assert strategy.systems_text(1, {"Stronghold": 1}, FRENCH, "en") == "1 système (Stronghold 1)"
    english = i18n.lang("en", strict=True)
    assert strategy.systems_text(3, {"Exploited": 2, "Stronghold": 1}, english, "en") == (
        "3 systems (Exploited 2, Stronghold 1)"
    )


def test_chart_axis_labels_are_distinct_and_never_minus_zero() -> None:
    """Relevé du 28/09/2026 : sur une courbe presque plate, l'axe de la fiche disait « 2 % » deux fois et « -0 % »."""
    pytest.importorskip("PySide6")
    from emerit.app.strategy_qt import axis_label, axis_ticks

    for low, high in ((1.6, 2.4), (-0.3, 2.9), (-0.004, 2.1), (99.2, 100.1), (-5.0, 5.0), (1200.0, 98000.0)):
        ticks, step = axis_ticks(low, high)
        labels = [axis_label(tick, step) for tick in ticks]
        assert len(set(labels)) == len(labels), (low, high, labels)
        assert all(low - 1e-9 <= tick <= high + 1e-9 for tick in ticks)
        assert not any(label.startswith("-0") and label.strip("-0,") == "" for label in labels)
        assert 2 <= len(ticks) <= 6
    assert [axis_label(t, s) for t, s in [(0.0, 25.0), (2.5, 2.5), (99.25, 0.25), (25000.0, 25000.0)]] == [
        "0",
        "2,5",
        "99,25",
        "25 000",
    ]


def test_supports_within_one_grid_cell_keep_exact_distances_ties_and_power():
    from types import SimpleNamespace

    def system(address, x, y, state="Stronghold", power="Fixture"):
        return SimpleNamespace(address=address, position=(x, y, 0.0), state=state, power=power)

    systems = {
        s.address: s
        for s in (
            system(10, -10, 0),
            system(20, 10, 0),
            system(30, 30, 0),
            system(40, 30.01, 0),
            system(45, 20.5, 0, "Fortified"),
            system(50, 0, 0, "Stronghold", "Other"),
            system(1, 0, 0, "Exploited"),
            system(2, 1, 0, "Exploited"),
        )
    }
    support = strategy.Support(systems, {"Fortified": 20.0, "Stronghold": 30.0})
    assert support.near((0, 0, 0), "Fixture") == [(10, 10), (20, 10), (30, 30)]
    assert support.near((1, 0, 0), "Fixture") == [(20, 9), (10, 11), (45, 19.5), (30, 29), (40, 29.01)]
    assert support.near((0, 0, 0), "Other") == [(50, 0)]
    assert support.supporters[1] == support.near((0, 0, 0), "Fixture")
