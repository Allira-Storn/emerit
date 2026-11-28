# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Fiche d'essai structurée : anneaux et hotspots par corps, acheteurs de ce qui est présent, texte et HTML."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest

from emerit import candidates as engine
from emerit import sheet, terms
from emerit.app import present
from emerit.config import Settings
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _ago, _market, _res, _ring, _station, _system


def test_sheet_lists_rings_hotspots_and_buyers(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1600, "Hotsite", "Zemina Torval", "Exploited")
    _res(conn, 1600, "res_high", "eddn", 2)
    _ring(
        conn,
        1600,
        "Hotsite",
        5,
        "Hotsite 2",
        [("Hotsite 2 A Ring", "eRingClass_Metalic"), ("Hotsite 2 B Ring", "eRingClass_Icy")],
    )
    repo.upsert_ring_signals(
        conn, 1600, "Hotsite", 6, "Hotsite 2 A Ring", {"platinum": 2, "painite": 1}, _ago(3), "journal"
    )
    repo.mark_ring_scanned(
        conn, 1600, "Hotsite", 7, "Hotsite 2 B Ring", _ago(3), "journal"
    )  # The mapping event alone does not enumerate this ring's signals.
    _station(conn, 16001, 1600, "Hot Port", "L")
    _station(conn, 16002, 1600, "Hot Outpost", "M")
    _market(conn, 16001, "platinum", 200000, 3000, 2)
    _market(conn, 16001, "osmium", 190000, 3000, 2)
    _market(conn, 16002, "painite", 110000, 3000, 3)
    _market(conn, 16002, "tritium", 50000, 3000, 3)
    candidate = engine.evaluate_one(conn, 1600, "Hotsite", settings, RULES, now=NOW)
    # le hotspot relevé désigne l'anneau et relève l'a priori au plancher de la classe : le platine passe devant
    # l'osmium, qui n'a que l'a priori de la table
    assert candidate.best_commodity == "platinum" and candidate.best_hotspot
    assert candidate.best_prior == RULES.hotspot_prior("metallic", "platinum")  # plancher mesure (D164)
    assert any(f"hotspot {commodity('platinum')} sur Hotsite 2 A Ring" in v for v in candidate.verified)
    data = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
    kinds = {(b["commodity"], b["station"]): b["presence"][0]["kind"] for b in data["buyers"]}
    assert kinds[("platinum", "Hot Port")] == "hotspot" and kinds[("painite", "Hot Outpost")] == "hotspot"
    assert kinds[("osmium", "Hot Port")] == "prior" and kinds[("tritium", "Hot Outpost")] == "prior"
    assert [b["commodity"] for b in data["buyers"][:2]] == ["platinum", "painite"]  # présents d'abord, puis a priori
    text = sheet.render(data, settings, RULES, NOW)
    platinum, painite = commodity("platinum"), commodity("painite")
    assert "FICHE D'ESSAI : Hotsite" in text and "Où miner" in text and "Où vendre ce qui est ici" in text
    assert f"{platinum} ×2" in text and f"{painite} ×1" in text
    assert "méthodes évaluées" in text and "hotspots à vérifier" in text and "hotspot 2 A Ring ×2" in text
    assert "Ceintures" not in text and "2 B Ring" in text
    html = sheet.render_html(data, settings, RULES, NOW)
    # le nom du client, l'autre client en infobulle (`title`)
    assert "<table" in html and "Hot Port" in html and f"{platinum}</span> ×2" in html and "<script" not in html
    repo.upsert_ring_signals(conn, 1600, "Hotsite", 7, "Hotsite 2 B Ring", {}, _ago(2), "journal", complete=True)
    complete = engine.evaluate_one(conn, 1600, "Hotsite", settings, RULES, now=NOW)
    surveyed = sheet.build(conn, complete, NOW, settings=settings, rules=RULES)
    assert "aucun (relevé)" in sheet.render(surveyed, settings, RULES, NOW)


