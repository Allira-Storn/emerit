# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Une règle affichée est une règle appliquée, sous sa condition : décision 4 (pénalités de déstabilisation) et incohérences I1
à I10 relevées entre les règles et les données (travail de la refonte, 27 septembre 2026)."""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
import tomllib
from datetime import timedelta
from importlib import resources

import pytest

from emerit import activities as activities_doc
from emerit import candidates as engine
from emerit import rules as rules_module
from emerit import sheet, terms
from emerit.app import present, views
from emerit.config import Settings
from emerit.powerplay import cycle_id, cycle_start, iso_utc
from emerit.storage import repo
from tests.test_candidates import NOW, RULES, _ago, _market, _res, _ring, _site, _station, _system


def _mining_system(
    conn: sqlite3.Connection,
    address: int,
    name: str,
    power: str | None,
    state: str,
    *,
    x: float = 0.0,
    population: int | None = 2_000_000,
    carrier: bool = False,
) -> None:
    """Un système minable : RES, anneau métallique listé, une station L qui achète la platine."""
    _system(conn, address, name, power, state, x=x)
    if population:
        repo.upsert_system(conn, address, name, x, 0.0, 0.0, _ago(1), population)
    _res(conn, address, "res_high", "eddn", 3)
    _ring(conn, address, name, 3, f"{name} 1", [(f"{name} 1 A Ring", "eRingClass_Metalic")])
    _site(conn, address, name, "1 A Ring", "High")
    _station(conn, address * 10 + 1, address, f"{name} Hub", "L")
    _market(conn, address * 10 + 1, "platinum", 200000, 3000, 2)
    if carrier:
        _station(conn, address * 10 + 2, address, f"{name} Carrier", "L", stronghold=True)


def _table_rows(section: sheet.Section) -> list[list[str]]:
    """Les lignes des tables d'une section, en texte brut (les termes du jeu y sont marqués pour leur infobulle)."""
    return [
        [sheet.plain(cell) for cell in row]
        for kind, payload in section.blocks
        if kind == "table"
        for row in payload.rows
    ]


# --- décision 4, I1 : les pénalités de sape ne pèsent qu'en sape -------------------------------------------------


def _penalty_world(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1001, "Bastion", settings.power, "Fortified", 0.0)  # ta ligne de front
    # un relevé dans un système rival, qui sert d'étalon aux estimations
    _system(conn, 2001, "Relevé", "Edmund Mahon", "Fortified", 100.0)
    repo.upsert_system(conn, 2001, "Relevé", 100.0, 0.0, 0.0, _ago(1), 1_000_000)
    _res(conn, 2001, "res_high", "eddn", 3)
    repo.set_system_penalties(conn, 2001, "Relevé", "standard", "very_high", 2958, _ago(2), None)
    _mining_system(conn, 2002, "Rival", "Edmund Mahon", "Fortified", x=200.0)
    _mining_system(conn, 1002, "Chez Moi", settings.power, "Fortified", x=10.0)
    _mining_system(conn, 1003, "Chez Moi Aussi", settings.power, "Exploited", x=12.0, population=20_000)


