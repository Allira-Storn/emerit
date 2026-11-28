# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""L'écran Ici ne contredit ni la fiche, ni l'écran Destinations, ni la règle qu'il affiche (décision 19), et ne perd
rien de l'ancien Guide : ce que les relectures de la tranche « Ici : le verdict d'abord » ont relevé. Les textes attendus
sont écrits en dur, tels que le code d'avant la tranche les écrivait ; `emerit sheet` est comparé à sa sortie d'avant,
gardée dans `tests/golden`."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import checks, sheet
from emerit.app import present
from emerit.config import Settings
from emerit.storage import repo
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _market, _station, _system
from tests.test_here_screen import _arrive, _candidate, _follow, _stronghold, _top, window  # noqa: F401
from tests.test_verdict import _twin

GOLDEN = Path(__file__).parent / "golden"
ALD = "Arissa Lavigny-Duval"
PLATINUM = commodity("platinum")


def _twin_guide(conn: sqlite3.Connection, settings: Settings, hold: dict[str, int] | None = None) -> dict[str, Any]:
    """Twin (platine et tritium en hotspots distincts) tel que l'écran Ici le reçoit : la fiche de
    `emerit sheet`, son document, le plan de vente de la soute."""
    _twin(conn)
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "192")
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    data = sheet.build(conn, twin, NOW, settings=settings, rules=RULES)
    data["sale_plan"] = engine.sale_plan(conn, 1700, hold, settings, RULES, twin, NOW) if hold else None
    data["document"] = sheet.document(data, settings, RULES, NOW)
    data["system_address"] = 1700
    return data


# --- le bandeau dit ce que l'ancien Guide disait, et le verdict d'anneau n'est jamais perdu --------------------------


def test_the_banner_says_what_the_guide_said_before_the_slice(conn: sqlite3.Connection, settings: Settings) -> None:
    """Les textes du fait « Verdict » de la synthèse avant la tranche, écrits en dur : le bandeau les dit mot pour mot."""
    guide = _twin_guide(conn, settings, {"platinum": 50})
    base = {"system_address": 1700, "star_system": "Twin", "cargo_count": 60, "hold": {"platinum": 50}}
    expected = {
        "EXPLOITER": (
            {**base, "session": {"body_name": "Twin 2 A Ring", "prospected": 0}},
            f"CONTINUER : {PLATINUM} 116 mérites/t sur 2 A Ring (hotspot, Twin Port), meilleure option du système ;"
            " 132 t de soute libre",
        ),
        "NEXT": (
            {**base, "session": {"body_name": "Twin 3 B Ring", "prospected": 17}},
            "CHANGER D'ANNEAU : ici Tritium 33 mérites/t sur 3 B Ring (hotspot, Twin Port) ; mieux :"
            f" {PLATINUM} 116 mérites/t sur 2 A Ring (hotspot, Twin Port)",
        ),
        "STOP": (
            {**base, "cargo_count": 190},
            "VENDRE : soute presque pleine (190/192 t) : fais de la place maintenant (drones en trop), ou va vendre :"
            f" Twin Port, ≈ {present.fmt_merits(5837)} mérites. Ce que la raffinerie traite soute pleine ressort sans"
            " mérite",
        ),
    }
    for state, (live, text) in expected.items():
        banner = present.here_banner(guide, live, RULES)
        assert banner is not None and banner["state"] == state and banner["text"] == text, state
        assert banner["help"] == present.verdict_help(RULES) and "25 %" in banner["help"]  # la marge appliquée
        assert "encore 10 astéroïde(s)" not in banner["text"]


def test_the_ring_verdict_stays_in_the_banner_when_another_verdict_wins(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Soute pleine sur l'anneau glacé, ou une autre activité en tête : le bandeau dit VENDRE ou l'activité, et le
    verdict sur l'anneau où tu es (CHANGER D'ANNEAU) reste dans l'infobulle de sa phrase (G-I-32, G-I-62)."""
    guide = _twin_guide(conn, settings, {"platinum": 50})
    ring = (
        "CHANGER D'ANNEAU : ici Tritium 33 mérites/t sur 3 B Ring (hotspot, Twin Port) ; mieux :"
        f" {PLATINUM} 116 mérites/t sur 2 A Ring (hotspot, Twin Port)"
    )
    live = {
        "system_address": 1700,
        "star_system": "Twin",
        "cargo_count": 190,
        "hold": {"platinum": 50},
        "session": {"body_name": "Twin 3 B Ring", "prospected": 17},
    }
    full = present.here_banner(guide, live, RULES)
    assert full is not None and full["state"] == "STOP" and full["past"] == f"Sur l'anneau où tu es : {ring}"
    # une autre activité mène (la chasse aux primes chiffrée) : son nom et son rendement, le verdict d'anneau en infobulle
    candidate = {
        **guide["candidate"],
        "best_activity": "bounty_hunting",
        "best_activity_label": "Chasse aux primes",
        "merits_per_hour_est": 24000.0,
        "score_confidence": "B",
        "activity_scores": [
            {"key": "bounty_hunting", "label": "Chasse aux primes", "merits_per_hour": 24000.0, "detail": "RES ici"}
        ],
    }
    led = present.here_banner({**guide, "candidate": candidate}, {**live, "cargo_count": 60}, RULES)
    assert led is not None and led["state"] == "activity" and led["past"] == f"Sur l'anneau où tu es : {ring}"
    # hors du système : le verdict de la fiche sur l'anneau de ton dernier drop, dit s'il diffère
    away = present.here_banner({**guide, "verdict": {"text": ring}}, None, RULES)
    assert away is not None and away["past"] == f"Au dernier passage, sur l'anneau de ton dernier drop : {ring}"