def test_cheap_hotspot_does_not_beat_valuable_prior(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1601, "Cheapspot", "Zemina Torval", "Exploited")
    _res(conn, 1601, "res_high", "eddn", 2)
    _ring(conn, 1601, "Cheapspot", 5, "Cheapspot 2", [("Cheapspot 2 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 1601, "Cheapspot", 6, "Cheapspot 2 A Ring", {"gold": 1}, _ago(3), "eddn")
    _station(conn, 16011, 1601, "Cheap Port", "L")
    _market(conn, 16011, "gold", 10000, 3000, 2)
    _market(conn, 16011, "osmium", 190000, 3000, 2)
    candidate = engine.evaluate_one(conn, 1601, "Cheapspot", settings, RULES, now=NOW)
    # l'a priori plancher d'un hotspot reste un a priori : un métal bon marché n'écarte pas l'osmium
    assert candidate.best_commodity == "osmium" and not candidate.best_hotspot
    gold = next(o for o in candidate.alternatives if o["commodity"] == "gold")
    assert (
        gold["hotspot"]
        and gold["site"] == "Cheapspot 2 A Ring"
        and gold["prior"] == RULES.hotspot_prior("metallic", "gold")
    )


def test_core_hotspot_on_another_ring_replaces_incompatible_site(conn: sqlite3.Connection, settings: Settings) -> None:
    from tests.test_candidates import _site

    _system(conn, 1602, "Coresite", "Zemina Torval", "Exploited")
    _res(conn, 1602, "res_high", "eddn", 2)
    _ring(
        conn,
        1602,
        "Coresite",
        5,
        "Coresite 2",
        [("Coresite 2 A Ring", "eRingClass_Metalic"), ("Coresite 2 B Ring", "eRingClass_Rocky")],
    )
    _site(conn, 1602, "Coresite", "2 A Ring", "High")  # le RES listé est sur l'anneau métallique
    repo.upsert_ring_signals(conn, 1602, "Coresite", 7, "Coresite 2 B Ring", {"musgravite": 1}, _ago(3), "eddn")
    _station(conn, 16021, 1602, "Core Port", "L")
    _market(conn, 16021, "musgravite", 460000, 1200, 2)
    _market(conn, 16021, "platinum", 200000, 3000, 2)
    core = engine.evaluate_one(conn, 1602, "Coresite", settings, RULES, now=NOW, methods=frozenset({"core"}))
    # les cœurs se moquent du RES : le hotspot de musgravite sur l'anneau rocheux devient le site, rien n'est écarté
    assert core.best_commodity == "musgravite" and core.best_hotspot and core.best_method == "core"
    assert core.alternatives[0]["site"] == "Coresite 2 B Ring"
    assert not [o for o in core.evidence["rejected"] if o["commodity"] == "musgravite"]
    laser = engine.evaluate_one(conn, 1602, "Coresite", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert laser.best_commodity == "platinum" and laser.alternatives[0]["site"] == "Coresite 2 A Ring"


PLATINUM_SUMMARY = '{"platinum": {"count": 9, "sum": 300.0, "max": 45.0, "motherlode": 0}}'


def _drop_session_and_sale_on_target_ring(conn: sqlite3.Connection) -> None:
    """Twin, plus tard : drop RES High sur l'anneau visé (2 A), session de 40 t et vente appariée à des mérites."""
    drop = f'{{"at": "{_ago(1.5)}", "body_id": 6, "body_name": "Twin 2 A Ring", "res_class": "res_high", "threat": 3}}'
    conn.execute(
        "INSERT INTO system_visits (visit_id, system_address, star_system, arrived_at, last_event_at, arrival_event,"
        " cycle_id, res_classes, res_drops, res_drop_list, last_res_drop, docked, first_event_id, last_event_id)"
        " VALUES (12, 1700, 'Twin', ?, ?, 'FSDJump', 1, '[\"res_high\"]', 1, ?, ?, '[]', 1, 1)",
        (_ago(1.6), _ago(0.8), f"[{drop}]", drop),
    )
    conn.execute(
        "INSERT INTO mining_sessions (session_id, visit_id, system_address, star_system, body_id, body_name, res_class,"
        " threat, started_at, ended_at, end_reason, duration_s, tons, refined, prospected, prospect_summary,"
        " prospectors, collectors, tons_per_hour, ship, tools) VALUES (12, 12, 1700, 'Twin', 6, 'Twin 2 A Ring', 'res_high',"
        " 3, ?, ?, 'amarrage', 1200, 40, '{\"platinum\": 40}', 12, ?, 12, 2, 120.0, 'lakonminer', 'laser_medium')",
        (_ago(1.4), _ago(1.0), PLATINUM_SUMMARY),
    )
    conn.execute(
        "INSERT INTO sales (sale_id, event_id, session_id, visit_id, sold_at, market_id, station_name, station_type,"
        " system_address, star_system, controlling_power, powerplay_state, pp_activity, commodity, tons, sell_price,"
        " total_sale, avg_price_paid, mined, merits, merits_event_id, merits_per_ton, loop_s, merits_per_hour,"
        " mined_here, mined_system_address, expected_merits, rule_expects) VALUES (2, 200, 12, 12, ?, 17001,"
        " 'Twin Port', 'Coriolis', 1700, 'Twin', 'Zemina Torval', 'Exploited', 'undermining', 'platinum', 40, 200000,"
        " 8000000, 0, 1, 4670, 201, 116.75, 1800, 9340.0, 1, 1700, 4670.0, 1)",
        (_ago(0.9),),
    )


def test_sheet_surfaces_the_checklist_and_trims_the_routine(conn: sqlite3.Connection, settings: Settings) -> None:
    from tests.test_verdict import _twin

    _twin(conn)
    # sans hotspot de platine sur 2 A Ring, la teneur reste à vérifier : le statut tient à cela, pas au RES
    conn.execute("DELETE FROM ring_signals WHERE system_address = 1700 AND body_name = 'Twin 2 A Ring'")
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert twin.status == "à vérifier" and twin.checklist and not twin.best_hotspot
    assert any(item.startswith("teneur en") for item in twin.checklist)
    doc = sheet.document(sheet.build(conn, twin, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    # ce qui tient le statut est en tête de fiche, en couleur, puis en tête de la liste à faire
    facts = dict(doc.facts)
    assert facts["Statut"].startswith("à confirmer sur place ; ")
    assert facts["À confirmer sur place"] == " ; ".join(twin.checklist) and any(
        fact.key == "checklist" and fact.strong for fact in doc.facts
    )
    assert sheet.HTML_COLORS["warn"] in sheet.render_html_doc(doc)
    todo = doc.sections[-1]
    assert todo.title == "À faire sur place"
    assert todo.blocks[0] == ("strong", "Pour lever « à confirmer sur place » :")
    assert todo.blocks[1] == ("checks", twin.checklist)
    assert todo.blocks[2] == ("p", "Routine :")
    routine = todo.blocks[3][1]
    # le RES listé de 2 A Ring n'est pas encore droppé : la routine le dit, le statut n'en dépend pas
    assert any(r.startswith(f"{engine.res_text('res_high')} listé sur 2 A Ring") for r in twin.reasons)
    assert any(item.startswith("rejoindre le RES depuis la supercroisière : viser 2 A Ring") for item in routine)
    assert any(item.startswith("vendre à Twin Port") for item in routine)  # mérites par tonne pas encore mesurés

    # drop sur l'anneau visé, session et vente appariée : la routine faite disparaît, les essais sont en tableaux
    _drop_session_and_sale_on_target_ring(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert twin.res_source == "drop" and twin.res_level == "res_high"  # le RES de l'anneau visé, droppé
    doc = sheet.document(sheet.build(conn, twin, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    assert [s.title for s in doc.sections] == [
        "Où miner : anneaux, hotspots, RES",
        "Où vendre ce qui est ici",
        "Score : mérites par heure",
        "Règles retenues ici",
        "Tes sessions ici",
        "À faire sur place",
    ]
    assert [s.key for s in doc.sections] == ["mining", "selling", "score", "applied", "trials", "todo"]
    todo = sheet.section_by_key(doc, "todo")
    assert todo is not None
    checks = [item for kind, payload in todo.blocks if kind == "checks" for item in payload]
    assert not any(item.startswith("rejoindre le RES") for item in checks)
    assert not any(item.startswith("vendre à") for item in checks)
    selling = sheet.section_by_key(doc, "selling")
    receipt = twin.evidence["mining_basket_receipt"]
    assert receipt["branch"] == "historical" and receipt["state"] == "complete"
    assert [(row["commodity"], row["tons"]) for row in receipt["rows"]] == [("platinum", 40)]
    assert (
        selling is not None
        and selling.blocks[0][0] == "strong"
        and selling.blocks[0][1].startswith("Option de vente indicative : ")
    )
    assert selling.blocks[1][1].columns[1] == "Mérites/t" and selling.blocks[1][1].rows[0][1].isdigit()
    score = sheet.section_by_key(doc, "score")
    assert score is not None
    # la table des activités cochées passe avant celle des facteurs quand elle existe
    factors = next(p for kind, p in score.blocks if kind == "table" and p.columns[0] == "Facteur")
    assert factors.columns == ("Facteur", "Valeur", "Source") and factors.rows[0][0] == "débit"
    trials_section = sheet.section_by_key(doc, "trials")
    assert trials_section is not None
    tables = [payload for kind, payload in trials_section.blocks if kind == "table"]
    # la synthèse des essais vient en tête : mérites, rendement, vendu (de quoi, à quel prix), miné, taux
    facts = {row[0]: row[1] for row in tables[0].rows}
    assert tables[0].columns == ("Mesure", "Valeur")
    assert facts["Vendu"].startswith("40 t en 1 vente(s) : ") and "cr/t" in facts["Vendu"]
    assert "mérites/t" in facts["Taux"] and facts["Miné"].startswith("40 t en ")
    sessions, sales = tables[1], tables[2]
    assert sessions.columns[0] == "Début (UTC)" and sessions.rows[0][1] == "2 A Ring"
    assert sessions.columns[3] == "Outil" and sessions.rows[0][5] == "40"  # colonne Outil insérée
    assert sales.columns[-1] == "Contrôle" and sales.rows[0][-1] == "+0% vs attendu" and sales.rows[0][6] == "116.8"
    text = sheet.render_text(doc)
    assert "À faire sur place" in text and "+0% vs attendu" in text and "Option de vente indicative" in text
    # une seule valeur de rendement dans la fiche : celle de l'évaluation ; la synthèse des essais contrôle les ventes
    assert "Rendement" not in facts and facts["Reçu / attendu"].startswith(
        "4 670 mérites reçus pour 4 670 attendus (+0%)"
    )
    assert "Rendement mesuré ici" in text and "de la loi (" not in text
    # les listes et drops sont dans le tableau des anneaux : les preuves ne les répètent plus (sans honk relevé,
    # seuls les signaux FSS cumulés restent en note)
    proofs = [str(p) for k, p in doc.sections[0].blocks if k == "note" and str(p).startswith("Preuves")]
    assert proofs and all("drop vérifié" not in p and "liste " not in p for p in proofs)


def test_sale_control_wording() -> None:
    assert sheet.sale_control({"mined_here": 0, "rule_expects": 0, "merits": 50}) == "extrait ailleurs, règle infirmée"
    assert (
        sheet.sale_control({"mined_here": 0, "rule_expects": 0, "merits": None})
        == "extrait ailleurs, aucun mérite attendu"
    )
    # décision 16 : ni « apparié » ni « non apparié » ; les mérites que la règle attend, ou aucun reçu
    assert sheet.sale_control({"mined_here": 1, "merits": None}) == "aucun gain retrouvé pour cette vente"
    assert (
        sheet.sale_control({"mined_here": 1, "merits": None, "rule_expects": 1, "expected_merits": 18_900.4})
        == "environ 18 900 mérites attendus, pas encore reçus"
    )
    assert sheet.sale_control({"mined_here": 1, "merits": None, "rule_expects": 1}) == (
        "mérites attendus, pas encore reçus"
    )
    # les mérites attendus portent les pénalités du système, la cible relevée et l'avantage d'escadron : dans la marge,
    # la vente est conforme ; hors marge, l'écart n'a pas de cause connue, et les pénalités du système ne sont mises en
    # cause qu'alors
    assert sheet.sale_control({"mined_here": 1, "merits": 95, "expected_merits": 100.0}) == "-5% vs attendu"
    assert (
        sheet.sale_control({"mined_here": 1, "merits": 80, "expected_merits": 100.0})
        == "-20% vs attendu (moins qu'attendu : pénalités du système non relevées, ou plus fortes ?)"
    )
    assert (
        sheet.sale_control({"mined_here": 1, "merits": 130, "expected_merits": 100.0})
        == "+30% vs attendu (plus qu'attendu : avantage d'escadron non déclaré, ou pénalités du système plus douces ?)"
    )
    # un jour sans relevé de ciblage, la vente dit aussi ce que la cible du jour aurait payé (1,40 ÷ 1,15) : un reçu
    # plus près de ce nombre que de l'attendu dit « cible non relevée ? », même dans la marge de l'attendu
    unread = {"mined_here": 1, "expected_merits": 1_000.0, "expected_focused": 1_217.0}
    hint = " (⌖ cible Powerplay de ta puissance non relevée ce jour-là ?)"
    assert sheet.sale_control({**unread, "merits": 1_217}) == "+22% vs attendu" + hint
    assert sheet.sale_control({**unread, "merits": 1_141}) == "+14% vs attendu" + hint
    assert sheet.sale_control({**unread, "merits": 1_068}) == "+7% vs attendu"  # plus près de l'attendu : rien à dire
    assert sheet.sale_control({**unread, "merits": 1_500}).endswith("pénalités du système plus douces ?)")
    # le jour relevé (ciblé ou non), il n'y a plus d'autre hypothèse
    assert "cible" not in sheet.sale_control({"mined_here": 1, "merits": 1_217, "expected_merits": 1_000.0})
    assert sheet.sale_gap({**unread, "merits": 1_217}) == (pytest.approx(0.217), sheet.GAP_FOCUS)
    assert sheet.sale_gap({"merits": None, "expected_merits": 100.0}) is None
    assert sheet.sale_control({"merits": 10}) == "-"


def test_res_notes_place_the_res_and_replace_the_missing_drop(conn: sqlite3.Connection, settings: Settings) -> None:
    from tests.test_verdict import _twin

    _twin(conn)
    # ta note : les RES HAZ sont sur l'anneau glacé 3 B, et 2 A n'en porte aucun ; la liste disait High sur 2 A
    repo.set_res_note(conn, 1700, "Twin", "Twin 3 B Ring", "res_hazardous", _ago(0.5))
    repo.set_res_note(conn, 1700, "Twin", "Twin 2 A Ring", "none", _ago(0.4))
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert twin.best_commodity == "platinum" and twin.alternatives[0]["site"] == "Twin 2 A Ring"
    assert twin.res_level is None and twin.res_source == "note"
    assert any(r.startswith("2 A Ring sans RES d'après ta note") for r in twin.reasons)
    haz, icy = terms.term("site", "res_hazardous", short=True), terms.term("ring_class", "icy")
    assert any(r.startswith(f"RES {haz} sur 3 B Ring ({icy}) : pas pour") for r in twin.reasons)
    assert not any("RES" in item for item in twin.checklist) and twin.status != "exclu"
    advice = twin.evidence["drop_advice"]
    assert advice.startswith(f"viser 2 A Ring ({terms.term('ring_class', 'metallic')}, sans RES (ta note)), hotspot")
    assert f"pas 3 B Ring ({icy}, {engine.res_text('res_hazardous')} droppé, +100% de fragments" in advice
    sites = {s["ring"]: s for s in twin.evidence["sites"]}
    assert sites["Twin 2 A Ring"]["no_res"] and not sites["Twin 3 B Ring"]["no_res"]
    assert engine._verification_flags(twin).startswith("R") or "R" in engine._verification_flags(twin)
    # la note vaut un drop pour la lettre R et la fiche la cite
    data = sheet.build(conn, twin, NOW, settings=settings, rules=RULES)
    text = sheet.render(data, settings, RULES, NOW)
    assert "aucun RES noté par toi" in text and "sans RES (ta note)" in text
    row = twin.as_row()
    notes_text = present.res_notes_text(row)
    assert (
        notes_text.startswith(f"tes notes : {haz} sur 3 B Ring (noté le")
        and "aucun RES sur 2 A Ring (noté le" in notes_text
    )
    ring_list = present.ring_choices(row)
    assert (
        f"2 A Ring (métallique, hotspot {commodity('platinum')}, relevé de hotspots partiel)",
        "Twin 2 A Ring",
    ) in ring_list
    # une note de niveau retire « aucun RES », « oublier » efface l'anneau
    repo.set_res_note(conn, 1700, "Twin", "Twin 2 A Ring", "res_high", _ago(0.3))
    assert [r["res_class"] for r in repo.res_notes(conn, 1700) if r["body_name"] == "Twin 2 A Ring"] == ["res_high"]
    again = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    assert again.res_level == "res_high" and again.res_source == "note"
    assert any(v.startswith(f"{engine.res_text('res_high')} sur 2 A Ring confirmé par ta note") for v in again.verified)
    repo.clear_res_notes(conn, 1700, "Twin 2 A Ring")
    assert not [r for r in repo.res_notes(conn, 1700) if r["body_name"] == "Twin 2 A Ring"]


def test_guide_view_measures_distances_from_the_departure(conn: sqlite3.Connection, settings: Settings) -> None:
    from emerit.app import views
    from tests.test_verdict import _twin

    _twin(conn)
    data = views.guide_view(conn, settings, RULES, 1700, "Twin", NOW, reference="Twin")
    assert data["reference_system"] == "Twin" and data["candidate"]["distance_ly"] == 0.0
    assert "Distance : 0 AL de Twin" in data["text"]


def test_the_buyer_table_follows_the_ship_pad_and_stays_short(conn: sqlite3.Connection, settings: Settings) -> None:
    """Un système fourni en stations rendait la colonne des autres acheteurs illisible (Turd Wu, 17/09/2026).

    Le pad de ton vaisseau (celui de l'évaluation, `required_pad`, réglé dans « Ce que j'évalue ») écarte les stations
    où tu ne peux pas te poser et la fiche le dit ; la liste des autres acheteurs est plafonnée avec « +N autres », et
    le prix le plus haut de la cellule passe en gras. Aucun filtre de l'écran Destinations n'y entre.
    """
    _system(conn, 2600, "Fourni", "Li Yong-Rui", "Fortified", 25.0)
    _ring(conn, 2600, "Fourni", 5, "Fourni 2", [("Fourni 2 A Ring", "eRingClass_Icy")])
    repo.upsert_ring_signals(conn, 2600, "Fourni", 6, "Fourni 2 A Ring", {"bromellite": 1}, _ago(3), "eddn")
    for index, pad in enumerate(("L", "L", "L", "L", "M", "S"), start=1):
        _station(conn, 26000 + index, 2600, f"Poste {index}", pad)
        _market(conn, 26000 + index, "bromellite", 80000 - index * 500, 3000, 2)
    medium = engine.evaluate_one(conn, 2600, "Fourni", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert settings.required_pad == "M"
    data = sheet.build(conn, medium, NOW, settings=settings, rules=RULES)
    assert data["pad"] == "M" and data["hidden_buyers"] == {"pad": 1, "required_pad": "M"}  # le S seulement
    settings = replace(settings, required_pad="L")  # un grand vaisseau
    candidate = engine.evaluate_one(conn, 2600, "Fourni", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    data = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
    assert data["pad"] == "L" and data["hidden_buyers"] == {"pad": 2, "required_pad": "L"}  # le M et le S sortent
    doc = sheet.document(data, settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    row = next(r for r in table.rows if sheet.plain(r[0]) == commodity("bromellite"))
    assert row[4].startswith(f"Poste 1 (L, 38 sl) {sheet._num(79500)} cr/t")  # meilleur acheteur, colonne déjà en gras
    assert row[5].count(" ; ") == 2 and "+1 autre (max" in row[5]
    assert sheet.bold(f"{sheet._num(79000)} cr/t") in row[5]  # le plus haut des autres, en gras
    note = next(p for kind, p in selling.blocks if kind == "note" and str(p).startswith("Masqués"))
    assert "2 acheteur(s) au pad trop petit pour ton vaisseau (pad ≥ L, ton profil)" in note
    stations = next(p for kind, p in selling.blocks if kind == "note" and str(p).startswith("Stations du système"))
    assert "Pad de ton vaisseau : L (ton profil)." in stations  # le pad qui s'applique, dit dans la fiche
    # le gras est une marque de rendu : visible en HTML, absente du texte brut
    assert f"<b>{sheet._num(79000)} cr/t</b>" in sheet.render_html_doc(doc)
    text = sheet.render_text(doc)
    assert sheet.BOLD_OPEN not in text and sheet.BOLD_CLOSE not in text


def test_the_retained_commodity_keeps_its_row_and_its_ring(conn: sqlite3.Connection, settings: Settings) -> None:
    """Smethells 97, 18/09/2026 : le platine retenu manquait à la table de vente, et rien ne disait où le miner.

    Spansh relève les hotspots par corps : celui de platine de B 5 (anneaux riche en métaux et glacé) ne s'atteint
    qu'au cœur d'après la table, la fiche le masquait donc au laser, alors que l'évaluation retenait le platine a
    priori sur l'anneau métallique B 1 A. La ligne retenue reste en table, surlignée ; l'a priori des autres anneaux
    reste affiché quand il apporte une méthode ; le tableau des anneaux montre les hotspots du corps et surligne
    l'anneau métallique, que la vérification nomme.
    """
    _system(conn, 2700, "Smeth", "Zemina Torval", "Exploited")
    _ring(
        conn,
        2700,
        "Smeth",
        1,
        "Smeth 1",
        [("Smeth 1 A Ring", "eRingClass_Metalic"), ("Smeth 1 B Ring", "eRingClass_Icy")],
    )
    _ring(
        conn,
        2700,
        "Smeth",
        5,
        "Smeth 5",
        [("Smeth 5 A Ring", "eRingClass_MetalRich"), ("Smeth 5 B Ring", "eRingClass_Icy")],
    )
    repo.upsert_ring_signals(conn, 2700, "Smeth", 5, "Smeth 5", {"platinum": 2, "tritium": 1}, _ago(3), "spansh")
    _station(conn, 27001, 2700, "Bauer Site", "L")
    _market(conn, 27001, "platinum", 212360, 3000, 2)
    _market(conn, 27001, "palladium", 59178, 3000, 2)
    candidate = engine.evaluate_one(conn, 2700, "Smeth", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_commodity == "platinum" and not candidate.best_hotspot
    assert any(
        item.startswith(f"teneur en {commodity('platinum')} sur Smeth 1 A Ring à vérifier")
        for item in candidate.checklist
    )
    assert not any("anneau visé inconnu" in item for item in candidate.checklist)
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    index = [sheet.plain(r[0]) for r in table.rows].index(commodity("platinum"))
    assert table.highlight == frozenset({index})  # la ligne jaune et grasse de la marchandise retenue
    metallic = terms.term("ring_class", "metallic")
    # le hotspot de B 5, que seul le cœur atteint, le dit : le laser seul est évalué (D223, 6 octobre 2026)
    presence = RULES.frequency_of("platinum", "metallic")
    assert sheet.plain(table.rows[index][2]) == (
        f"hotspot 5 ×2 (cœur, méthode non activée) ; a priori ({metallic}) ~{presence:.0%}"
    )
    assert table.rows[index][3] == "laser"
    masked = [str(p) for kind, p in selling.blocks if kind == "note" and str(p).startswith("Masqués")]
    assert not any(commodity("platinum") in note for note in masked)
    mining = next(s for s in doc.sections if s.title.startswith("Où miner"))
    rings = next(payload for kind, payload in mining.blocks if kind == "table")
    at = {r[0]: i for i, r in enumerate(rings.rows)}
    body_spots = "signaux du corps : détail ci-dessous"
    assert sheet.plain(rings.rows[at["5 A Ring"]][5]) == sheet.plain(rings.rows[at["5 B Ring"]][5]) == body_spots
    assert any(
        kind == "p"
        and f"{commodity('platinum')} ×2, {commodity('tritium')} ×1" in sheet.plain(value)
        and "anneau non identifié" in sheet.plain(value)
        for kind, value in mining.blocks
    )
    assert rings.rows[at["1 A Ring"]][5] == "non relevé"
    assert rings.highlight == frozenset({at["1 A Ring"]})
    # pénalités non relevées : le niveau supposé du fichier de règles (Standard / Very High, la moitié de la loi), et
    # la table le dit comme le score (Irelito, 18/09/2026 : 122 mérites/t en table, 180 au score)
    before = float(table.rows[index][1])
    assert abs(float(candidate.merit_score["penalty"]["value"]) - 0.5) < 1e-9
    notes = [str(p) for kind, p in selling.blocks if kind == "note"]
    assert any(n.startswith("Mérites/t : pénalités SSP/BFP de ce système comprises (×0,50") for n in notes)
    # pénalités relevées Standard/Standard : ce système paie la loi entière, deux fois le niveau supposé
    repo.set_system_penalties(conn, 2700, "Smeth", "standard", "standard", 2958, _ago(1), None)
    candidate = engine.evaluate_one(conn, 2700, "Smeth", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert abs(float(candidate.merit_score["penalty"]["value"]) - 1.0) < 1e-9
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))
    row = next(
        r for r in next(p for k, p in selling.blocks if k == "table").rows if sheet.plain(r[0]) == commodity("platinum")
    )
    assert abs(float(row[1]) - 2 * before) <= 1
    notes = [str(p) for kind, p in selling.blocks if kind == "note"]
    assert not any(n.startswith("Mérites/t : pénalités SSP/BFP de ce système comprises") for n in notes)


def test_a_real_ambiguity_still_asks_which_ring(conn: sqlite3.Connection, settings: Settings) -> None:
    """Rank the best supported class and show both rings to scan when the evidence is tied."""
    _system(conn, 2701, "Deux Or", "Zemina Torval", "Exploited")
    _ring(conn, 2701, "Deux Or", 1, "Deux Or 1", [("Deux Or 1 A Ring", "eRingClass_Metalic")])
    _ring(conn, 2701, "Deux Or", 2, "Deux Or 2", [("Deux Or 2 A Ring", "eRingClass_MetalRich")])
    _station(conn, 27011, 2701, "Or Port", "L")
    _market(conn, 27011, "gold", 60000, 3000, 2)
    candidate = engine.evaluate_one(conn, 2701, "Deux Or", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_commodity == "gold" and candidate.evidence["target_rings"] == ["Deux Or 1 A Ring"]
    assert any("DSS" in item and "Deux Or 1 A Ring" in item for item in candidate.checklist)
    _ring(conn, 2701, "Deux Or", 2, "Deux Or 2", [("Deux Or 2 A Ring", "eRingClass_Metalic")])
    tied = engine.evaluate_one(conn, 2701, "Deux Or", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert set(tied.evidence["target_rings"]) == {"Deux Or 1 A Ring", "Deux Or 2 A Ring"}
    assert any("DSS" in item and all(ring in item for ring in tied.evidence["target_rings"]) for item in tied.checklist)
    assert engine._or_list(["A"]) == "A" and engine._or_list(["A", "B"]) == "A ou B"
    assert engine._or_list(["A", "B", "C"]) == "A, B ou C" and engine._or_list(["A", "B", "C", "D"]) == "A, B, C …"


def test_the_best_buyer_pays_the_most_whatever_its_demand(conn: sqlite3.Connection, settings: Settings) -> None:
    """Compare an orbital buyer and a settlement with less demand but a better bid."""
    _system(conn, 3000, "Irel", "Zemina Torval", "Fortified")
    _ring(conn, 3000, "Irel", 5, "Irel 5", [("Irel 5 A Ring", "eRingClass_Metalic")])
    repo.upsert_ring_signals(conn, 3000, "Irel", 6, "Irel 5 A Ring", {"platinum": 1}, _ago(3), "eddn")
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "130")
    _station(conn, 30001, 3000, "Sample Rest", "M")
    _station(conn, 30002, 3000, "Sample Highport", "L")
    conn.execute(
        "UPDATE stations SET station_type = 'OnFootSettlement', dist_from_star_ls = 1420.0 WHERE market_id = 30001"
    )
    conn.execute("UPDATE stations SET station_type = 'Coriolis', dist_from_star_ls = 16100.0 WHERE market_id = 30002")
    conn.execute("UPDATE stations SET body_name = 'Irel 5 d a' WHERE market_id = 30001")  # base sur une lune
    _market(conn, 30001, "platinum", 220500, 87, 2)
    _market(conn, 30002, "platinum", 164000, 550, 2)
    candidate = engine.evaluate_one(conn, 3000, "Irel", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_station == "Sample Rest"
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    selling = next(s for s in doc.sections if s.title.startswith("Où vendre"))
    assert f"Sample Rest (M, base au sol sur 5 d a, {sheet._num(1420.0)} sl)" in selling.blocks[0][1]
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    row = next(r for r in table.rows if sheet.plain(r[0]) == commodity("platinum"))
    assert row[4].startswith("Sample Rest (M, base au sol sur 5 d a")
    assert row[5].startswith("Sample Highport (L) ")  # l'autre acheteur, plus bref que la station retenue
    notes = [str(p) for kind, p in selling.blocks if kind == "note"]
    assert any(n.startswith("Stations du système") and "sur 5 d a" in n for n in notes)
    # l'option porte la part vendable : 1 quand la demande ne borne pas la vente, la demande relevée sinon
    whole = {"sell_price": 220500, "demand": 87, "demand_share": 1.0}
    assert sheet.hold_value(whole, 130) > sheet.hold_value({"sell_price": 164000, "demand": 550}, 130)
    # sans part : la soute entière se vend au prix affiché (`demand_limits_sale = false`, mesuré) ; la demande ne la
    # borne que si le fichier de règles le dit
    assert sheet.hold_value({"sell_price": 220500, "demand": 87}, 130) == 220500 * 130
    assert sheet.hold_value({"sell_price": 220500, "demand": 87}, 130, demand_limits_sale=True) == 220500 * 87
    assert sheet.hold_value({"sell_price": 220500, "demand": 87}, None) == 220500  # sans capacité : le prix
    assert sheet.station_place("Settlement") == "base au sol" and sheet.station_place("CraterOutpost") == "au sol"
    assert sheet.station_place("Coriolis") is None and sheet.station_place("MegaShip") == "mégavaisseau"
