# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Règles Powerplay du minerai : même système, acquisition ; vaisseau par session ; engagement ; demande retranchée."""

from __future__ import annotations

import json
import sqlite3

from emerit import candidates as engine
from emerit import score, sheet, terms, trials
from emerit.app import present
from emerit.catalog import MINEABLE_COMMODITIES
from emerit.config import Settings
from emerit.observations import ops_from_journal_event
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _ago, _market, _ring, _station, _system
from tests.test_synthesis import _live
from tests.test_verdict import _twin


def test_mining_rules_come_from_the_rules_file() -> None:
    rules = RULES.mining_rules
    assert rules.undermining_same_system and rules.reinforcement_same_system
    assert rules.acquisition_source_states == ("Fortified", "Stronghold")
    assert rules.acquisition_range_ly == {"Fortified": 20.0, "Stronghold": 30.0}
    assert "beryllium" not in MINEABLE_COMMODITIES


def _row(event_id: int, stamp: str, event: str, payload: dict, address: int, system: str) -> dict:
    return {
        "event_id": event_id,
        "timestamp": stamp,
        "event": event,
        "system_address": address,
        "star_system": system,
        "payload": json.dumps({"timestamp": stamp, "event": event, **payload}),
    }


def test_deriver_tracks_ship_origin_and_rule(settings: Settings) -> None:
    deriver = trials.Deriver(settings, RULES)
    a = {
        "StarSystem": "Alpha",
        "SystemAddress": 1,
        "StarPos": [0, 0, 0],
        "ControllingPower": "Zemina Torval",
        "PowerplayState": "Exploited",
    }
    b = {**a, "StarSystem": "Beta", "SystemAddress": 2, "StarPos": [5, 0, 0]}
    events = [
        _row(1, "2026-09-15T10:00:00Z", "LoadGame", {"Ship": "Lakonminer", "ShipID": 23}, 1, "Alpha"),
        _row(2, "2026-09-15T10:01:00Z", "Location", {**a, "Docked": False}, 1, "Alpha"),
        _row(3, "2026-09-15T10:10:00Z", "MiningRefined", {"Type": "$platinum_name;"}, 1, "Alpha"),
        _row(4, "2026-09-15T10:11:00Z", "MiningRefined", {"Type": "$platinum_name;"}, 1, "Alpha"),
        _row(5, "2026-09-15T10:12:00Z", "MiningRefined", {"Type": "$gold_name;"}, 1, "Alpha"),
        _row(
            6,
            "2026-09-15T10:20:00Z",
            "Docked",
            {"StationName": "Alpha Port", "StationType": "Coriolis", "MarketID": 11},
            1,
            "Alpha",
        ),
        _row(
            7,
            "2026-09-15T10:21:00Z",
            "MarketSell",
            {"Type": "gold", "Count": 1, "SellPrice": 50000, "TotalSale": 50000, "AvgPricePaid": 0, "MarketID": 11},
            1,
            "Alpha",
        ),
        _row(
            8,
            "2026-09-15T10:21:03Z",
            "PowerplayMerits",
            {"Power": "Arissa Lavigny-Duval", "MeritsGained": 58, "TotalMerits": 0},
            1,
            "Alpha",
        ),
        _row(9, "2026-09-15T10:40:00Z", "FSDJump", b, 2, "Beta"),
        _row(
            10,
            "2026-09-15T10:50:00Z",
            "Docked",
            {"StationName": "Beta Port", "StationType": "Coriolis", "MarketID": 22},
            2,
            "Beta",
        ),
        _row(
            11,
            "2026-09-15T10:51:00Z",
            "MarketSell",
            {
                "Type": "platinum",
                "Count": 2,
                "SellPrice": 200000,
                "TotalSale": 400000,
                "AvgPricePaid": 0,
                "MarketID": 22,
            },
            2,
            "Beta",
        ),
        _row(
            12,
            "2026-09-15T10:51:04Z",
            "PowerplayMerits",
            {"Power": "Arissa Lavigny-Duval", "MeritsGained": 233, "TotalMerits": 0},
            2,
            "Beta",
        ),
    ]
    for row in events:
        deriver.feed(row)
    visits, sessions, sales, _goals = deriver.finish()
    assert sessions[0].ship == "lakonminer" and sessions[0].as_row()["ship"] == "lakonminer"
    gold, platinum = sales
    # vendu là où il a été extrait : la règle prévoit des mérites, reçus conformes à la loi du niveau sans pénalité
    # (≈ +0 % : 0,6768 × 50 × 1,15 × 1,5 = 58,4)
    assert gold.mined and gold.mined_here is True and gold.rule_expects == 1 and gold.merits == 58
    assert gold.expected_merits and abs(gold.merits / gold.expected_merits - 1) < 0.05
    assert present.sale_check(gold.as_row())[0] == present.DONE
    # vendu dans un autre système : la règle ne prévoit rien ; des mérites reçus l'infirmeraient
    assert platinum.mined_here is False and platinum.rule_expects == 0 and platinum.mined_system_address == 1
    assert platinum.merits == 233  # appariement par montant, indépendant de la règle
    state, text = present.sale_check(platinum.as_row())
    assert state == present.BAD and "règle infirmée" in text
    platinum.merits = None
    state, text = present.sale_check(platinum.as_row())
    assert state == present.DONE and "aucun mérite attendu" in text