def test_the_banner_never_contradicts_the_sheet(conn: sqlite3.Connection, settings: Settings) -> None:
    """La vente du bandeau est dans la table de vente de la fiche, à la même station ; sans soute, la vente retenue est
    la ligne retenue de « Où vendre »."""
    guide = _twin_guide(conn, settings, {"platinum": 50})
    live = {"system_address": 1700, "star_system": "Twin", "cargo_count": 60, "hold": {"platinum": 50}}
    banner = present.here_banner(guide, live, RULES)
    assert banner is not None and banner["sale"] is not None
    selling = sheet.section_by_key(guide["document"], "selling")
    assert selling is not None
    table = next(payload for kind, payload in selling.blocks if kind == "table")
    buyer = table.columns.index("Meilleur acheteur")
    # la vente du plan : sa marchandise a une ligne dans la table de la fiche, à la même station
    row = next(r for r in table.rows if sheet.plain(r[0]) == PLATINUM)
    assert str(row[buyer]).startswith("Twin Port (") and f"{PLATINUM} 50 t → Twin Port (" in banner["sale"]["text"]
    # Sans soute ni taux admis : la cotation indicative est la ligne en évidence de la table.
    retained = present.here_banner({**guide, "sale_plan": None}, None, RULES)
    assert (
        retained is not None
        and retained["sale"]["text"] == f"Vente indicative : {PLATINUM} {present.fmt_merits(200000)} cr/t à Twin Port"
    )
    highlighted = [table.rows[i] for i in sorted(table.highlight)]
    assert [sheet.plain(r[0]) for r in highlighted] == [PLATINUM] and str(highlighted[0][buyer]).startswith(
        "Twin Port ("
    )
    lines = [sheet.plain(str(payload)) for kind, payload in selling.blocks if kind != "table"]
    assert any(
        line.startswith(f"Option de vente indicative : {PLATINUM} {present.fmt_merits(200000)} cr/t") for line in lines
    )


def test_the_banner_yield_is_the_first_ticked_activity(settings: Settings) -> None:
    """Le rendement du bandeau est celui de la première ligne cochée du tableau « Activités ici » de la synthèse."""
    from tests.test_bounties import _prepare

    conn = _prepare(settings)
    try:
        here = engine.evaluate_one(conn, 900, "Chez Nous", settings, RULES, now=NOW)
        guide = {"candidate": here.as_row(), "system_address": 900}
        banner = present.here_banner(guide, None, RULES)
        synthesis = present.synthesis(guide, None, RULES)
    finally:
        conn.close()
    assert banner is not None and synthesis is not None and banner["merits_per_hour"]
    doing = sheet.section_by_key(synthesis, "activities")
    assert doing is not None
    table = next(payload for kind, payload in doing.blocks if kind == "table")
    assert table.rows[0][1] == present.fmt_merits(banner["merits_per_hour"])
    assert table.rows[0][0] == banner["word"] and banner["state"] == "activity"