def test_sapping_penalties_are_neither_guessed_nor_counted_outside_undermining(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Décision 4 : primes et dons paient le même taux dans tous tes systèmes, quels que soient leur état et leur
    population ; la SSP et la BFP ne pèsent qu'en déstabilisation. Hors déstabilisation, Emerit ne les devine plus et ne les compte plus :
    la loi est celle du niveau sans pénalité (SSP et BFP Standard), et un fichier de règles qui la donnerait à un
    niveau pénalisé la verrait ramenée à ce niveau."""
    _penalty_world(conn, settings)
    rival = engine.evaluate_one(conn, 2002, "Rival", settings, RULES, now=NOW)
    assert rival.pp_activity == "undermining" and rival.penalties_apply
    assert rival.ssp_estimated == "standard" and rival.bfp_estimated == "very_high"  # deviné, compté en sape
    home = engine.evaluate_one(conn, 1002, "Chez Moi", settings, RULES, now=NOW)
    assert home.pp_activity == "reinforcement" and not home.penalties_apply
    assert home.ssp_estimated is None and home.bfp_estimated is None and home.penalty_readings == 0
    penalty = (home.merit_score or {})["penalty"]
    # la loi du fichier est celle du niveau sans pénalité : hors sape, rien à retirer ni à ajouter
    assert RULES.score.merits_coefficient_penalties == "standard:standard"
    assert penalty["value"] == 1.0
    assert penalty["source"] == "règles" and home.score_confidence in (None, "C")
    assert penalty["detail"] == "pénalités de déstabilisation : sans objet ici (renforcement)"
    # un fichier de règles dont la loi est donnée en SSP Standard / BFP Very High (celle livrée jusqu'au 30/09/2026) :
    # sans pénalité, la BFP Very High se retire, et le même système vaut pareil
    from dataclasses import replace

    from emerit import score

    halved = replace(
        RULES,
        score=replace(
            RULES.score,
            merits_coefficient=RULES.score.merits_coefficient * RULES.score.penalties["bfp"]["very_high"],
            merits_coefficient_penalties="standard:very_high",
        ),
    )
    ours = score.Context(activity="reinforcement")
    lifted = score.penalty_factor(ours, score.Calibration(), halved)
    assert lifted.value == round(1.0 / RULES.score.penalties["bfp"]["very_high"], 3) == 2.0
    assert lifted.detail.startswith(
        "pénalités de déstabilisation : sans objet ici (renforcement) ; loi ramenée au niveau"
    )
    assert lifted.value * halved.score.merits_coefficient == penalty["value"] * RULES.score.merits_coefficient
    # un Fortifié et un Exploité à toi paient pareil : plus de SSP devinée d'après l'état ou la population
    small = engine.evaluate_one(conn, 1003, "Chez Moi Aussi", settings, RULES, now=NOW)
    assert (small.merit_score or {})["penalty"]["value"] == penalty["value"]
    assert home.evidence["best_merits_per_ton"] == small.evidence["best_merits_per_ton"]
    # un relevé d'avant (le système a changé de main) reste lisible, sans peser
    repo.set_system_penalties(conn, 1002, "Chez Moi", "high", "high", 2958, _ago(2), None)
    again = engine.evaluate_one(conn, 1002, "Chez Moi", settings, RULES, now=NOW)
    assert again.ssp == "high" and again.bfp == "high" and not again.penalties_apply
    assert (again.merit_score or {})["penalty"]["value"] == penalty["value"]
    assert "pénalités de déstabilisation : sans objet ici (renforcement)" in engine.context_text(again.as_row())


def test_the_penalty_form_and_column_follow_the_effect(conn: sqlite3.Connection, settings: Settings) -> None:
    """L'écran Ici ne propose le formulaire qu'en déstabilisation ; ailleurs « Pénalités de déstabilisation : sans objet ici », avec le
    relevé ancien lisible ; la colonne des Destinations écrit « – », la fiche ne réclame plus de relevé."""
    _penalty_world(conn, settings)
    repo.set_system_penalties(conn, 1002, "Chez Moi", "high", "high", 2958, iso_utc(NOW - timedelta(days=3)), None)
    home = engine.evaluate_one(conn, 1002, "Chez Moi", settings, RULES, now=NOW).as_row()
    rival = engine.evaluate_one(conn, 2002, "Rival", settings, RULES, now=NOW).as_row()
    assert not present.penalty_form_offered(home) and present.penalty_form_offered(rival)
    assert present.penalty_form_offered({})  # effet inconnu : le formulaire reste
    info = present.penalties_info_text(home, NOW)
    assert info.startswith(
        "Pénalités de déstabilisation : sans objet ici (renforcement) ; relevé ancien, hors du score :"
    )
    assert (
        f"SSP {terms.term('penalty_level', 'high')} / BFP {terms.term('penalty_level', 'high')}" in info
        and "lis le panneau" not in info
    )
    unoccupied = {"pp_activity": "acquisition", "penalties_apply": False}
    assert present.penalties_info_text(unoccupied, NOW) == "Pénalités de déstabilisation : sans objet ici (acquisition)"
    assert present.penalties_text(home) == "–" and present.penalties_text(rival).startswith("~")
    tip = present.candidate_tooltips(home, RULES, NOW)[present.COLUMN_INDEX["penalties"]] or ""
    assert (
        tip.startswith("Pénalités de déstabilisation : sans objet ici (renforcement)")
        and "déduit de tes relevés" not in tip
    )
    # la fiche : plus de demande de relevé chez toi, le relevé ancien dit hors du score
    doc = sheet.document(
        sheet.build(conn, engine.Candidate(**_fields(home)), NOW, settings=settings, rules=RULES), settings, RULES, NOW
    )
    effect = sheet.plain(dict(doc.facts)["Effet"])  # sans les marques des termes du jeu
    assert (
        f"pénalités de déstabilisation : sans objet ici (renforcement), relevé ancien hors du score (SSP {terms.term('penalty_level', 'high')}"
        in effect
    )
    assert "non relevées" not in effect


def _fields(row: dict) -> dict:
    """Les champs d'un `Candidate` depuis sa ligne (`as_row` aplatit la dataclasse et ajoute `evidence`)."""
    names = {f.name for f in dataclasses.fields(engine.Candidate)}
    return {key: value for key, value in row.items() if key in names}


def test_sapping_penalty_filters_ignore_rows_outside_undermining(conn: sqlite3.Connection, settings: Settings) -> None:
    """Les filtres « SSP max » et « BFP max » ignorent une ligne hors déstabilisation (elle passe), en Python comme en SQL ; le
    tri sur la colonne la range avec les valeurs absentes."""
    home = engine.Candidate(
        system_address=1,
        system_name="Chez Moi",
        status="à vérifier",
        controlling_power=settings.power,
        powerplay_state="Fortified",
        pp_activity="reinforcement",
        penalties_apply=False,
        ssp="very_high",
        bfp="high",
    )
    rival = engine.Candidate(
        system_address=2,
        system_name="Rival",
        status="à vérifier",
        controlling_power="Edmund Mahon",
        powerplay_state="Fortified",
        pp_activity="undermining",
        ssp="very_high",
        bfp="high",
    )
    light = dataclasses.replace(rival, system_address=3, system_name="Léger", ssp="standard", bfp="standard")
    engine.store(conn, settings, [home, rival, light], {"trigger": "test"})
    rows = views.candidates_view(conn)["rows"]
    F = present.CandidateFilter  # noqa: N806
    for spec in (F(ssp_max="standard"), F(bfp_max="moderate")):
        kept = [r["system_name"] for r in present.sort_rows(present.filter_candidates(rows, spec=spec, now=NOW))]
        page = views.candidates_page(conn, spec, present.DEFAULT_SORT, 100, now=NOW)
        assert kept == [r["system_name"] for r in page["rows"]]
        assert sorted(kept) == ["Chez Moi", "Léger"]
    sort = (("penalties", False),)
    expected = [r["system_name"] for r in present.sort_rows(rows, sort)]
    assert expected == ["Léger", "Rival", "Chez Moi"]  # sans objet : avec les absents, en fin de liste
    assert [r["system_name"] for r in views.candidates_page(conn, F(), sort, 100, now=NOW)["rows"]] == expected


# --- I2 et I3 : le carrier forteresse ----------------------------------------------------------------------------


def test_your_own_stronghold_carrier_never_excludes_your_system(conn: sqlite3.Connection, settings: Settings) -> None:
    """I2 : le carrier d'un de tes Strongholds est le tien ; il n'annule que la déstabilisation de ses ennemis."""
    _mining_system(conn, 1100, "Mon Bastion", settings.power, "Stronghold", carrier=True)
    home = engine.evaluate_one(conn, 1100, "Mon Bastion", settings, RULES, now=NOW)
    assert home.carrier_status == "présent" and home.status != "exclu"
    assert not home.evidence.get("carrier_blocks") and engine.mining_block(home.as_row()) is None
    assert any(
        r.startswith("Porte-vaisseaux de forteresse de ta puissance : il n'annule que la déstabilisation")
        for r in home.reasons
    )
    # sans carrier connu, rien à vérifier sur place à son sujet chez toi
    _mining_system(conn, 1101, "Autre Bastion", settings.power, "Stronghold", x=80.0)
    other = engine.evaluate_one(conn, 1101, "Autre Bastion", settings, RULES, now=NOW)
    assert other.carrier_status == "sans objet"
    assert not any("absence de Porte-vaisseaux de forteresse" in item for item in other.checklist)


def test_a_hostile_carrier_cancels_activities_one_by_one(conn: sqlite3.Connection, settings: Settings) -> None:
    """I3 : le catalogue dit ce qui résiste au carrier d'une autre puissance (« Tuer des vaisseaux de puissance »,
    « Piratage d'holo-écrans », les primes contre Archon Delaine) ; le reste est annulé, activité par activité, et le
    système reste une destination au lieu d'être écarté en bloc."""
    proof = {a.key for a in RULES.carrier_proof_activities()}
    assert proof == {"bounty_hunting", "holoscreen_hacking", "power_kills"}
    _mining_system(conn, 1200, "Forteresse", "Aisling Duval", "Stronghold", carrier=True)
    fortress = engine.evaluate_one(conn, 1200, "Forteresse", settings, RULES, now=NOW)
    assert fortress.carrier_status == "présent" and fortress.status != "exclu"
    labels = [f"« {terms.term('activity', key)} »" for key in ("holoscreen_hacking", "power_kills")]
    assert (
        f"Porte-vaisseaux de forteresse d'Aisling Duval connu : en déstabilisation, seules {labels[0]} et {labels[1]} y paient encore"
        in fortress.reasons
    )
    scores = {s["key"]: s for s in fortress.activity_scores}
    assert scores["sell_mined_resources"]["blocked"] == engine.CARRIER_BLOCK
    assert scores["sell_mined_resources"]["merits_per_hour"] is None
    assert scores["sell_mined_resources"]["detail"] == "⊘ le Porte-vaisseaux de forteresse d'Aisling Duval l'annule ici"
    assert scores["commit_crimes"]["blocked"] == engine.CARRIER_BLOCK  # annulée : le catalogue ne la sauve pas
    assert "power_kills" in scores and not scores["power_kills"].get("blocked")
    # le minage ne compte plus nulle part : ni score, ni mérites par tonne, ni vente, ni point à vérifier
    assert (fortress.merit_score or {})["merits_per_hour"] is None
    assert fortress.evidence["best_merits_per_ton"] is None
    assert not any("teneur" in item or "prix" in item for item in fortress.checklist)
    plan = engine.sale_plan(conn, 1200, {"platinum": 40}, settings, RULES, fortress, NOW)
    assert plan["total_merits"] == 0 and plan["source"].startswith(
        "minage sans mérite ici (le Porte-vaisseaux de forteresse"
    )
    # une activité annulée n'est jamais retenue, même cochée seule avec d'autres sans chiffre
    assert engine.choose_activity(fortress.activity_scores, frozenset({"sell_mined_resources"})) is None
    best = engine.choose_activity(fortress.activity_scores, frozenset({"sell_mined_resources", "power_kills"}))
    assert best is not None and best["key"] == "power_kills"
    # l'écran Ici dit « À ÉVITER » pour le minage, jamais CONTINUER sur l'anneau où tu es
    row = fortress.as_row()
    live = {"session": {"body_name": "Forteresse 1 A Ring", "prospected": 0}, "visit": {"res_drops": []}}
    stop = "minage sans mérite ici (le Porte-vaisseaux de forteresse d'Aisling Duval l'annule ici)"
    guide = {"candidate": row, "system_address": 1200, "sale_plan": plan}
    here = {**live, "system_address": 1200, "hold": {}, "cargo_count": 0}
    banner = present.here_banner(guide, here, RULES)
    assert banner is not None and banner["text"] == f"À ÉVITER : {stop}"
    synthesis = present.synthesis(guide, here, RULES)
    assert synthesis.status == "EXCLU" and dict(synthesis.facts)["Verdict"] == f"À ÉVITER : {stop}"
    targets = sheet.section_by_key(synthesis, "targets_here")
    assert targets is not None and targets.blocks == [("p", f"aucune : {stop}")]
    # chez Archon Delaine, la chasse aux primes résiste aussi
    delaine = engine.carrier_text(RULES, "Archon Delaine")
    assert f"« {terms.term('activity', 'bounty_hunting')} »" in delaine


def test_the_sheet_says_what_the_carrier_does_here(conn: sqlite3.Connection, settings: Settings) -> None:
    """I2 et I3 : la fiche et l'infobulle de la colonne Fortress disent ce que l'évaluation a compté, jamais
    « système écarté » d'un système qu'elle recommande : le tien ne gêne pas ton renforcement, celui de l'adversaire
    laisse payer ce qui lui résiste, et seul un système écarté l'est « par règle »."""
    _mining_system(conn, 1100, "Mon Bastion", settings.power, "Stronghold", carrier=True)
    _mining_system(conn, 1200, "Forteresse", "Aisling Duval", "Stronghold", x=80.0, carrier=True)
    _mining_system(conn, 1300, "Désert", "Aisling Duval", "Stronghold", x=160.0, population=None, carrier=True)
    labels = [f"« {terms.term('activity', key)} »" for key in ("holoscreen_hacking", "power_kills")]
    expected = {
        "Mon Bastion": ("à vérifier", "le tien, qui ne gêne pas ton renforcement"),
        "Forteresse": ("recommandable", f"en déstabilisation, seules {labels[0]} et {labels[1]} y paient encore"),
        "Désert": ("exclu", "système écarté par règle"),
    }
    for address, name in ((1100, "Mon Bastion"), (1200, "Forteresse"), (1300, "Désert")):
        candidate = engine.evaluate_one(conn, address, name, settings, RULES, now=NOW)
        status, effect = expected[name]
        assert (candidate.carrier_status, candidate.status) == ("présent", status), name
        doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
        fortress = dict(doc.facts)["Porte-vaisseaux de forteresse"]
        assert fortress.startswith("présent (") and fortress.endswith(f" : {effect}"), name
        tips = present.candidate_tooltips(candidate.as_row(), RULES, NOW)
        assert f"Porte-vaisseaux de forteresse connu ici : {effect}." in tips, name
        assert name == "Désert" or not any("écarté" in str(tip) for tip in tips), name


def test_the_followed_factions_jurisdiction_greys_out_what_would_hurt_it(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Décision 6 : dans un système rival que contrôle la faction suivie, « Commettre des crimes » (ses policiers et
    ses vaisseaux) et le piratage de son port sont écartés sans être annulés : ils gardent leur ligne, grisée, avec
    leur motif, et ne sont jamais retenus ; les agents de puissance restent chiffrés. Chez un autre propriétaire de
    port, les holo-écrans reviennent."""
    vale = "M.A. Faction Corp."
    _mining_system(conn, 1600, "Chez Vale", "Li Yong-Rui", "Exploited")
    conn.execute("UPDATE systems SET controlling_faction = ? WHERE system_address = 1600", (vale,))
    conn.execute(
        "INSERT INTO stations (market_id, system_address, star_system, station_name, station_type, is_carrier,"
        " is_stronghold_carrier, first_seen_at, last_seen_at, last_source, controlling_faction)"
        " VALUES (16003, 1600, 'Chez Vale', 'Vale Orbis', 'Orbis', 0, 0, ?, ?, 'journal', ?)",
        (_ago(2), _ago(2), vale),
    )
    repo.set_system_factions(conn, 1600, [{"name": vale, "influence": 0.4, "state": "None"}], _ago(2), "eddn")
    repo.set_squadron_state(conn, {"faction": "MA Faction Corp"})  # saisie sans ponctuation, retrouvée localement
    everything = frozenset(RULES.activities)
    vale_system = engine.evaluate_one(conn, 1600, "Chez Vale", settings, RULES, now=NOW, activities=everything)
    assert vale_system.evidence["jurisdiction"] == {"faction": vale, "system": True, "port": True}
    scores = {s["key"]: s for s in vale_system.activity_scores}
    for key in ("commit_crimes", "holoscreen_hacking"):
        assert scores[key]["avoided"] == engine.FOLLOWED_FACTION_AVOID and not scores[key].get("blocked")
    assert scores["commit_crimes"]["detail"].startswith(
        "écartée ici : les victimes seraient la police ou les vaisseaux de M.A. Faction Corp."
    )
    assert scores["holoscreen_hacking"]["detail"].startswith("écartée ici : le port appartient à M.A. Faction Corp.")
    assert "avoided" not in scores["power_kills"] and "avoided" not in scores["sell_mined_resources"]
    # les agents de puissance restent, toujours avec l'avertissement, en tête de leur détail
    assert scores["power_kills"]["detail"].startswith(
        "⚠ M.A. Faction Corp. fait la loi ici : ne tire que sur les agents de Li Yong-Rui, jamais sur la police ni sur"
        " ses vaisseaux"
    )
    assert "fait la loi" not in scores["sell_mined_resources"]["detail"]
    # jamais retenue, même cochée seule ; la ligne choisie est une autre
    assert engine.choose_activity(vale_system.activity_scores, frozenset({"commit_crimes"})) is None
    assert vale_system.best_activity not in ("commit_crimes", "holoscreen_hacking")
    # la fiche les garde lisibles, grisées, après ce qui compte
    section = sheet._score_section({}, None, vale_system.activity_scores, vale_system.chosen_activities)
    table = next(payload for kind, payload in section.blocks if kind == "table")
    muted = {sheet.plain(table.rows[i][0]) for i in table.muted}
    assert muted == {terms.term("activity", "commit_crimes"), terms.term("activity", "holoscreen_hacking")}
    assert min(table.muted) > 0  # la première ligne, celle du score, n'est jamais une écartée
    rendered = sheet._html_table(table, sheet.HTML_COLORS)
    # grisée, et le nom de l'activité porte l'autre client en infobulle
    head = f'color:{sheet.HTML_COLORS["muted"]}; padding:2px 6px"><span title='
    assert head in rendered and terms.term("activity", "commit_crimes") in rendered
    # un port d'une autre faction : le piratage y reste possible ; les crimes restent écartés
    conn.execute("UPDATE stations SET controlling_faction = 'Autre' WHERE market_id = 16003")
    other_port = engine.evaluate_one(conn, 1600, "Chez Vale", settings, RULES, now=NOW, activities=everything)
    others = {s["key"]: s for s in other_port.activity_scores}
    assert "avoided" not in others["holoscreen_hacking"] and others["commit_crimes"]["avoided"]
    # sans faction suivie, rien n'est écarté
    repo.set_squadron_state(conn, {"faction": ""})
    plain = engine.evaluate_one(conn, 1600, "Chez Vale", settings, RULES, now=NOW, activities=everything)
    assert "jurisdiction" not in plain.evidence
    assert not any(s.get("avoided") for s in plain.activity_scores)


def test_the_followed_faction_rule_lives_in_the_rules_file() -> None:
    """La règle de la victime est écrite dans le fichier de règles, sourcée, activité par activité : une valeur
    inconnue y est une faute de frappe, jamais « rien »."""
    crimes, kills, screens = (RULES.activities[k] for k in ("commit_crimes", "power_kills", "holoscreen_hacking"))
    assert (crimes.followed_faction, crimes.followed_faction_owner) == ("avoid", "system")
    assert (kills.followed_faction, kills.followed_faction_owner) == ("warn", "system")
    assert (screens.followed_faction, screens.followed_faction_owner) == ("avoid", "port")
    for activity in (crimes, kills, screens):
        assert "{faction}" in activity.followed_faction_reason and "2026" in activity.followed_faction_source
    assert not RULES.activities["bounty_hunting"].followed_faction  # une activité légale n'est pas touchée
    assert "Law & Disorder" in RULES.followed_faction_note  # provisoire, et la fiche le dit
    assert all(not kills.is_crime(effect) for effect in ("undermining", "acquisition", "reinforcement"))
    assert kills.followed_conduct("undermining", system=True, port=False) == "warn"
    with pytest.raises(ValueError, match="followed_faction"):
        rules_module._activities({"activities": {"x": {"followed_faction": "éviter"}}})


def test_a_carrier_system_where_nothing_resists_stays_excluded(conn: sqlite3.Connection, settings: Settings) -> None:
    """Sans population ni port orbital, rien de ce qui résiste au carrier n'est possible : le système est écarté,
    et la cause le dit."""
    _mining_system(conn, 1300, "Désert", "Aisling Duval", "Stronghold", population=None, carrier=True)
    desert = engine.evaluate_one(conn, 1300, "Désert", settings, RULES, now=NOW)
    assert desert.status == "exclu"
    assert desert.evidence["exclusion"] == (
        engine.carrier_text(RULES, "Aisling Duval") + ", et aucune n'est possible ici"
    )


# --- I4 : les systèmes inoccupés et le périmètre d'Emerit --------------------------------------------------------


def test_unoccupied_systems_are_scored_where_an_activity_pays(conn: sqlite3.Connection, settings: Settings) -> None:
    """I4 : un système inoccupé où la chasse aux primes paie n'est plus écarté « hors périmètre ». Son minage se
    chiffre depuis un appui de ta puissance (2 octobre 2026) ; sans appui à portée, il reste annulé, avec son motif, la
    règle du jeu citée d'après le fichier."""
    _mining_system(conn, 1400, "Libre", None, "Unoccupied")
    free = engine.evaluate_one(conn, 1400, "Libre", settings, RULES, now=NOW)
    assert free.pp_activity == "acquisition" and free.status != "exclu"
    ranges = RULES.mining_rules.acquisition_range_ly
    text = engine.acquisition_text(RULES)
    assert (
        f"un système de ta puissance, un Consolidé à {ranges['Fortified']:g} AL au plus ou un Défendu"
        f" à {ranges['Stronghold']:g} AL au plus."
    ) in text
    assert "Une vente depuis un appui Consolidé a été observée." in text
    assert "La portée maximale reste à vérifier." in text
    assert "Fortified" not in text and "Stronghold" not in text
    assert (
        "Aucun mérite n’est attendu pour le minerai extrait ici, ce qui reste à mesurer." in text
        and text in free.reasons
    )
    scores = {s["key"]: s for s in free.activity_scores}
    # aucun système de ta puissance à portée : le minage reste annulé, et le motif dit pourquoi
    assert scores["sell_mined_resources"]["blocked"] == engine.ACQUISITION_MINING_BLOCK
    assert "aucun Consolidé à 20 AL ni Défendu à 30 AL connu" in scores["sell_mined_resources"]["detail"]
    assert "acquisition_source" not in free.evidence
    assert "bounty_hunting" in scores and not scores["bounty_hunting"].get("blocked")
    assert (free.merit_score or {})["merits_per_hour"] is None and free.evidence["best_merits_per_ton"] is None
    assert not any("teneur" in item for item in free.checklist)  # rien à vérifier pour un minage qui ne paie pas
    row = free.as_row()
    assert "acquisition (minerai d'un appui, aucun chiffrable)" in engine.context_text(row)
    assert "pénalités de déstabilisation : sans objet ici (acquisition)" in engine.context_text(row)
    # la règle du jeu suit le fichier : d'autres portées, une autre phrase
    wider = dataclasses.replace(
        RULES,
        mining_rules=dataclasses.replace(
            RULES.mining_rules, acquisition_range_ly={"Fortified": 25.0, "Stronghold": 35}
        ),
    )
    assert "un Consolidé à 25 AL au plus ou un Défendu à 35 AL au plus" in engine.acquisition_text(wider)


# --- I6 : toute valeur de pénalité citée vient du fichier ----------------------------------------------------------


def test_every_sentence_quoting_a_penalty_value_reads_the_rules_file(settings: Settings) -> None:
    """I6 : trois valeurs de la BFP Very High circulaient (0,50 au fichier, « au moins 30 % », « au plus 0,70 ») ;
    toute phrase qui cite un multiplicateur de pénalité le lit désormais dans le fichier de règles."""
    ssp, bfp = present.ssp_definition(RULES), present.bfp_definition(RULES)
    assert (
        f"{terms.term('penalty_level', 'high')} ×0,667" in ssp
        and f"{terms.term('penalty_level', 'very_high')} ×0,62" in ssp
        and "Elle ne pèse qu'en déstabilisation." in ssp
    )
    assert (
        f"{terms.term('penalty_level', 'very_high')} ×0,5" in bfp
        and "au moins 30 %" not in bfp
        and "au plus 0,70" not in bfp
    )
    help_text = present.candidate_column_help(RULES)[present.COLUMN_INDEX["penalties"]]
    assert (
        f"{terms.term('penalty_level', 'very_high')} ×0,5" in help_text
        and "2/3" not in help_text
        and "au plus 0,70" not in help_text
    )
    # d'autres valeurs au fichier, d'autres phrases : rien n'est recopié à la main
    table = {"ssp": {"standard": 1.0, "very_high": 0.7}, "bfp": {"standard": 1.0, "very_high": 0.4}}
    other = dataclasses.replace(RULES, score=dataclasses.replace(RULES.score, penalties=table))
    very_high = terms.term("penalty_level", "very_high")
    assert f"{very_high} ×0,7" in present.ssp_definition(other) and f"{very_high} ×0,4" in present.bfp_definition(other)
    doc = activities_doc.rules_document(other, settings)
    rows = [row for section in doc.sections for row in _table_rows(section)]
    # les noms des pénalités du panneau du client (D219), leur sigle d'Emerit entre parenthèses
    ssp_row = next(r for r in rows if r[0] == "Pénalité de force du système (SSP)")
    bfp_row = next(r for r in rows if r[0] == "Pénalité au-delà de la ligne de front (BFP)")
    undermining = terms.term("effect", "undermining")
    assert ssp_row[1] == undermining and ssp_row[2] == "jusqu'à ×0,7" and bfp_row[2] == "jusqu'à ×0,4"
    carrier_row = next(r for r in rows if r[0] == terms.term("item", "stronghold_carrier"))
    kills = terms.term("activity", "power_kills")  # le terme du client garde sa forme au milieu d'une phrase
    assert carrier_row[3].startswith("oui, activité par activité") and kills in carrier_row[2]


# --- I7 et I8 : « Règles retenues ici » ne montre que les facteurs de l'activité retenue --------------------------


def _row(best: str, **extra: object) -> dict:
    row = {
        "system_name": "Aster 42",
        "controlling_power": "Li Yong-Rui",
        "powerplay_state": "Exploited",
        "pp_activity": "undermining",
        "bonus": 0.15,
        "vulnerability": 1.0,
        "ethos": 1.0,
        "penalties_apply": True,
        "sales_ratio": 0.8,
        "sales_samples": 4,
        "chosen_activities": ["power_kills", "sell_mined_resources"],
        "best_activity": best,
        "activity_scores": [
            {
                "key": "power_kills",
                "label": "Tuer des vaisseaux de puissance",
                "merits_per_hour": 9148.1 if best == "power_kills" else 10.0,
                "confidence": "A",
                "source": "measured",
                "detail": "460 mérites par kill ici",
            },
            {
                "key": "sell_mined_resources",
                "label": "Vendre du minerai extrait",
                "merits_per_hour": 7552.2 if best == "power_kills" else 20000.0,
                "confidence": "C",
                "detail": "chaîne complète du minage",
            },
        ],
    }
    if best == "sell_mined_resources":
        row["activity_scores"].reverse()
    row.update(extra)
    return row


def test_retained_rules_only_show_the_retained_activity(settings: Settings) -> None:
    """I7 : à Aster 42, l'activité retenue est « Tuer des vaisseaux de puissance » ; la table ne cite plus les
    pénalités sondées par les dons ni le rendement des ventes, qui ne comptent que pour le minage, et cite l'éthos
    d'Arissa pour les kills en déstabilisation, déjà compris dans l'unité mesurée ici."""
    evidence = {"merit_score": {"penalty": {"value": 2.243, "source": "toi", "detail": "sondé par tes dons ici"}}}
    kills = _table_rows(sheet._applied_section(_row("power_kills"), evidence, RULES, settings))
    labels = [row[0] for row in kills]
    assert labels[0] == "Activité retenue" and kills[0][1].startswith(terms.term("activity", "power_kills"))
    assert "Pénalités du système" not in labels and "Rendement mesuré ici" not in labels
    ethos = next(row for row in kills if row[0] == "Éthos de ta puissance")
    assert RULES.ethos(settings.power, "undermining", "power_kills") == 1.5
    assert ethos[1] == "×1,5" and ethos[2] == "liste communautaire ; déjà compris dans ta mesure ici"
    # le minage retenu : ses facteurs à lui, et eux seuls
    mining = _table_rows(sheet._applied_section(_row("sell_mined_resources"), evidence, RULES, settings))
    labels = [row[0] for row in mining]
    assert "Pénalités du système" in labels and "Rendement mesuré ici" in labels
    assert "Éthos de ta puissance" not in labels  # Arissa ne favorise pas la vente de minerai en sape
    minerai = next(row for row in mining if row[0] == "Minerai")
    assert minerai[2] == "Règle du jeu vérifiée sur des ventes de minerai."  # I9


def test_the_retained_kills_carry_the_jurisdiction_warning(settings: Settings) -> None:
    """Décision 6 : à Aster 42, tenue par la faction suivie, « Tuer des vaisseaux de puissance » reste retenue, toujours
    avec l'avertissement : en tête des règles retenues de la fiche et sous le verdict de l'écran Ici, avec une ligne
    « Faction suivie » qui cite ses sources et sa réserve. Chez ta puissance, abattre un agent ennemi est légal : rien."""
    evidence = {"jurisdiction": {"faction": "Survey Union.", "system": True, "port": False}}
    warning = (
        "⚠ Survey Union. fait la loi ici : ne tire que sur les agents de Li Yong-Rui, jamais sur la police ni sur ses"
        " vaisseaux."
    )
    kills = sheet._applied_section(_row("power_kills"), evidence, RULES, settings)
    assert kills.blocks[0] == ("strong", warning)
    rule = next(row for row in _table_rows(kills) if row[0] == "Faction suivie")
    assert rule[1] == warning
    assert "réputation" in rule[2] and "stable après 18" in rule[2]
    assert "Law & Disorder" in rule[2] and "décembre 2026" in rule[2]
    # le minage retenu ne porte pas l'avertissement ; la règle de la faction suivie garde sa ligne
    mining = sheet._applied_section(_row("sell_mined_resources"), evidence, RULES, settings)
    assert ("strong", warning) not in mining.blocks
    assert any(row[0] == "Faction suivie" for row in _table_rows(mining))
    home = sheet._applied_section(_row("power_kills", pp_activity="reinforcement"), evidence, RULES, settings)
    assert ("strong", warning) not in home.blocks
    assert not any(row[0] == "Faction suivie" for row in _table_rows(home))
    # l'écran Ici, où le joueur est sur place : juste sous le verdict, en gras
    candidate = {**_row("power_kills"), "evidence": evidence, "status": "recommandable"}
    synthesis = present.synthesis({"candidate": candidate}, {}, RULES)
    assert synthesis is not None and tuple(synthesis.facts[1]) == (present.FOLLOWED_FACT, warning)
    assert any(fact.key == "followed" and fact.strong for fact in synthesis.facts)
    plain = present.synthesis({"candidate": {**candidate, "evidence": {}}}, {}, RULES)
    assert plain is not None and present.FOLLOWED_FACT not in dict(plain.facts)


def test_ethos_is_never_stored_as_vulnerability(conn: sqlite3.Connection, settings: Settings) -> None:
    """I8 : en renforcement chez Zemina Torval, l'éthos de la vente de minerai (×1,5) a son propre champ et une seule
    ligne, sous son nom ; la vulnérabilité reste à 1 (elle ne vaut que contre la puissance visée)."""
    torval = dataclasses.replace(settings, power="Zemina Torval")
    _mining_system(conn, 1500, "Torval Home", "Zemina Torval", "Fortified")
    _mining_system(conn, 1501, "Arissa Home", settings.power, "Fortified", x=5.0)
    home = engine.evaluate_one(conn, 1500, "Torval Home", torval, RULES, now=NOW)
    assert home.pp_activity == "reinforcement" and home.vulnerability == 1.0
    assert home.ethos == RULES.ethos("Zemina Torval", "reinforcement") == 1.5
    merit = home.merit_score or {}
    assert merit["ethos"] == 1.5 and merit["vulnerability"] == 1.0
    assert "éthos de ta puissance pour la vente de minerai ×1,5" in merit["merits_per_ton"]["detail"]
    arissa = engine.evaluate_one(conn, 1501, "Arissa Home", settings, RULES, now=NOW)
    assert arissa.ethos == 1.0
    ratio = merit["merits_per_ton"]["value"] / (arissa.merit_score or {})["merits_per_ton"]["value"]
    assert abs(ratio - 1.5) < 0.01  # même loi, même pénalité (sans objet) : l'éthos seul les sépare
    rows = _table_rows(sheet._applied_section(home.as_row(), home.as_row()["evidence"], RULES, torval))
    labels = [row[0] for row in rows]
    assert labels.count("Éthos de ta puissance") == 1 and "Vulnérabilité de la cible" not in labels


def _strings(node: object):
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def test_shipped_rules_identify_the_evidence_separately_from_personal_measurements(settings: Settings) -> None:
    """A new installation quotes the evidence independently of its own journals."""
    text = (resources.files("emerit") / "data" / "game_rules.toml").read_text(encoding="utf-8")
    shipped = list(_strings(tomllib.loads(text)))
    assert not [s for s in shipped if re.search(r"\btes\b", s)]
    assert all("journaux" in source for source in (RULES.score.source, RULES.score.penalties_source))
    assert "146 des 147" in RULES.activities["bounty_hunting"].rate_source
    assert not [s for s in shipped if re.search(r"(?:de l['’]auteur|work[/\\]|\d{2}:\d{2}:\d{2})", s, re.I)]
    terms_table = (resources.files("emerit") / "data" / "game_terms.toml").read_text(encoding="utf-8")
    for field in _strings(tomllib.loads(terms_table)):
        assert not re.search(r"(?:de l['’]auteur|work[/\\]|\d{2}:\d{2}:\d{2}Z)", field, re.I)
    doc = activities_doc.rules_document(RULES, settings)
    rendered = json.dumps([_table_rows(section) for section in doc.sections], ensure_ascii=False)
    assert "Fil « Powerplay 2.0 Activities » et vérification sur 752 primes dans les journaux du jeu." in rendered
    for phrase in ("sur tes 752", "mesuré sur tes ventes", "mesurée sur tes ventes", "vérifiée sur tes ventes"):
        assert phrase not in rendered
    row = _row("power_kills")
    row["activity_scores"][0].update(key="bounty_hunting", label="Chasse aux primes")
    row["best_activity"] = "bounty_hunting"
    row["chosen_activities"] = ["bounty_hunting", "sell_mined_resources"]
    rows = _table_rows(sheet._applied_section(row, {}, RULES, settings))
    bounty = next(r for r in rows if r[0] == "Primes")
    assert bounty[2] == "Fil « Powerplay 2.0 Activities » et vérification sur 752 primes dans les journaux du jeu."


# --- I10 : des points de sape sur les seuls mérites de sape --------------------------------------------------------


def test_undermining_points_count_undermining_merits_only(conn: sqlite3.Connection, settings: Settings) -> None:
    """I10 : la ligne « Cycle » de l'écran Ici ne divise que les mérites de déstabilisation par le taux de la déstabilisation ; un point
    par 4,6 mérites, événement par événement, et rien pour les mérites de renforcement."""
    start = cycle_start(cycle_id(NOW))
    file_id = repo.ensure_journal_file(conn, "Journal.scope.log")
    rival = {"SystemAddress": 3000, "StarSystem": "Rival", "ControllingPower": "Zemina Torval"}
    home = {"SystemAddress": 3001, "StarSystem": "Chez Moi", "ControllingPower": settings.power}
    events = [
        (start - timedelta(hours=1), "Powerplay", {"Power": settings.power, "Merits": 1000, "Rank": 30}),
        (start + timedelta(minutes=5), "FSDJump", {**rival, "PowerplayState": "Fortified"}),
        (start + timedelta(minutes=10), "PowerplayMerits", {"MeritsGained": 100, "TotalMerits": 1100}),
        (start + timedelta(minutes=20), "PowerplayMerits", {"MeritsGained": 46, "TotalMerits": 1146}),
        (start + timedelta(minutes=30), "FSDJump", {**home, "PowerplayState": "Exploited"}),
        (start + timedelta(minutes=40), "PowerplayMerits", {"MeritsGained": 260, "TotalMerits": 1406}),
    ]
    for index, (moment, event, payload) in enumerate(events, start=1):
        stamp = iso_utc(moment)
        conn.execute(
            "INSERT INTO journal_events (file_id, line_no, byte_offset, timestamp, event, payload, ingested_at)"
            " VALUES (?, ?, 0, ?, ?, ?, ?)",
            (file_id, index, stamp, event, json.dumps({"timestamp": stamp, "event": event, **payload}), stamp),
        )
    moment = start + timedelta(hours=1)
    cycle = views.cycle_view(conn, moment, RULES, settings.power)
    assert cycle["merits"] == 406
    assert cycle["undermining_merits"] == 146
    assert cycle["control_points"] == RULES.control_points(100) + RULES.control_points(46) == 21 + 10
    facts = dict(present.cycle_facts(cycle, RULES))
    assert facts["Cycle"].endswith("31 points de déstabilisation apportés par 146 mérites de déstabilisation")
    # sans puissance connue, aucun point de sape : jamais tous les mérites divisés par 4,6
    blind = views.cycle_view(conn, moment, RULES)
    assert (
        blind["control_points"] is None
        and "points de déstabilisation" not in dict(present.cycle_facts(blind, RULES))["Cycle"]
    )


def test_the_sheet_counts_undermining_points_in_a_sapped_system_only() -> None:
    """I10, fiche : les mérites des ventes appariées ne se disent en points de déstabilisation que dans un système déstabilisé, au taux
    du fichier de règles."""
    summary = {"sessions": 1, "sales": 2, "merits": 146, "paired_sales": 2, "merit_values": [100, 46]}
    sapped = sheet._trials_rows(summary, RULES, None, {"pp_activity": "undermining"})
    rate = f"{RULES.merits_per_control_point:g}".replace(".", ",")
    assert sapped[0] == [
        "Mérites",
        f"146 sur 2 vente(s) appariée(s), soit 31 points de déstabilisation ({rate} mérites par point)",
    ]
    home = sheet._trials_rows(summary, RULES, None, {"pp_activity": "reinforcement"})
    assert home[0] == ["Mérites", "146 sur 2 vente(s) appariée(s)"]


def test_the_moot_carrier_check_says_the_rule_that_applies() -> None:
    """Relevé du vérificateur, 29/09/2026 : la fiche de Lumen Vale, Stronghold de ta puissance, disait « sans objet hors
    Stronghold (aucun carrier forteresse ne s'y déploie) ». La règle appliquée est autre : en renforcement, un carrier
    ne gêne pas (il n'annule que la déstabilisation de tes ennemis) ; la phrase la dit, et ton honk reste cité."""
    from emerit import sheet

    rules = rules_module.load_rules()
    own = {"powerplay_state": "Stronghold", "pp_activity": "reinforcement", "carrier_status": "sans objet"}
    check = {"verified_at": "2026-09-24T18:00:00Z", "dwell_s": 660, "cycle_id": 2960}
    text = sheet._carrier_text(own, {"verification": {"carrier": check}}, rules)
    assert "hors Stronghold" not in text and "n'annule que la déstabilisation de tes ennemis" in text
    assert "absent à ton honk du" in text and "cycle 2960" in text
    elsewhere = {"powerplay_state": "Exploited", "pp_activity": "undermining", "carrier_status": "sans objet"}
    assert sheet.carrier_moot_text(elsewhere, rules).startswith(
        f"sans objet hors {terms.term('pp_state', 'Stronghold')}"
    )
    assert "inconnu" in sheet.carrier_moot_text({"powerplay_state": None}, rules)


@pytest.mark.parametrize("ui", ["fr", "en"])
@pytest.mark.parametrize("client", ["fr", "en"])
def test_acquisition_notes_distinguish_observed_sales_from_unverified_ranges(ui, client):
    from emerit import i18n, rank_prose

    language = i18n.lang(ui, strict=True)
    with terms.using(client), rank_prose.structured():
        message = engine.acquisition_text(RULES)
    explanation = rank_prose.render(message, rank_prose.RankProseContext(language, client))
    assert ("maximum range" if ui == "en" else "portée maximale") in explanation.lower()
    assert terms.term("pp_state", "Fortified", client) in explanation

    historical = "Earlier acquisition note" if ui == "en" else "Note antérieure sur l’acquisition"
    row = views._decode_candidate({"reasons": json.dumps([historical]), "evidence": "{}"})
    assert row["reasons"] == [historical]
