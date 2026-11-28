# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthèse du guide : STOP, NEXT, EXPLOITER (lus VENDRE, CHANGER D'ANNEAU, CONTINUER) ; soute et destinations ;
cibles par mérites ; gras et surlignage."""

from __future__ import annotations

import sqlite3
from dataclasses import replace

from emerit import candidates as engine
from emerit import sheet
from emerit.app import present
from emerit.config import Settings
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _ago, _market, _ring, _station, _system
from tests.test_verdict import _twin


def _live(**extra: object) -> dict:
    base = {
        "system_address": 1700,
        "star_system": "Twin",
        "cargo_count": 60,
        "hold": {"platinum": 50},
        "visit": {"honk_at": _ago(2.95), "dwell_seconds": 900, "carrier_status": "absent", "res_drops": []},
        "session": None,
    }
    base.update(extra)
    return base


def test_synthesis_states_and_sections(conn: sqlite3.Connection, settings: Settings) -> None:
    _twin(conn)
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "192")
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    row = twin.as_row()
    plan = engine.sale_plan(conn, 1700, {"platinum": 50}, settings, RULES, twin, NOW)
    guide = {"candidate": row, "system_address": 1700, "sale_plan": plan}
    platinum = commodity("platinum")

    # EXPLOITER : sur l'anneau de la platine, soute à moitié vide
    on_site = _live(session={"body_name": "Twin 2 A Ring", "prospected": 0, "materials": {}, "tons": 0})
    doc = present.synthesis(guide, on_site, RULES)
    assert doc.status == "EXPLOITER" and doc.facts[0].label == "Verdict"
    # la clé reste dans le document, tu lis son mot
    assert doc.facts[0].value.startswith(f"CONTINUER : {platinum}") and "132 t de soute libre" in doc.facts[0].value
    assert doc.facts[0].status_key == "EXPLOITER"
    titles = [section.title for section in doc.sections]
    assert titles == ["Soute : où vendre", "Activités ici, par mérites/h", "Cibles ici, par mérites"]
    # le potentiel de CE système, en clair, juste sous le verdict ; sans score, la raison plutôt que rien
    assert tuple(doc.facts[1]) == (
        "Potentiel ici",
        "pas de score : aucune session au laser mesurée, pas de débit par défaut",
    )
    scored = {"merits_per_hour_est": 34877.1, "score_confidence": "B", "system_factor": 1.5}
    assert (
        present.potential_text(scored) == f"≈ {present.fmt_merits(34877.1)} mérites/h estimés, confiance B, taux ×1,50"
    )
    hold_table = doc.sections[0].blocks[0][1]
    assert sheet.plain(hold_table.rows[0][0]) == platinum and hold_table.rows[0][2].startswith("Twin Port (L, 38 sl)")
    assert (
        doc.sections[0].blocks[1] == ("strong", doc.sections[0].blocks[1][1])
        and "10 limpets" in doc.sections[0].blocks[1][1]
    )
    target_section = next(s for s in doc.sections if s.title == "Cibles ici, par mérites")
    targets = next(value for kind, value in target_section.blocks if kind == "table")
    assert any(kind == "note" and "options évaluées séparément" in str(value) for kind, value in target_section.blocks)
    # « hotspot » seul : le RES High listé sur cet anneau n'est pas prouvé dans la zone du hotspot
    assert sheet.plain(targets.rows[0][0]) == platinum and targets.rows[0][5] == "hotspot" and 0 in targets.highlight

    # NEXT : sur l'anneau glacé, le verdict d'anneau l'emporte
    on_icy = _live(session={"body_name": "Twin 3 B Ring", "prospected": 17, "materials": {}, "tons": 0})
    assert present.synthesis(guide, on_icy, RULES).status == "NEXT"

    # STOP : soute presque pleine en minant, avec des drones à larguer ; ce que la raffinerie traite soute pleine
    # ressort sans mérite (mesuré), d'où la place à faire tout de suite
    full = present.synthesis(guide, _live(cargo_count=190), RULES)
    verdict = full.facts[0].value
    assert full.status == "STOP" and verdict.startswith("VENDRE : soute presque pleine (190/192 t) : fais de la place")
    assert "Twin Port" in verdict and verdict.endswith("Ce que la raffinerie traite soute pleine ressort sans mérite")
    # pleine de minerai : rappeler les collecteurs et partir vendre
    ore = present.synthesis(guide, _live(cargo_count=192, hold={"platinum": 192}), RULES).facts[0].value
    assert ore.startswith("VENDRE : soute pleine (192/192 t), va vendre") and ore.endswith(": rappelle tes collecteurs")
    # à quai, la raffinerie n'y est plus pour rien : juste vendre
    docked = _live(cargo_count=192, hold={"platinum": 192}, docked={"station_name": "Twin Port"})
    assert "raffinerie" not in present.synthesis(guide, docked, RULES).facts[0].value
    # ce qu'elle a déjà rendu après soute pleine et qui est encore en soute : dit, à hauteur de ce que tu portes
    late = present.synthesis(guide, _live(backlog_cargo={"platinum": 12}), RULES)
    assert ("Rendu après soute pleine", present.backlog_fact({"platinum": 12}, {"platinum": 50})) in [
        tuple(fact) for fact in late.facts
    ]
    assert present.backlog_fact({"platinum": 12}, {"platinum": 50}).startswith(
        f"{platinum} : ≈ 12 t rendues par la raffinerie après soute pleine, sans mérite."
    )
    assert present.backlog_fact({"osmium": 4}, {"platinum": 50}) is None

    # A fixed station's demand is not a reason to stop mining with room in the hold.
    low_order = {**guide, "candidate": {**row, "best_demand": 10}}
    assert present.synthesis(low_order, on_site, RULES).status == "EXPLOITER"
    limited = replace(RULES, state_prices=replace(RULES.state_prices, demand_limits_sale=True))
    assert present.synthesis(low_order, on_site, limited).status == "STOP"

    # soute vide : pas de tableau, une phrase
    empty = present.synthesis(guide, _live(hold={}, cargo_count=150), RULES)
    assert empty.sections[0].blocks[0] == ("p", "soute vide de minerai (150 limpets) ; 42 t libres sur 192")

    # repères : le premier de la table, nommé comme tel, en gras quand il fait nettement mieux qu'ici
    top = {
        "system_address": 1800,
        "system_name": "Better",
        "status": "recommandable",
        "merits_per_hour_est": 9_000_000.0,
        "distance_ly": 40.0,
    }
    marks = present.synthesis(guide, on_site, RULES, top).sections[-1]
    assert marks.title == "Repères" and marks.blocks[0][0] == "strong"
    assert marks.blocks[0][1].startswith("En tête de tes destinations : Better (vérifié), ≈ 9")
    assert present.synthesis({"candidate": {}}, on_site, RULES) is None

    # rendu HTML : verdict en gras et coloré, destination en gras, ligne cible surlignée
    html = sheet.render_html_doc(doc)
    assert "<b>CONTINUER" in html and "color:#1f7a3a" in html and "<b>Twin Port (L, 38 sl)" in html
    assert "EXPLOITER" not in html
    assert sheet.HTML_COLORS["highlight"] in html
    assert "<h2" not in sheet.render_html_doc(doc, header=False)


def test_the_synthesis_lists_every_activity_with_its_rate() -> None:
    """Le guide doit dire ce que vaut CHAQUE façon de jouer ici, pas seulement le meilleur score."""
    guide = {
        "candidate": {
            "system_name": "Twin",
            "status": "recommandable",
            "evidence": {},
            "activity_scores": [
                {
                    "key": "holoscreen_hacking",
                    "label": "Piratage d'holo-écrans",
                    "merits_per_hour": 17254.6,
                    "confidence": "C",
                    "detail": "121 mérites par écran",
                },
                {
                    "key": "bounty_hunting",
                    "label": "Chasse aux primes",
                    "merits_per_hour": 3862.7,
                    "confidence": "A",
                    "detail": "RES Danger mesuré ici",
                },
                {
                    "key": "scan_datalinks",
                    "label": "Scanner des liaisons",
                    "merits_per_hour": None,
                    "confidence": None,
                    "detail": "pas de mégavaisseau",
                },
            ],
            "chosen_activities": ["bounty_hunting"],
        }
    }
    doc = present.synthesis(guide, {}, RULES)
    section = next(s for s in doc.sections if s.title == "Activités ici, par mérites/h")
    rows = next(payload for kind, payload in section.blocks if kind == "table").rows
    # la cochée d'abord, même si une autre paierait mieux ; les autres marquées
    assert [row[0] for row in rows] == [
        "Chasse aux primes",
        "Piratage d'holo-écrans (non cochée)",
        "Scanner des liaisons (non cochée)",
    ]
    assert rows[0][1] == "3 863" and rows[0][2] == "A"
    assert rows[2][1] == "-"  # une activité qui ne paie pas ici le dit, au lieu de disparaître


def test_sheet_marks_the_best_buyer_and_the_target_ring(conn: sqlite3.Connection, settings: Settings) -> None:
    _twin(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    data = sheet.build(conn, twin, NOW, settings=settings, rules=RULES)
    doc = sheet.document(data, settings, RULES, NOW)
    mining = doc.sections[0].blocks[0][1]
    assert mining.columns[0] == "Anneau" and 5 in mining.strong
    marked = [mining.rows[i][0] for i in mining.highlight]
    assert marked == ["2 A Ring"]  # l'anneau de l'option indicative
    retained = doc.sections[1].blocks[0]  # l'option indicative ouvre la section des acheteurs
    assert retained[0] == "strong" and retained[1].startswith("Option de vente indicative : ")
    assert commodity("platinum") in retained[1] and "Twin Port (L, 38 sl)" in retained[1]
    selling = doc.sections[1].blocks[1][1]
    assert selling.columns[1] == "Mérites/t" and selling.columns[4] == "Meilleur acheteur" and 4 in selling.strong
    assert [sheet.plain(selling.rows[i][0]) for i in selling.highlight] == [commodity("platinum")]
    assert not [s for s in doc.sections if s.title.startswith("Vente retenue")]  # plus de doublon
    html = sheet.render_html(data, settings, RULES, NOW)
    assert html.count(sheet.HTML_COLORS["highlight"]) >= 2 and "<b>Twin Port (L, 38 sl)" in html


def test_low_value_cargo_is_flagged(conn: sqlite3.Connection, settings: Settings) -> None:
    from tests.test_candidates import _market

    _twin(conn)
    _market(conn, 17001, "gallite", 13000, 3000, 2)  # acheté ici, mais 8 mérites/t contre 125 pour la platine
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    hold = {"platinum": 40, "indite": 29, "gallite": 10}
    plan = engine.sale_plan(conn, 1700, hold, settings, RULES, twin, NOW)
    guide = {"candidate": twin.as_row(), "system_address": 1700, "sale_plan": plan}
    text = present.low_value_cargo(twin.as_row(), hold, plan, RULES)
    assert text == (
        f"{commodity('indite')} (29 t, estimation des mérites indisponible), "
        f"{commodity('gallite')} (10 t, 8 mérites/t) ; référence {commodity('platinum')} 116 mérites/t"
    )
    doc = present.synthesis(guide, _live(hold=hold, cargo_count=100), RULES)
    labels = dict(doc.facts)
    assert labels["À ignorer"] == text and any(fact.key == "ignore" and fact.strong for fact in doc.facts)
    assert sheet.HTML_COLORS["warn"] in sheet.render_html_doc(doc)
    rows = [
        (t.label, t.state, t.detail, t.group)
        for t in present.here_tasks(guide, _live(hold=hold, cargo_count=100), RULES)
    ]
    assert ("Raffinerie", present.BAD, "à ignorer : " + text, "todo") in rows  # à faire par toi, dans la raffinerie
    # sans marchandise sans intérêt, rien n'est signalé
    clean = engine.sale_plan(conn, 1700, {"platinum": 40}, settings, RULES, twin, NOW)
    assert present.low_value_cargo(twin.as_row(), {"platinum": 40}, clean, RULES) is None


def test_the_synthesis_shows_your_best_measured_rate_as_a_reference(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Ta meilleure boucle mesurée sert de référence : au taux de minage, avec son anneau et sa date."""
    _twin(conn)
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    best = {
        "session_id": 3,
        "system_address": 1800,
        "star_system": "Synuefe KV-K b54-0",
        "body_name": "Synuefe KV-K b54-0 B 11 A Ring",
        "started_at": "2026-09-16T13:24:04Z",
        "mining_per_hour": 67934.0,
        "measured_per_hour": 49658.6,
        "mined_share": 0.731,
    }
    here = {
        **best,
        "session_id": 7,
        "system_address": 1700,
        "star_system": "Twin",
        "mining_per_hour": 19931.1,
        "measured_per_hour": 14542.0,
    }
    guide = {
        "candidate": twin.as_row(),
        "system_address": 1700,
        "sale_plan": None,
        "best_loops": [best],
        "best_loops_here": [here],
    }
    doc = present.synthesis(guide, _live(), RULES)
    # le record n'est plus un fait de tête, qui se lisait comme le potentiel du système affiché (HIP 12314,
    # 18/09/2026) : il vit dans « Repères », nommé comme tel
    assert "Meilleur taux" not in dict(doc.facts)
    text = next(s for s in doc.sections if s.title == "Repères").blocks[0][1]
    # le taux de boucle d'abord : c'est le seul qu'on puisse tenir (20/09/2026 : « un record de plus de
    # 100k mérites/h, c'est normal ? » — c'était le taux de minage seul d'une boucle qui en valait 74 829)
    assert text.startswith("Ton record : 49 659 mérites/h en boucle sur B 11 A Ring (Synuefe KV-K b54-0)")
    assert "67 934 pendant le minage seul (73% du temps)" in text and "16/09" in text
    # et ce que ce système a donné face au record, en boucle lui aussi
    assert "ta meilleure boucle ici : 14 542 en boucle (29% du record)" in text
    # sans boucle mesurée ni premier de la table, pas de repères du tout
    bare = present.synthesis({**guide, "best_loops": []}, _live(), RULES)
    assert not any(s.title == "Repères" for s in bare.sections)