def test_emerit_sheet_writes_what_it_wrote_before_the_slice(conn: sqlite3.Connection, settings: Settings) -> None:
    _system(conn, 1300, "Nu", "Zemina Torval", "Stronghold")
    _twin(conn)
    _system(conn, 60, "Chez Moi", settings.power, "Fortified")
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "192")
    for address, name in ((1300, "Nu"), (1700, "Twin"), (60, "Chez Moi")):
        candidate = engine.evaluate_one(conn, address, name, settings, RULES, now=NOW)
        data = sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)
        golden = (GOLDEN / f"sheet_{name.lower().replace(' ', '_')}.txt").read_text(encoding="utf-8")
        if name == "Nu":
            assert candidate.best_sell_price is None and candidate.best_activity is None
            assert candidate.evidence["mining_basket_receipt"]["state"] == "unavailable"
            old_rules = (
                "  Règle                      Valeur retenue                                              D'où elle vient\n"
                "  -------------------------  ----------------------------------------------------------  -------------------------------------------------------------------------------------------------------------------------------------\n"
                "  Activité retenue           Vente de ressources minées : non chiffrée                   chaîne complète du minage : débit, panier, prix du jour, pénalités\n"
                "  Effet Powerplay            déstabilisation +15%                                        fichier de règles\n"
                "  Vulnérabilité de la cible  ×1,5                                                        Zemina Torval est vulnérable à la vente de minerai (liste communautaire), mesuré par l'auteur d'Emerit\n"
                "  Pénalités du système       ×0,5                                                        fichier de règles ; pénalités non relevées (SSP, BFP) : comptées au niveau supposé SSP standard / BFP très élevée (fichier de règles)\n"
                "  Minerai                    extrait et vendu dans ce système                            règle du jeu, mesurée par l'auteur d'Emerit\n"
                "  Tonnes sans mérite         raffinage à quai, soute pleine, reprise de porte-vaisseaux  mesuré par l'auteur d'Emerit\n"
            )
            new_rules = (
                "  Règle            Valeur retenue        D'où elle vient\n"
                "  ---------------  --------------------  -----------------\n"
                "  Effet Powerplay  déstabilisation +15%  fichier de règles\n"
            )
            replacements = (
                (
                    "RES non observé : aucun bonus de fragments connu ici, le minage reste possible\n",
                    "RES non observé : aucun bonus de fragments connu ici, le minage reste possible ; estimation du minage indisponible\n",
                ),
                (
                    "  --------------------------  ---------  -----  ------------------------------------------------------------------\n  Vente de ressources minées  -          -      chaîne complète du minage : débit, panier, prix du jour, pénalités\n  pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit\n",
                    "  --------------------------  ---------  -----  ---------------------------------\n  Vente de ressources minées  -          -      estimation du minage indisponible\n  estimation du minage indisponible\n",
                ),
                ("  valeur         inconnu          aucun prix utilisable\n", "  valeur         inconnu          -\n"),
                (old_rules, new_rules),
            )
            for before, after in replacements:
                assert golden.count(before) == 1
                golden = golden.replace(before, after, 1)
        if name == "Chez Moi":
            assert candidate.best_sell_price is None and candidate.best_activity is None
            assert candidate.evidence["mining_basket_receipt"]["state"] == "unavailable"
            old_rules = (
                "  Règle                         Valeur retenue                                              D'où elle vient\n"
                "  ----------------------------  ----------------------------------------------------------  --------------------------------------------------------------------------------\n"
                "  Activité retenue              Vente de ressources minées : non chiffrée                   chaîne complète du minage : débit, panier, prix du jour, pénalités\n"
                "  Effet Powerplay               renforcement -35%                                           fichier de règles (fiche SOTL), jamais mesuré chez toi\n"
                "  Pénalités de déstabilisation  sans objet ici                                              fichier de règles ; pénalités de déstabilisation : sans objet ici (renforcement)\n"
                "  Minerai                       extrait et vendu dans ce système                            règle du jeu, mesurée par l'auteur d'Emerit\n"
                "  Tonnes sans mérite            raffinage à quai, soute pleine, reprise de porte-vaisseaux  mesuré par l'auteur d'Emerit\n"
            )
            new_rules = (
                "  Règle            Valeur retenue     D'où elle vient\n"
                "  ---------------  -----------------  ------------------------------------------------------\n"
                "  Effet Powerplay  renforcement -35%  fichier de règles (fiche SOTL), jamais mesuré chez toi\n"
            )
            replacements = (
                (
                    "RES non observé : aucun bonus de fragments connu ici, le minage reste possible\n",
                    "RES non observé : aucun bonus de fragments connu ici, le minage reste possible ; estimation du minage indisponible\n",
                ),
                (
                    "  --------------------------  ---------  -----  ------------------------------------------------------------------\n  Vente de ressources minées  -          -      chaîne complète du minage : débit, panier, prix du jour, pénalités\n  pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit\n",
                    "  --------------------------  ---------  -----  ---------------------------------\n  Vente de ressources minées  -          -      estimation du minage indisponible\n  estimation du minage indisponible\n",
                ),
                ("  valeur     inconnu       aucun prix utilisable\n", "  valeur     inconnu       -\n"),
                (old_rules, new_rules),
            )
            for before, after in replacements:
                assert golden.count(before) == 1
                golden = golden.replace(before, after, 1)
        if name == "Twin":
            assert candidate.best_sell_price == 200000 and candidate.best_demand == 3000
            receipt = candidate.evidence["mining_basket_receipt"]
            assert receipt["state"] == "not_historical" and receipt["score_merits_per_hour"] is None
            assert candidate.merits_per_hour_est is None
            old_table = (
                "  Marchandise  Mérites/t  Présence ici                                                    Méthode  Meilleur acheteur                                                      Autres acheteurs\n"
                "  -----------  ---------  --------------------------------------------------------------  -------  ---------------------------------------------------------------------  ----------------\n"
                "  Tritium             33  mesuré 14/17 astéroïdes à 14 % sur 3 B Ring ; hotspot 3 B Ring  laser    Twin Port (L, 38 sl) 57 000 cr/t, demande 3 000, il y a 2 h (Ardent)   -\n"
                "  Platine            116  hotspot 2 A Ring                                                laser    Twin Port (L, 38 sl) 200 000 cr/t, demande 3 000, il y a 2 h (Ardent)  -\n"
                "  Osmium             111  a priori (métallique) ~14%                                      laser    Twin Port (L, 38 sl) 190 000 cr/t, demande 3 000, il y a 2 h (Ardent)  -\n"
            )
            new_table = (
                "  Marchandise  Mérites/t  Présence ici                Méthode  Meilleur acheteur                                                      Autres acheteurs\n"
                "  -----------  ---------  --------------------------  -------  ---------------------------------------------------------------------  ----------------\n"
                "  Platine            116  hotspot 2 A Ring            laser    Twin Port (L, 38 sl) 200 000 cr/t, demande 3 000, il y a 2 h (Ardent)  -\n"
                "  Tritium             33  hotspot 3 B Ring            laser    Twin Port (L, 38 sl) 57 000 cr/t, demande 3 000, il y a 2 h (Ardent)   -\n"
                "  Osmium             111  a priori (métallique) ~14%  laser    Twin Port (L, 38 sl) 190 000 cr/t, demande 3 000, il y a 2 h (Ardent)  -\n"
            )
            replacements = (
                ("3 B Ring (mesuré 12%, Twin Port)", "3 B Ring (hotspot, Twin Port)"),
                (
                    "  Retenue par l'évaluation : Platine 200 000 cr/t, demande 3 000, Twin Port (L, 38 sl),",
                    "  Option de vente indicative : Platine 200 000 cr/t, Twin Port (L, 38 sl),",
                ),
                (
                    "  soute          ×1,00             ta soute de 192 t se vend entière ici au prix affiché, quelle que soit la demande (3 000 t)\n",
                    "  soute          ×1,00             Paramètres de référence du calcul : capacité retenue 192 t ; part retenue 100%.\n",
                ),
                (
                    "  prix retenu    200 000 cr/t      meilleur ordre utilisable\n",
                    "  prix retenu    200 000 cr/t      vente indicative\n",
                ),
                ("proportion moyenne relevée 14,5 %", "proportion moyenne indisponible"),
                ("proportion moyenne relevée 11,9 %", "proportion moyenne indisponible"),
                ("proportion moyenne relevée 11,8 %", "proportion moyenne indisponible"),
                ("  Recoupement certain hotspot + RES : Tritium sur 3 B Ring (RES [Danger], mesuré)\n", ""),
                (
                    "  - Bromellite : prix indisponible dans cette vue\n",
                    "  - Bromellite : prix indisponible dans cette vue · méthodes évaluées pour ces anneaux : laser\n",
                ),
                (
                    "  - Platine : Twin Port, 200 000 cr/t (prix relevé), relevé de cette station il y a 2 h\n",
                    "  - Platine : Twin Port, 200 000 cr/t (prix relevé), relevé de cette station il y a 2 h · méthodes évaluées pour ces anneaux : laser\n",
                ),
                (
                    "  - Tritium : Twin Port, 57 000 cr/t (prix relevé), relevé de cette station il y a 2 h\n",
                    "  - Tritium : Twin Port, 57 000 cr/t (prix relevé), relevé de cette station il y a 2 h · méthodes évaluées pour ces anneaux : laser\n",
                ),
                (
                    "  - Eau : prix indisponible dans cette vue\n",
                    "  - Eau : prix indisponible dans cette vue · méthodes évaluées pour ces anneaux : laser\n",
                ),
                (
                    "  Ces cotes ne changent pas l'acheteur retenu pour le calcul.\n",
                    "  Cotes préparées le 14/09/2026 à 20:00:00 UTC.\n"
                    "  Ces cotes ne changent pas l'acheteur retenu pour le calcul.\n",
                ),
                (
                    "  Preuves : signaux FSS cumulés [Danger] ×1 (dernier le 14/09, toi)\n",
                    "  Preuves : signaux FSS cumulés [Danger] ×1 (dernier le 14/09, toi)\n"
                    "  Conseil de soute mêlée indisponible : le lien entre prospections et sessions reste à confirmer.\n",
                ),
                (old_table, new_table),
            )
            for before, after in replacements:
                assert golden.count(before) == 1
                golden = golden.replace(before, after, 1)
            old_detail = "chaîne complète du minage : débit, panier, prix du jour, pénalités"
            new_detail = "estimation du minage : débit, valeur de la tonne, pénalités"
            assert golden.count(old_detail) == 2
            golden = golden.replace(old_detail, new_detail)
            lines = golden.splitlines(keepends=True)
            value_index = next(i for i, line in enumerate(lines) if line.startswith("  valeur "))
            assumption = " ; tout le débit est supposé être du minerai visé : taux possiblement surestimé"
            assert lines[value_index].endswith("\n") and lines[value_index - 2].startswith("  -------------  ")
            lines[value_index] = lines[value_index][:-1] + assumption + "\n"
            lines[value_index - 2] = lines[value_index - 2][:-1] + "-" * len(assumption) + "\n"
            golden = "".join(lines)
        assert sheet.render(data, settings, RULES, NOW) + "\n" == golden, name