def test_powerplay_event_records_pledge_rank_and_merits(conn: sqlite3.Connection, settings: Settings) -> None:
    event = {
        "timestamp": "2026-09-15T12:31:19Z",
        "event": "Powerplay",
        "Power": "A. Lavigny-Duval",
        "Rank": 32,
        "Merits": 231218,
        "TimePledged": 2644254,
    }
    for fn, args in ops_from_journal_event(
        event, source="journal", gateway_at=None, settings=settings, enforce_scope=False
    ):
        fn(conn, *args)
    assert repo.get_meta(conn, repo.PLEDGED_AT_META_KEY) == "2026-08-15T22:00:25Z"
    assert repo.get_meta(conn, repo.POWERPLAY_RANK_META_KEY) == "32"
    assert repo.get_meta(conn, repo.POWERPLAY_MERITS_META_KEY) == "231218"
    assert repo.get_meta(conn, "powerplay:power") == "Arissa Lavigny-Duval"


def test_calibration_uses_the_current_ship_and_ignores_pre_pledge_sales(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, docked, first_event_id, last_event_id)"
        " VALUES (1, 1, 'X', ?, ?, 'FSDJump', 1, '[]', 0, '[]', '[]', 1, 1)",
        (_ago(30), _ago(29)),
    )
    for session_id, (duration, tons, ship) in enumerate(
        ((1800, 20, "python"), (3600, 60, "python"), (2400, 30, "python"), (1000, 170, "lakonminer")), start=1
    ):
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, started_at, ended_at,"
            " end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour, ship, tools)"
            " VALUES (?, 1, 1, 'X', ?, ?, 'saut', ?, ?, '{}', 0, '{}', ?, ?, 'laser_medium')",
            (session_id, _ago(30), _ago(29), duration, tons, round(tons / (duration / 3600), 1), ship),
        )
    repo.set_meta(conn, repo.SHIP_META_KEY, "lakonminer")
    calibration = score.calibrate(conn, RULES)
    assert calibration.tons_per_hour == {"asteroid": 52.5} and calibration.ship is None  # une seule session Type-11
    for session_id in (5, 6):
        conn.execute(
            "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, started_at, ended_at,"
            " end_reason, duration_s, tons, refined, prospected, prospect_summary, tons_per_hour, ship, tools)"
            " VALUES (?, 1, 1, 'X', ?, ?, 'saut', 1200, 200, '{}', 0, '{}', 600.0, 'lakonminer', 'laser_medium')",
            (session_id, _ago(20), _ago(19)),
        )
    calibration = score.calibrate(conn, RULES)
    assert calibration.tons_per_hour == {"asteroid": 600.0} and calibration.ship == "lakonminer"
    assert calibration.session_samples == {"asteroid": 3}
    # ventes : celle d'avant l'engagement ne compte ni pour le lot ni pour le coefficient
    repo.set_meta(conn, repo.PLEDGED_AT_META_KEY, _ago(10))
    for sale_id, (sold_at, tons, total, merits, expects) in enumerate(
        ((_ago(12), 2, 100_000, 60, 1), (_ago(5), 4, 400_000, 203, 1), (_ago(4), 10, 1_000_000, 0, 0)), start=1
    ):
        conn.execute(
            "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, station_name, station_type, system_address,"
            " star_system, controlling_power, powerplay_state, pp_activity, commodity, tons, sell_price, total_sale,"
            " avg_price_paid, mined, merits, rule_expects) VALUES (?, ?, 1, ?, 'Port', 'Coriolis', 1, 'X',"
            " 'Zemina Torval', 'Exploited', 'undermining', 'platinum', ?, ?, ?, 0, 1, ?, ?)",
            (sale_id, 100 + sale_id, sold_at, tons, total // tons, total, merits, expects),
        )
    calibration = score.calibrate(conn, RULES)
    assert calibration.lot_samples == 2 and calibration.lot_tons == 7.0  # ventes d'après l'engagement seulement
    # la vente « règle 0 » n'apprend rien : une seule vente compte pour le rendement du système ; la loi, elle, ne
    # se recale que sur des ventes faites sous un relevé Standard/Standard
    assert calibration.system_samples == {1: 1} and calibration.merits_samples == 0


def test_own_sales_are_subtracted_from_the_observed_demand(conn: sqlite3.Connection, settings: Settings) -> None:
    """Observed local sales reduce the current demand and decay as the station replenishes it."""
    _twin(conn)
    _market(conn, 17001, "platinum", 213487, 279, 2)  # relevé il y a 2 h, demande 279 t
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, visit_id, sold_at, market_id, station_name, station_type, system_address,"
        " star_system, controlling_power, powerplay_state, pp_activity, commodity, tons, sell_price, total_sale,"
        " avg_price_paid, mined) VALUES (1, 100, 11, ?, 17001, 'Twin Port', 'Coriolis', 1700, 'Twin',"
        " 'Zemina Torval', 'Exploited', 'undermining', 'platinum', 87, 213487, 18573369, 0, 1)",
        (_ago(5 / 60),),  # vendu il y a cinq minutes
    )
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    platinum = next(o for o in twin.alternatives if o["commodity"] == "platinum")
    # cinq minutes sur les vingt-cinq du remplissage : quatre cinquièmes des 87 t manquent encore
    consumed = round(87 * (1 - 5 / 25))
    assert platinum["demand"] == 279 - consumed and platinum["demand_consumed"] == consumed
    plan = engine.sale_plan(conn, 1700, {"platinum": 100}, settings, RULES, twin, NOW)
    assert plan["items"][0]["best"]["demand"] == 279 - consumed and plan["items"][0]["best"]["sellable"] == 100
    # une demi-heure plus tard, la station s'est refaite : la demande relevée vaut de nouveau
    conn.execute("UPDATE sales SET sold_at = ? WHERE sale_id = 1", (_ago(0.5),))
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    platinum = next(o for o in twin.alternatives if o["commodity"] == "platinum")
    assert platinum["demand"] == 279 and not platinum.get("demand_consumed")