def test_an_excluded_system_says_so_everywhere(conn: sqlite3.Connection, settings: Settings) -> None:
    """HIP 12314, 18/09/2026 : la fiche disait « exclu » (Unoccupied, Acquisition hors périmètre), la synthèse
    « EXPLOITER », et la fiche promettait encore un score et des mérites par tonne. Partout, désormais, la cause
    de l'exclusion et rien qui laisse croire que miner ici paie ; le premier de la table, en gras, dit où aller."""
    _system(conn, 2800, "Libre", None, "Unoccupied")
    _ring(conn, 2800, "Libre", 5, "Libre 2", [("Libre 2 A Ring", "eRingClass_Metalic")])
    _station(conn, 28001, 2800, "Libre Port", "L")
    _market(conn, 28001, "platinum", 57594, 3000, 2)
    candidate = engine.evaluate_one(conn, 2800, "Libre", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    # plus d'exclusion d'office « hors périmètre » : écarté parce que rien de ce qu'Emerit chiffre n'y paie (ni RES ni
    # population pour les primes, minage d'un système inoccupé hors de son périmètre)
    cause = "système inoccupé : aucune activité chiffrée par Emerit n'y paie"
    assert candidate.status == "exclu" and candidate.evidence["exclusion"] == cause
    assert candidate.best_commodity == "platinum" and candidate.system_factor is None  # pas de taux hors sape
    row = candidate.as_row()
    assert engine.exclusion_reason(row) == cause
    doc = sheet.document(sheet.build(conn, candidate, NOW, settings=settings, rules=RULES), settings, RULES, NOW)
    facts = dict(doc.facts)
    assert facts["Statut"] == f"écarté : {cause}" and "score" not in facts["Statut"]
    assert "Taux" not in facts and cause not in facts.get("Notes", "")
    blocks = {s.title: s.blocks for s in doc.sections}
    assert blocks["Score : mérites par heure"] == [("p", f"pas de score : système écarté ({cause})")]
    assert blocks["À faire sur place"] == [("p", f"rien à faire ici pour tes mérites : système écarté ({cause})")]
    selling = blocks["Où vendre ce qui est ici"]
    assert selling[0][1].startswith("Meilleur ordre connu, pour mémoire (système écarté, aucun mérite compté) : ")
    table = next(payload for kind, payload in selling if kind == "table")
    assert all(r[1] == "-" for r in table.rows) and "mérites/t" not in selling[0][1]
    # synthèse et tableau du guide : EXCLU (lu À ÉVITER), la cause, pas de potentiel ; le premier de la table en gras
    top = {"system_address": 1800, "system_name": "Better", "status": "recommandable", "merits_per_hour_est": 900.0}
    guide = {"candidate": row, "system_address": 2800, "sale_plan": None}
    synthesis = present.synthesis(guide, _live(system_address=2800, star_system="Libre", hold={}), RULES, top)
    assert synthesis.status == "EXCLU" and tuple(synthesis.facts[0]) == ("Verdict", f"À ÉVITER : {cause}")
    assert "Potentiel ici" not in dict(synthesis.facts)
    marks = next(s for s in synthesis.sections if s.title == "Repères")
    assert marks.blocks[-1][0] == "strong" and marks.blocks[-1][1].startswith("En tête de tes destinations : Better")
    banner = present.here_banner(guide, _live(system_address=2800, star_system="Libre", hold={}), RULES, top)
    assert banner is not None and banner["text"] == f"À ÉVITER : {cause}"
    assert "contre" not in banner["elsewhere"]["text"]  # pas de « contre ≈ … ici » pour un système qui ne paie pas
    assert f"color:{sheet.status_color('EXCLU')}" in sheet.render_html_doc(synthesis)
    # la soute se vend ici pour les crédits, sans mérites promis
    plan = engine.sale_plan(conn, 2800, {"platinum": 40}, settings, RULES, candidate, NOW)
    assert plan["total_merits"] == 0 and plan["source"] == "système écarté : aucun mérite compté"
    assert plan["items"][0]["best"]["station"] == "Libre Port"


def test_targets_list_the_a_priori_option_with_its_ring(conn: sqlite3.Connection, settings: Settings) -> None:
    """Smethells 97, 18/09/2026 : « Cibles ici » disait « aucune option de vente utilisable » sous « EXPLOITER : viser
    Platinum ». Les options sans anneau désigné (a priori) y figurent, avec l'anneau que leur classe désigne."""
    _system(conn, 2900, "Apriori", "Zemina Torval", "Exploited")
    _ring(
        conn,
        2900,
        "Apriori",
        1,
        "Apriori 1",
        [("Apriori 1 A Ring", "eRingClass_Metalic"), ("Apriori 1 B Ring", "eRingClass_Icy")],
    )
    _station(conn, 29001, 2900, "Apriori Port", "L")
    _market(conn, 29001, "platinum", 212360, 3000, 2)
    candidate = engine.evaluate_one(conn, 2900, "Apriori", settings, RULES, now=NOW, methods=frozenset({"laser"}))
    assert candidate.best_commodity == "platinum" and set(candidate.evidence["ring_options"]) == {"Apriori 1 A Ring"}
    guide = {"candidate": candidate.as_row(), "system_address": 2900, "sale_plan": None}
    doc = present.synthesis(guide, _live(system_address=2900, star_system="Apriori", hold={}), RULES)
    targets = next(s for s in doc.sections if s.title == "Cibles ici, par mérites")
    table = next(value for kind, value in targets.blocks if kind == "table")
    assert any(kind == "note" and "options évaluées séparément" in str(value) for kind, value in targets.blocks)
    row = table.rows[0]
    assert sheet.plain(row[0]) == commodity("platinum") and row[1] == "1 A Ring"
    prior = RULES.frequency_of("platinum", "metallic")
    assert prior is not None and f"a priori ~{prior:.0%}" in row[5] and "hotspot à vérifier" in row[5]


def test_zero_merit_tonnage_keeps_a_real_buyer_and_does_not_claim_sale_is_impossible(conn, settings):
    # Public synthetic observations only; no derived journal table is written.
    from emerit import i18n

    _system(conn, 35700, "Synthetic Cargo", "Zemina Torval", "Exploited")
    _ring(conn, 35700, "Synthetic Cargo", 2, "Synthetic Cargo 1", [("Synthetic Cargo 1 A Ring", "eRingClass_Metalic")])
    _station(conn, 35701, 35700, "Synthetic Cargo Port", "L")
    _market(conn, 35701, "platinum", 200000, 3000, 2)
    repo.upsert_ring_signals(
        conn, 35700, "Synthetic Cargo", 3, "Synthetic Cargo 1 A Ring", {"platinum": 1}, _ago(4), "eddn"
    )
    candidate = engine.evaluate_one(conn, 35700, "Synthetic Cargo", settings, RULES, now=NOW)
    hold = {"platinum": 3}
    plan = engine.sale_plan(conn, 35700, hold, settings, RULES, candidate, NOW, mined_here={})
    best = plan["items"][0]["best"]
    assert best["station"] == "Synthetic Cargo Port" and best["sell_price"] > 0
    assert best["sellable"] == best["merits"] == 0
    for ui, expected in (
        ("fr", "Platine (3 t, aucun tonnage retenu pour les mérites) ; référence Platine 116 mérites/t"),
        ("en", "Platinum (3 t, no tonnage counted for merits); reference: Platinum at 116 merits/t"),
    ):
        text = present.low_value_cargo(candidate.as_row(), hold, plan, RULES, lang=i18n.lang(ui, strict=True))
        assert sheet.plain(text) == expected