# --- A : l'en-tête lit ce que l'évaluation a jugé -------------------------------------------------------------------


def test_the_header_reads_whose_system_it_is_from_the_evaluation() -> None:
    """« De ta puissance » se lit dans l'effet que l'évaluation a trouvé : jamais « tenu par Li Yong-Rui · ici tu
    renforces », même si la puissance donnée à la ligne est périmée."""
    home = _candidate(controlling_power="Li Yong-Rui", powerplay_state="Stronghold", pp_activity="reinforcement")
    assert present.here_line(home, ALD).startswith("Système de ta puissance (Défendu) · ici tu renforces")
    rival = _candidate(controlling_power=ALD, pp_activity="undermining")
    assert present.here_line(rival, ALD).startswith(
        "Système tenu par Arissa Lavigny-Duval (Exploité) · ici tu déstabilises"
    )


def test_the_chip_tooltip_quotes_no_command() -> None:
    point = checks.Point(
        "stations et pads (`emerit enrich`)",
        "stations et pads",
        kind="stations",
        automatic=True,
        commands=("emerit enrich",),
    )
    header = present.here_header(
        {
            "candidate": _candidate(
                status="à vérifier", checklist=[point.text], evidence={"check_points": [point.as_dict()]}
            )
        },
        None,
        ALD,
    )
    assert header["chip_tip"] == "À confirmer sur place :\n☐ stations et pads"


# --- E : ce qui est dit est ce qui est fait ---------------------------------------------------------------------------