def test_limpets_do_not_stop_and_foreign_ore_earns_nothing(conn: sqlite3.Connection, settings: Settings) -> None:
    _twin(conn)
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "130")
    repo.set_meta(conn, repo.SHIP_META_KEY, "caspian")
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    guide = {"candidate": twin.as_row(), "system_address": 1700, "sale_plan": None}
    # soute pleine de limpets, sans minerai : pas de STOP, le vaisseau est nommé
    doc = present.synthesis(guide, _live(hold={}, cargo_count=130, ship="caspian"), RULES)
    assert doc.status != "STOP"
    assert doc.sections[0].blocks[0] == (
        "p",
        "Caspian : soute vide de minerai (130 limpets, qui remplissent la soute) ; 0 t libres sur 130",
    )
    # minerai extrait ailleurs : vendu sans mérites, le plan et la synthèse le disent
    plan = engine.sale_plan(conn, 1700, {"platinum": 87}, settings, RULES, twin, NOW, mined_here={"platinum": 30})
    item = plan["items"][0]
    assert item["foreign"] == 57 and item["best"]["sellable"] == 30 and item["leftover"] == 0
    guide["sale_plan"] = plan
    doc = present.synthesis(guide, _live(hold={"platinum": 87}, cargo_count=100), RULES)
    notes = [payload for kind, payload in doc.sections[0].blocks if kind == "note"]
    # d'où viennent les mérites de la table (lot B, tranche 4), puis le minerai d'ailleurs
    assert len(notes) == 2 and notes[1].startswith("Minerai extrait ailleurs, vendu ici sans mérites : ")
    banner = present.here_banner(guide, _live(hold={"platinum": 87}, cargo_count=100), RULES)
    assert banner is not None and banner["sale"] is not None
    assert "57 t extraites ailleurs, sans mérites ici" in banner["sale"]["tip"]