def test_the_collection_is_promised_only_when_it_is_on_its_way() -> None:
    """« Emerit les récupère à la prochaine collecte » seulement quand une relecture du système est demandée ; hors
    ligne, coupée, ou déjà faite sans la donnée, le point est à faire par toi, avec son seul geste sur place."""
    point = checks.Point(
        "stations et pads (`emerit enrich`)",
        "stations et pads",
        kind="stations",
        automatic=True,
        commands=("emerit enrich",),
    )
    guide = {
        "candidate": _candidate(
            status="à vérifier", checklist=[point.text], evidence={"check_points": [point.as_dict()]}
        )
    }

    def stations(way: str) -> present.HereTask:
        return next(t for t in present.here_tasks(guide, None, RULES, collect={"enrich": way}) if t.kind == "stations")

    queued = stations("queued")
    assert (
        queued.group == "waiting" and queued.detail == "Emerit les récupère à la prochaine collecte, ou amarre-toi ici"
    )
    assert "Une collecte de ce système est demandée" in queued.tip
    for way, why in (
        ("off", "Collecte automatique coupée"),
        ("done", "déjà relu ce système sur Spansh"),
        ("none", "Aucune collecte de ce système n'est en route"),
    ):
        task = stations(way)
        assert task.group == "todo" and task.state == present.TODO and task.detail == "amarre-toi ici", way
        assert why in task.tip and "collecte" not in task.detail
    # les phrases des manques suivent la même règle
    document = sheet.Document("X", "", [], [sheet.Section("Où vendre", [("p", sheet.NO_STATION)])])
    off = present.here_documents(document, None, _candidate(), {"enrich": "off"})["gaps"]
    assert off[0]["gesture"] == "stations et pads : amarre-toi ici"
    queued_gaps = present.here_documents(document, None, _candidate(), {"enrich": "queued"})["gaps"]
    assert "prochaine collecte" in queued_gaps[0]["gesture"]
    # et la fiche ouverte demande sa collecte pour ces points-là
    assert present.automatic_points(guide["candidate"]) == ["stations et pads (`emerit enrich`)"]


def test_the_engine_says_what_the_collection_will_do(settings: Settings) -> None:
    from emerit.app.engine import AppEngine

    online = AppEngine(settings, enable_journal=False, enable_eddn=False)
    try:
        assert online.collection_state(42) == {"enrich": "none"}
        assert online.request_enrichment(42, "Ici")
        assert online.collection_state(42) == {"enrich": "queued"}
        with online._enrich_lock:  # la relecture est passée (`_job_enrich`), sans la donnée
            online._enrich_first.clear()
            online._enrich_done.add(42)
        assert online.collection_state(42) == {"enrich": "done"}
    finally:
        online.stop()
    offline = AppEngine(replace(settings, offline_mode=True), enable_journal=False, enable_eddn=False)
    try:
        assert offline.collection_state(42) == {"enrich": "off"} and not offline.request_enrichment(42)
    finally:
        offline.stop()


def test_the_sell_routine_names_no_station_when_the_banner_has_a_plan() -> None:
    """Un seul « Vendre » : le bandeau dit où vendre ta soute ; la routine dit ce que la vente mesure."""
    plan = {"items": [{"commodity": "osmium", "tons": 40, "best": {"station": "B"}}], "stations": ["B"]}
    data = {
        "candidate": _candidate(evidence={"rings": RINGS_EVIDENCE}, best_station="A", best_commodity="platinum"),
        "trials": {},
        "system_address": 42,
    }
    routine = {t.kind: t for t in present.here_tasks(data, None, RULES)}
    assert routine["sell"].label == "Mérites par tonne" and "vendre à A" in routine["sell"].detail
    planned = {t.kind: t for t in present.here_tasks({**data, "sale_plan": plan}, None, RULES)}
    assert planned["sell"].label == "Mérites par tonne" and " A" not in planned["sell"].detail
    assert planned["sell"].detail == "ta prochaine vente ici les mesure : les mérites lus après la vente"


RINGS_EVIDENCE = [{"kind": "ring", "ring": "Ici 2 A Ring", "key": "2 a", "class": "metallic"}]


def test_a_ring_known_by_a_drop_counts_as_known() -> None:
    """Un drop vérifié sur « Ici 2 A Ring » sans catalogue des anneaux : l'anneau est connu, la note de RES le propose,
    la ligne du drop vient (Col 999 Sector QQ-Q a0-01, relecture du 28/09/2026)."""
    sites = [{"key": "2 a", "ring": "Ici 2 A Ring", "class": None, "res_class": "res_high", "sources": []}]
    candidate = _candidate(evidence={"sites": sites})
    assert present.rings_known(candidate) and present.site_known(candidate)
    assert [ring for _label, ring in present.ring_choices(candidate)] == ["Ici 2 A Ring"]
    state = present.readings_state(candidate, in_system=False, activities=frozenset({"bounty_hunting"}), now=NOW)
    assert state["res_offered"]
    live = {"system_address": 42, "visit": {"honk_at": None}}
    labels = {t.label for t in present.here_tasks({"candidate": candidate, "system_address": 42}, live, RULES)}
    assert "Drop sur le RES" in labels
    assert present.res_form_key(candidate)[-1] == ("Ici 2 A Ring",)


def test_an_excluded_system_offers_no_gesture_for_what_is_missing() -> None:
    gaps = [{"kind": "stations", "phrase": "Aucune station connue", "gesture": "amarre-toi ici", "phrases": ["x"]}]
    view = present.here_todo([], gaps, _candidate(status="exclu", reasons=["cause"]))
    assert view["gaps"][0]["phrase"] == "Aucune station connue" and view["gaps"][0]["gesture"] == ""
    assert "Système écarté" in view["gaps"][0]["tip"]


def test_mining_points_hold_the_status_only_with_mining_ticked(conn: sqlite3.Connection, settings: Settings) -> None:
    """Un joueur qui ne mine pas n'a rien à prospecter ni aucun marché à attendre : les points du minage ne tiennent le
    statut que minage coché ; un reclassement selon les cases les rend ou les retire, statut compris."""
    _system(conn, 1300, "Nu", "Zemina Torval", "Stronghold")
    mining = engine.evaluate_one(conn, 1300, "Nu", settings, RULES, now=NOW)
    kills = engine.evaluate_one(conn, 1300, "Nu", settings, RULES, now=NOW, activities=frozenset({"power_kills"}))
    assert "stations et pads (`emerit enrich`)" in mining.checklist
    # le porte-vaisseaux n'est pas du minage
    assert kills.checklist == ["absence de Porte-vaisseaux de forteresse (scan FSS sur place)"]
    assert kills.evidence["checklist_all"] == mining.checklist and kills.status == "à vérifier"
    run_id = engine.store(
        conn,
        settings,
        [mining],
        {
            "activities": sorted(engine.DEFAULT_ACTIVITIES),
            engine.ALL_ACTIVITIES_KEY: sorted(engine.SCOREABLE_ACTIVITIES),
        },
    )
    conn.commit()

    def stored() -> list[str]:
        row = conn.execute("SELECT checklist FROM candidates WHERE run_id = ?", (run_id,)).fetchone()
        return json.loads(row["checklist"])

    engine.rerank(conn, run_id, frozenset({"power_kills"}))
    assert stored() == kills.checklist
    engine.rerank(conn, run_id, frozenset(engine.DEFAULT_ACTIVITIES))
    assert stored() == mining.checklist