def test_a_rejected_commodity_says_which_ring_and_method_it_needs(conn: sqlite3.Connection, settings: Settings) -> None:
    """Gliese 9075 B, 17 septembre 2026 : « pourquoi la painite à 115 940 cr/t n'est pas recommandée ? »

    Parce que le système n'a aucun anneau métallique : au laser, la table communautaire ne donne la painite que
    là. Sur un anneau riche en métaux, elle n'est accessible qu'au cœur, méthode non activée. Le motif
    « anneaux glace,riche,roch » ne le disait pas ; il le dit maintenant.
    """
    _system(conn, 2500, "Sans Métal", "Li Yong-Rui", "Fortified", 20.0)
    _ring(conn, 2500, "Sans Métal", 5, "Sans Métal 3", [("Sans Métal 3 A Ring", "eRingClass_MetalRich")])
    _ring(conn, 2500, "Sans Métal", 9, "Sans Métal 8", [("Sans Métal 8 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 2500, "Sans Métal", 6, "Sans Métal 3 A Ring", {"painite": 1}, _ago(3), "eddn")
    _station(conn, 25001, 2500, "Sans Métal Port", "L")
    _market(conn, 25001, "painite", 115940, 3000, 2)
    _market(conn, 25001, "bromellite", 76859, 3000, 2)
    laser = engine.evaluate_one(conn, 2500, "Sans Métal", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # la bromellite, minable au laser sur l'anneau glacé, passe devant la painite deux fois plus chère
    assert laser.best_commodity == "bromellite"
    painite = next(o for o in laser.evidence["rejected"] if o["commodity"] == "painite")
    assert (
        painite["reason"] == "laser : il faut métal, anneaux glace,riche ; cœur possible sur riche, méthode non activée"
    )
    # le motif ne se répète pas dans la ligne des marchandises mises de côté : il est nommé une fois, avec ce qu'il
    # met de côté
    metal = terms.term("ring_class", "metallic", short=True)
    assert any(
        r.startswith(f"mis de côté : {commodity('painite')} 115940 (laser : il faut {metal}") for r in laser.reasons
    )
    # et la fiche ne propose pas le laser pour une painite qu'aucun anneau métallique ne porte
    doc = sheet.document(sheet.build(conn, laser, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    methods = {sheet.plain(row[0]): row[3] for row in table.rows}
    # la colonne dit comment toi tu l'atteins : le laser seul est évalué (D223, 6 octobre 2026)
    assert methods[commodity("bromellite")] == "laser"
    # la painite, qu'aucune méthode activée n'atteint ici, sort de la table et se dit en note
    assert commodity("painite") not in methods
    masked = next(p for kind, p in selling.blocks if kind == "note" and str(p).startswith("Masqués"))
    assert f"{commodity('painite')} : il faudrait cœur, méthode non activée" in sheet.plain(masked)
    # avec le cœur activé, la painite du hotspot redevient une cible
    core = engine.evaluate_one(conn, 2500, "Sans Métal", settings, RULES, now=NOW, methods=frozenset({"laser", "core"}))
    # La méthode dépend de la classe de l'anneau, même si une autre méthode est cochée.
    painite = next(o for o in core.alternatives if o["commodity"] == "painite")
    assert painite["method"] == "core" and painite["hotspot"]
    if core.best_commodity == "painite":
        assert core.best_method == "core" and core.best_hotspot
    core_only = engine.evaluate_one(conn, 2500, "Sans Métal", settings, RULES, now=NOW, methods=frozenset({"core"}))
    assert next(o for o in core_only.alternatives if o["commodity"] == "painite")["method"] == "core"
    laser_again = engine.evaluate_one(conn, 2500, "Sans Métal", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert any(o["commodity"] == "painite" for o in laser_again.evidence["rejected"])