def test_a_carrier_check_is_only_verified_where_the_rule_asks_for_it(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    """Chez toi, ou hors d'un Stronghold, le honk ne vérifie rien : pas de « carrier forteresse absent » dans ce que tu
    as vérifié, l'évaluation dit « sans objet »."""
    from tests.test_trials import _prepare

    conn = _prepare(settings)
    try:
        target = engine.evaluate_one(conn, 1002, "Target", settings, RULES, now=NOW)  # Fortified, honk valide ce cycle
    finally:
        conn.close()
    assert target.carrier_status == "sans objet" and not any("carrier" in item for item in target.verified)


def test_a_station_less_system_stays_a_destination_for_what_needs_no_station(settings: Settings) -> None:
    """Sans station au pad voulu, le minage n'a rien à vendre ; ce qui se fait n'importe où dans le système (les kills
    de vaisseaux de puissance, mesurés dans tes journaux) y paie encore : le système n'est écarté que si aucune activité
    cochée de cette sorte n'y a de rendement. Un reclassement qui changerait ce jugement demande une réévaluation."""
    from tests.test_power_kills import _prepare

    conn = _prepare(settings)  # des kills payés en sape : la médiane et la cadence sont connues
    try:
        _system(conn, 700, "Eta", "Zemina Torval", "Fortified")
        conn.execute("UPDATE systems SET population = 5000000 WHERE system_address = 700")
        _station(conn, 7001, 700, "Eta Outpost", "S")
        _market(conn, 7001, "platinum", 65000, 9000, 1)
        cause = "aucune station hors carrier avec pad ≥ M"
        mining = engine.evaluate_one(conn, 700, "Eta", settings, RULES, now=NOW)
        assert mining.status == "exclu" and mining.evidence["exclusion"] == cause
        assert mining.evidence["station_free"] == {"cause": cause, "keep_with": ["power_kills"], "excluded": True}
        ticked = frozenset({"power_kills"})
        kills = engine.evaluate_one(conn, 700, "Eta", settings, RULES, now=NOW, activities=ticked)
        assert kills.status != "exclu" and kills.merits_per_hour_est
        assert kills.evidence["station_free"]["excluded"] is False
        # l'activité dans le terme du client (D219), qui garde sa forme au milieu de la phrase
        power_kills = "Élimination de vaisseaux de puissance"
        assert f"{cause} : rien à vendre ici, mais {power_kills} ne demande aucune station" in kills.reasons
        # la table calculée minage seul : cocher les kills changerait le jugement, un reclassement ne suffit pas
        # The displayed exclusion and explanation may be translated independently of the decision.
        mining.evidence["station_free"]["cause"] = "No suitable station"
        mining.evidence["exclusion"] = "No usable landing pad"
        run_id = engine.store(
            conn,
            settings,
            [mining],
            {"activities": sorted(engine.DEFAULT_ACTIVITIES), engine.ALL_ACTIVITIES_KEY: sorted(RULES.activities)},
        )
        conn.commit()
        assert engine.station_free_flips(conn, run_id, ticked | engine.DEFAULT_ACTIVITIES)
        assert not engine.station_free_flips(conn, run_id, frozenset(engine.DEFAULT_ACTIVITIES))
    finally:
        conn.close()


def test_destinations_show_no_yield_for_an_excluded_system() -> None:
    """Le chiffre calculé d'un système écarté n'est promis nulle part : « – (écarté) » dans la colonne, la cause et le
    chiffre ignoré en infobulle, comme le bandeau et la fiche."""
    row = _candidate(status="exclu", reasons=["aucune station"], merits_per_hour_est=7503.0, score_confidence="B")
    assert present.fmt_score(row) == "– (écarté)"
    tips = present.candidate_tooltips(row, RULES, NOW)
    assert tips[present.SCORE_COLUMN].startswith("écarté : aucune station ; ≈ 7")


# --- B : « Mieux ailleurs », la soute inconnue, l'activité en tête ----------------------------------------------------


def test_better_elsewhere_skips_a_destination_that_is_excluded_now() -> None:
    candidate = _candidate()
    top = {**_top(79359.0), "status": "exclu", "reasons": ["cause"]}
    assert present.better_elsewhere(candidate, top, RULES) is None


def test_the_table_note_says_when_the_table_is_older_than_the_evaluation() -> None:
    table = {"merits_per_hour_est": 79359.4, "score_confidence": "A", "status": "recommandable",
             "generated_at": "2026-09-25T12:23:13Z"}  # fmt: skip
    fresh = {"merits_per_hour_est": 6519.9, "score_confidence": "B", "status": "à vérifier"}
    note = present.table_note(fresh, table)
    assert (
        note.startswith("La table des Destinations du 25/09 à ") and "≈ 79" in note and "confiance A, vérifié" in note
    )
    assert present.table_note({**table}, table) == ""
    candidate = _candidate(**{"merits_per_hour_est": 6519.9, "score_confidence": "B", "status": "à vérifier"})
    banner = present.here_banner({"candidate": candidate}, None, RULES, None, table)
    assert banner is not None and note in banner["yield_tip"]
    # la tête des destinations, évaluée à l'instant : le bandeau la cite telle qu'elle vaut maintenant
    top = {**_top(90000.0), "table": {**table, "merits_per_hour_est": 1000.0}}
    better = present.here_banner({"candidate": candidate}, None, RULES, top)
    assert better is not None and better["elsewhere"] is not None
    assert "≈ 90" in better["elsewhere"]["text"] and "238 AL du départ" in better["elsewhere"]["text"]
    assert "La première ligne de ton écran Destinations" in better["elsewhere"]["tip"]
    assert "disait : ≈ 1" in better["elsewhere"]["tip"]


def test_an_unread_hold_is_unknown_not_empty() -> None:
    live = {"system_address": 42, "hold": None, "cargo_count": None}
    banner = present.here_banner({"candidate": _candidate()}, live, RULES)
    assert banner is not None and banner["hold"]["text"] == "Soute inconnue (inventaire non lu)"
    assert banner["hold"]["used"] is None and banner["hold"]["capacity"] is None


def test_an_activity_says_its_yield_first_and_its_derivation_in_the_tooltip() -> None:
    detail = (
        "372 mérites par kill en déstabilisation : unité 59,6 (médiane de 27 kill(s)) × (rang moyen de tes cibles 5,73 + crime"
        " 0,516) ; 19,9 kills à l'heure"
    )
    kills = {
        "best_activity": "power_kills",
        "best_activity_label": "Tuer des vaisseaux de puissance",
        "merits_per_hour_est": 6520.0,
        "score_confidence": "B",
        "activity_scores": [{"key": "power_kills", "merits_per_hour": 6520.0, "detail": detail}],
    }
    banner = present.here_banner({"candidate": _candidate(**kills)}, None, RULES)
    assert banner is not None and banner["phrase"] == "372 mérites par kill en déstabilisation"
    assert banner["detail"] == detail and detail in banner["help"]
    # le nom de l'activité d'après sa clé (le terme du client, D219), jamais le libellé rangé avec la ligne
    assert banner["text"] == (f"Élimination de vaisseaux de puissance : ≈ {present.fmt_merits(6520)} mérites/h estimés")
    assert present.first_clause("RES Danger mesuré ici") == "RES Danger mesuré ici"


def test_each_verdict_word_explains_the_rule_it_applied() -> None:
    nothing = present.here_banner({"candidate": _candidate()}, None, RULES)
    assert nothing is not None and nothing["help"].startswith("Rien à exploiter ici")
    avoid = present.here_banner({"candidate": _candidate(status="exclu", reasons=["cause"])}, None, RULES)
    assert avoid is not None and avoid["help"] == present.verdict_help(RULES)
    unknown = present.here_banner(None, {"star_system": "Nulle Part"}, RULES)
    assert unknown is not None and unknown["help"] == unknown["phrase"]


# --- la fenêtre, hors écran -------------------------------------------------------------------------------------------


def test_the_header_follows_the_power_the_engine_holds(window: Any, settings: Settings) -> None:  # noqa: F811
    """La puissance mémorisée (ou confirmée au premier lancement) remplace celle des réglages de départ dans le
    moteur : l'en-tête lit celle du moteur."""
    window.engine._apply_power("Zemina Torval")
    _follow(window, 1700, "Twin")
    assert window.consulted.here_line.text().startswith("Système de ta puissance (Exploité) · ici tu renforces")


def test_a_pinned_sheet_keeps_the_system_shown(window: Any, settings: Settings) -> None:  # noqa: F811
    """« Épingler » (D221) remplace « Garder cette fiche » (lot B, tranche 4), qui remplaçait la case « Suivre le
    système courant » décochée : épinglé depuis Ici, le système reste dans la barre des écrans ; sa pastille rouvre la
    fiche consultée de ce système, évaluée, et Ici continue de suivre ta position."""
    _arrive(window, 1700, "Twin")
    assert window.here.guide_address == 1700
    window.here.toggle_pin()
    assert window.tabs.currentWidget() is window.here and window.consulted.followed is None
    window.pins.open(1700)
    assert window.consulted.followed == (1700, "Twin") and window.tabs.currentWidget() is window.consulted
    window.consulted.refresh_guide()
    assert window.consulted.guide_address == 1700 and window.consulted._banner["state"] != "unevaluated"
    assert window.here.follow_current and window.here.followed is None


def test_a_system_without_evaluation_shows_why_and_where_to_go(window: Any, settings: Settings) -> None:  # noqa: F811
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    window.engine.live.feed_events([{"timestamp": stamp, "event": "Location", "StarSystem": "Nulle Part"}])
    window.tabs.setCurrentWidget(window.here)
    window.here.refresh_guide()
    assert window.here.here_name.text() == "Nulle Part" and window.here.here_line.text() == ""
    assert window.here.verdict_word.text() == "Système non évalué" and not window.here.here_banner_frame.isHidden()
    for zone in (window.here.here_recap, window.here.here_readings, window.here.here_splitter):
        assert zone.isHidden()
    assert not window.here._here_empty_holder.isHidden() and window.here.here_empty.title.text().startswith(
        "En attendant"
    )
    assert window.here.here_empty.lines_box.isHidden()


def test_the_orientation_lines_go_once_and_for_all(window: Any, settings: Settings) -> None:  # noqa: F811
    from emerit.app.qt import MainWindow
    from emerit.app.system_sheet import HERE_ORIENTED_KEY

    assert not window.consulted._here_oriented
    _follow(window, 1700, "Twin")
    assert window.consulted._here_oriented and window.engine.ui_state(HERE_ORIENTED_KEY) == "1"
    again = MainWindow(window.engine, settings)
    try:
        assert again.here._here_oriented
    finally:
        again.timer.stop()
        window.engine.unsubscribe(again.listener)
        again.close()


def test_the_documents_are_never_squeezed(window: Any, settings: Settings) -> None:  # noqa: F811
    """Une seule facette à la fois, quelle que soit la largeur (lot B, tranche 4 : les deux documents côte à côte
    se coupaient au milieu des mots) ; jamais plus étroite juste au-dessus du seuil de la colonne E qu'en dessous
    (relecture « rendu » : 318 et 388 px à 1 100)."""
    from PySide6.QtWidgets import QApplication

    _follow(window, 1700, "Twin")
    window.show()
    widths = {}
    for width, height in ((1920, 1009), (1520, 793), (1280, 720), (1100, 800), (1099, 800), (944, 1009)):
        window.resize(width, height)
        QApplication.processEvents()
        QApplication.processEvents()
        shown = [view.width() for view in window.consulted.facet_texts.values() if view.isVisibleTo(window)]
        widths[width] = shown
    for width, shown in widths.items():
        assert len(shown) == 1 and shown[0] >= 700, (width, widths)
    window.consulted.show_facet("measures")
    assert window.consulted.facet_texts["measures"].isVisibleTo(window)
    assert not window.consulted.facet_texts["todo"].isVisibleTo(window)
    window.hide()


def test_stacked_tasks_take_the_height_of_their_content(window: Any, settings: Settings) -> None:  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app.system_sheet import HERE_STACKED_SHARE

    _follow(window, 1700, "Twin")
    window.show()
    window.resize(944, 1009)
    for _ in range(3):
        QApplication.processEvents()
    splitter = window.consulted.here_splitter
    assert splitter.orientation() == Qt.Orientation.Vertical
    wanted = window.consulted.here_tasks.content_height(splitter.width())
    total = sum(splitter.sizes())
    assert splitter.sizes()[0] <= max(80, min(wanted, int(total * HERE_STACKED_SHARE))) + 2
    window.hide()


def test_share_cards_are_never_those_of_an_old_dashboard(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    from emerit.app import engine as engine_module
    from emerit.app.engine import AppEngine

    app_engine = AppEngine(settings, enable_journal=False, enable_eddn=False)
    built: list[int] = []

    def strategy() -> dict[str, Any]:
        built.append(1)
        app_engine._strategy_view = {"cards": []}
        app_engine._strategy_at = (time.monotonic(), engine_module.cycle_id(app_engine.clock()))
        return app_engine._strategy_view

    monkeypatch.setattr(app_engine, "strategy", strategy)
    monkeypatch.setattr(app_engine, "strategy_detail", lambda address: {"address": address, "cards": []})
    try:
        app_engine.system_cards(1)
        app_engine.system_cards(1)
        assert built == [1]  # gardé moins d'une minute
        app_engine._strategy_at = (time.monotonic() - engine_module.STRATEGY_FRESH_SECONDS - 1, "x")
        app_engine.system_cards(1)
        assert built == [1, 1]  # plus d'une minute, ou un autre cycle : recalculé
    finally:
        app_engine.stop()


def test_hairline_overflow_shows_no_scroll_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QTextBrowser

    from emerit.app.fit import hide_hairline_scroll

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])
    view = QTextBrowser()
    hide_hairline_scroll(view)
    bar = view.horizontalScrollBar()
    bar.rangeChanged.emit(0, 1)
    assert view.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    bar.rangeChanged.emit(0, 300)
    assert view.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
