# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""L'écran Ici, le verdict d'abord : en-tête (A), bandeau de verdict (B), « Ton bilan ici » (C) et ligne « Relevés »
(D). Le bandeau ne calcule rien lui-même : il lit ce que l'évaluation a déjà calculé, et il dit toujours la même chose
que la synthèse. Les règles de visibilité de la ligne « Relevés » se vérifient hors écran."""

from __future__ import annotations

import dataclasses
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from emerit import candidates as engine
from emerit import sheet, terms
from emerit.app import present
from emerit.checks import Point
from emerit.config import Settings
from emerit.storage import db, repo, schema
from tests.conftest import commodity
from tests.test_candidates import NOW, RULES, _system
from tests.test_verdict import _twin

ALD = "Arissa Lavigny-Duval"
MARGIN = RULES.verification.next_margin


def _candidate(**extra: Any) -> dict[str, Any]:
    """Un système de déstabilisation tenu par Zemina Torval, minage et primes cochés, sans rien d'exploitable connu."""
    base: dict[str, Any] = {
        "system_address": 42,
        "system_name": "Ici",
        "status": "recommandable",
        "controlling_power": "Zemina Torval",
        "powerplay_state": "Exploited",
        "pp_activity": "undermining",
        "penalties_apply": True,
        "bonus": 0.0,
        "vulnerability": 1.0,
        "controlling_faction": "Faction Locale",
        "population": 5_400_000,
        "evidence": {"cargo_capacity": 112},
        "carrier_status": "sans objet",  # hors Stronghold, la règle `[stronghold_carrier]` n'a rien à vérifier
        "chosen_activities": ["sell_mined_resources", "bounty_hunting"],
        "activity_scores": [],
        "checklist": [],
        "reasons": [],
    }
    base.update(extra)
    return base


def _bounty(value: float = 24000.0) -> dict[str, Any]:
    """La chasse aux primes, meilleure activité cochée, telle que l'évaluation la retient."""
    return {
        "best_activity": "bounty_hunting",
        "best_activity_label": "Chasse aux primes",
        "merits_per_hour_est": value,
        "score_confidence": "B",
        "activity_scores": [
            {
                "key": "bounty_hunting",
                "label": "Chasse aux primes",
                "merits_per_hour": value,
                "confidence": "B",
                "detail": "RES Danger mesuré ici",
            },
            {"key": "sell_mined_resources", "label": "Vendre du minerai extrait", "merits_per_hour": None},
        ],
    }


def _top(value: float, address: int = 1800) -> dict[str, Any]:
    return {
        "system_address": address,
        "system_name": "Mieux",
        "status": "recommandable",
        "merits_per_hour_est": value,
        "score_confidence": "A",
        "distance_ly": 238.0,
    }


def _synthesis_verdict(guide: dict[str, Any], live: dict[str, Any] | None, top: dict[str, Any] | None = None) -> str:
    doc = present.synthesis(guide, live, RULES, top)
    assert doc is not None
    return dict(doc.facts)["Verdict"]


# --- B : le bandeau dit ---------------------------------------------------------------------------------------------


def test_the_banner_names_the_best_ticked_activity_when_it_is_not_mining() -> None:
    """« Chasse aux primes : ≈ 24 000 mérites/h » : le nom de l'activité retenue et son rendement, jamais un verdict
    d'anneau ; le rendement et sa confiance à droite, la même ligne que la synthèse."""
    guide = {"candidate": _candidate(**_bounty())}
    banner = present.here_banner(guide, None, RULES)
    assert banner is not None
    estimate = present.fmt_merits(24000)
    assert banner["state"] == "activity" and banner["word"] == "Chasse aux primes"
    assert banner["phrase"] == "RES Danger mesuré ici"  # d'où vient le chiffre
    assert banner["text"] == f"Chasse aux primes : ≈ {estimate} mérites/h estimés"
    assert banner["yield_text"] == f"≈ {estimate} mérites/h · confiance B" and banner["tone"] == "ok"
    assert banner["merits_per_hour"] == 24000.0 and banner["confidence"] == "B"
    assert banner["text"] == _synthesis_verdict(guide, None)  # un propriétaire, deux affichages identiques
    assert "confiance B" in banner["yield_tip"] and banner["yield_tip"].endswith(present.CONFIDENCE_HELP["B"])
    # sans minerai en soute, la vente retenue par l'évaluation n'a rien à dire ici : aucune marchandise retenue
    assert banner["sale"] is None and banner["hold"] is None  # pas dans le système : la soute n'est pas lue


def test_nothing_to_exploit_puts_better_elsewhere_forward() -> None:
    """Rien d'exploitable : « RIEN À EXPLOITER ICI », neutre, et « Mieux ailleurs » en avant, avec son rendement, sa
    confiance, sa distance ; l'ancienne ligne « Ailleurs » de la liste a disparu."""
    candidate = _candidate()
    guide = {"candidate": candidate}
    banner = present.here_banner(guide, None, RULES, _top(79359.0))
    assert banner is not None and banner["state"] == "nothing" and banner["tone"] == "muted"
    assert banner["word"] == "RIEN À EXPLOITER ICI"
    assert banner["phrase"] == "aucune vente exploitable connue dans ce système"
    assert banner["text"] == _synthesis_verdict(guide, None)
    assert banner["yield_text"] == "pas de score" and banner["yield_tip"].startswith("pas de score : ")
    elsewhere = banner["elsewhere"]
    assert elsewhere is not None and elsewhere["strong"] and elsewhere["address"] == 1800
    assert elsewhere["text"] == (
        f"Mieux ailleurs : Mieux · ≈ {present.fmt_merits(79359)} mérites/h (confiance A) · 238 AL du départ"
    )
    # « À faire ici » ne redit ni le verdict ni « Ailleurs » : le bandeau les porte seul
    assert not {"Verdict", "Ailleurs", "Vendre"} & {task.label for task in present.here_tasks(guide, None, RULES)}
    # sans le minage coché, la phrase ne parle plus de vente
    plain = present.here_banner({"candidate": _candidate(chosen_activities=["bounty_hunting"])}, None, RULES)
    assert plain is not None and plain["phrase"] == "aucune activité cochée n'a de rendement connu ici"


def test_better_elsewhere_uses_the_threshold_of_the_ailleurs_line() -> None:
    """« Mieux ailleurs » quand la destination fait au moins `next_margin` de plus qu'ici, la règle des repères de la
    synthèse ; en dessous, rien, nulle part."""
    candidate = _candidate(**_bounty(1000.0))
    enough, short = _top(1000.0 * (1.0 + MARGIN)), _top(1000.0 * (1.0 + MARGIN) - 1.0)
    better = present.better_elsewhere(candidate, enough, RULES)
    assert better is not None and better["mine"] == 1000.0
    assert present.better_elsewhere(candidate, short, RULES) is None
    assert present.better_elsewhere(candidate, {**enough, "system_address": 42}, RULES) is None  # c'est ici
    for top, shown in ((enough, True), (short, False)):
        banner = present.here_banner({"candidate": candidate}, None, RULES, top)
        assert banner is not None and (banner["elsewhere"] is not None) is shown
        assert banner["elsewhere"] is None or not banner["elsewhere"]["strong"]  # ici paie : pas en avant
        marks = present.landmarks({}, candidate, top, RULES)
        assert marks is not None and (marks.blocks[-1][0] == "strong") is shown
    banner = present.here_banner({"candidate": candidate}, None, RULES, enough)
    assert banner is not None and banner["elsewhere"]["text"].endswith(f"contre ≈ {present.fmt_merits(1000)} ici")


def test_an_excluded_system_is_to_avoid_with_its_cause() -> None:
    cause = "système inoccupé : aucune activité chiffrée par Emerit n'y paie"
    candidate = _candidate(status="exclu", reasons=[cause], evidence={"exclusion": cause}, **_bounty())
    guide = {"candidate": candidate}
    banner = present.here_banner(guide, None, RULES, _top(900.0))
    assert banner is not None and banner["state"] == "EXCLU" and banner["word"] == "À ÉVITER"
    assert (
        banner["phrase"] == cause and banner["tone"] == "danger" and banner["text"] == _synthesis_verdict(guide, None)
    )
    assert banner["yield_text"] == "" and banner["warning"] == ""  # rien à promettre ici
    assert banner["merits_per_hour"] is None and banner["confidence"] is None
    assert banner["elsewhere"] is not None and banner["elsewhere"]["strong"]


def test_mining_that_pays_nothing_here_is_to_avoid_unless_another_activity_leads() -> None:
    blocked = {
        "key": "sell_mined_resources",
        "label": "Vendre du minerai extrait",
        "merits_per_hour": None,
        "blocked": "carrier",
        "detail": "⊘ le Porte-vaisseaux de forteresse de Zemina Torval l'annule ici",
    }
    guide = {"candidate": _candidate(activity_scores=[blocked])}
    banner = present.here_banner(guide, None, RULES)
    stop = "minage sans mérite ici (le Porte-vaisseaux de forteresse de Zemina Torval l'annule ici)"
    assert banner is not None and banner["state"] == "EXCLU" and banner["phrase"] == stop
    assert banner["text"] == _synthesis_verdict(guide, None)
    # une autre activité cochée paie ici : c'est elle que le bandeau annonce
    kills = {**_bounty(9148.0), "activity_scores": [blocked, *_bounty(9148.0)["activity_scores"][:1]]}
    led = present.here_banner({"candidate": _candidate(**kills)}, None, RULES)
    assert led is not None and led["state"] == "activity" and led["word"] == "Chasse aux primes"


def test_the_jurisdiction_warning_is_said_once_under_the_verdict() -> None:
    """Décision 6 : chez la faction suivie, l'activité retenue porte l'avertissement en tête de son détail ; le bandeau
    le dit une fois, sur sa propre ligne, et garde le reste du détail comme phrase."""
    warning = (
        "⚠ Survey Union. fait la loi ici : ne tire que sur les agents de Li Yong-Rui, jamais sur la police ni sur ses"
        " vaisseaux."
    )
    detail = warning.removesuffix(".") + " ; 458 mérites par kill ici"
    kills = {
        "best_activity": "power_kills",
        "best_activity_label": "Tuer des vaisseaux de puissance",
        "merits_per_hour_est": 8065.0,
        "score_confidence": "A",
        "activity_scores": [{"key": "power_kills", "merits_per_hour": 8065.0, "confidence": "A", "detail": detail}],
    }
    evidence = {"jurisdiction": {"faction": "Survey Union.", "system": True, "port": False}}
    candidate = _candidate(controlling_power="Li Yong-Rui", evidence=evidence, **kills)
    banner = present.here_banner({"candidate": candidate}, None, RULES)
    assert banner is not None and banner["warning"] == warning
    assert banner["phrase"] == "458 mérites par kill ici" and warning not in banner["phrase"]
    synthesis = present.synthesis({"candidate": candidate}, None, RULES)
    assert synthesis is not None and dict(synthesis.facts)[present.FOLLOWED_FACT] == warning


def test_a_full_hold_says_sell_with_the_sale_plan_and_the_gauge() -> None:
    plan = {
        "items": [
            {
                "commodity": "platinum",
                "tons": 110,
                "best": {
                    "station": "Alder Prospect",
                    "pad": "L",
                    "station_type": "Outpost",
                    "dist_ls": 1240,
                    "sell_price": 240500,
                    "demand": 5000,
                    "merits": 9800,
                    "fresh": True,
                },
            }
        ],
        "stations": ["Alder Prospect"],
        "total_merits": 9800,
        "total_tons": 110,
        "source": "loi des mérites",
    }
    guide = {"candidate": _candidate(**_bounty()), "sale_plan": plan}
    live = {"system_address": 42, "hold": {"platinum": 110}, "cargo_count": 111, "ship": "type8"}
    banner = present.here_banner(guide, live, RULES)
    assert banner is not None and banner["state"] == "STOP" and banner["word"] == "VENDRE"
    assert banner["tone"] == "danger" and banner["text"] == _synthesis_verdict(guide, live)
    sale = banner["sale"]
    platinum = commodity("platinum")
    assert sale is not None and sale["text"].startswith(f"Vendre : {platinum} 110 t → Alder Prospect (L")
    assert sale["text"].endswith(f"≈ {present.fmt_merits(9800)} mérites")
    # le détail en infobulle : les lignes « Vendre » de la liste, mot pour mot
    assert sale["tip"].splitlines() == [text for _l, _s, text in present._sale_plan_rows(plan)]
    hold = banner["hold"]
    assert hold is not None and hold["full"] and hold["used"] == 111 and hold["capacity"] == 112
    assert hold["text"] == "110 t de minerai · 1 t libres sur 112"
    assert hold["tip"].startswith("Type-8 : 110 t de minerai")  # le total de « Soute et destinations »
    empty = present.here_banner(
        {"candidate": _candidate()}, {"system_address": 42, "hold": {}, "cargo_count": 22}, RULES
    )
    assert empty is not None and empty["hold"]["text"] == "Soute vide (22 drones) · 90 t libres sur 112"
    assert not empty["hold"]["full"]


def test_the_banner_matches_the_synthesis_on_real_evaluations(conn: sqlite3.Connection, settings: Settings) -> None:
    """Sur une évaluation réelle (Twin : platine et tritium en hotspots distincts), le bandeau dit ce que dit
    la synthèse : CONTINUER sur l'anneau de la platine, CHANGER D'ANNEAU sur l'anneau glacé, VENDRE soute pleine."""
    _twin(conn)
    repo.set_meta(conn, repo.CARGO_CAPACITY_META_KEY, "192")
    twin = engine.evaluate_one(conn, 1700, "Twin", settings, RULES, now=NOW)
    plan = engine.sale_plan(conn, 1700, {"platinum": 50}, settings, RULES, twin, NOW)
    guide = {"candidate": twin.as_row(), "system_address": 1700, "sale_plan": plan}
    base = {"system_address": 1700, "star_system": "Twin", "cargo_count": 60, "hold": {"platinum": 50}}
    cases = {
        "EXPLOITER": {**base, "session": {"body_name": "Twin 2 A Ring", "prospected": 0}},
        "NEXT": {**base, "session": {"body_name": "Twin 3 B Ring", "prospected": 17}},
        "STOP": {**base, "cargo_count": 190},
    }
    words = {"EXPLOITER": "CONTINUER", "NEXT": "CHANGER D'ANNEAU", "STOP": "VENDRE"}
    tones = {"EXPLOITER": "ok", "NEXT": "warn", "STOP": "danger"}
    for state, live in cases.items():
        banner = present.here_banner(guide, live, RULES)
        assert banner is not None and banner["state"] == state and banner["word"] == words[state], state
        assert banner["text"] == _synthesis_verdict(guide, live) and banner["tone"] == tones[state]
        assert banner["sale"] is not None and banner["sale"]["text"].startswith(f"Vendre : {commodity('platinum')}")


def test_a_system_without_evaluation_says_so_and_why() -> None:
    banner = present.here_banner(None, {"star_system": "Nulle Part"}, RULES)
    assert banner is not None and banner["state"] == "unevaluated" and banner["word"] == "Système non évalué"
    assert banner["phrase"] and banner["tone"] == "muted" and banner["elsewhere"] is None
    assert present.here_banner(None, None, RULES) is None  # aucun système : pas de bandeau
    failed = present.unevaluated_banner("fiche impossible : base verrouillée")
    assert failed["text"] == "Système non évalué : fiche impossible : base verrouillée"


# --- A : l'en-tête ----------------------------------------------------------------------------------------------------


def test_the_header_says_whose_system_it_is_and_what_you_do_there() -> None:
    """La ligne en clair remplace « Arissa Lavigny-Duval / Stronghold » : à qui, quoi, le bonus que le score compte, la
    faction, la population ; la pastille compte les points à confirmer sur place."""
    home = _candidate(
        controlling_power=ALD,
        powerplay_state="Stronghold",
        pp_activity="reinforcement",
        penalties_apply=False,
        bonus=-0.35,
        controlling_faction="Survey Union.",
        status="à vérifier",
        checklist=["mérites du renforcement jamais mesurés", "stations et pads"],
    )
    header = present.here_header({"candidate": home, "target": "squad"}, None, ALD)
    assert header["line"] == (
        "Système de ta puissance (Défendu) · ici tu renforces, mérites −35 % · Survey Union. contrôle · 5,4 M hab."
    )
    assert header["chip"] == "? à confirmer sur place : 2 points" and header["status"] == "à vérifier"
    assert header["chip_tip"].splitlines() == [
        "À confirmer sur place :",
        "☐ mérites du renforcement jamais mesurés",
        "☐ stations et pads",
    ]
    # l'état de la ligne dans l'autre client (décision 3), puis le contexte de l'évaluation
    assert header["target"] == "squad"
    assert header["line_tip"] == terms.tip("pp_state", "Stronghold") + "\n\n" + engine.context_text(home)
    # chez une puissance rivale : la sape, sa vulnérabilité et la cible du jour de ta puissance, comme le score les compte
    rival = _candidate(vulnerability=1.5, focused=True)
    line = present.here_line(rival, ALD)
    assert line.startswith("Système tenu par Zemina Torval (Exploité) · ici tu déstabilises, vente de minerai ×1,5,")
    # la cible Powerplay de ta puissance, nommée, avec son viseur : jamais une de tes cibles ★ ou ☆
    assert "⌖ cible Powerplay d'Arissa Lavigny-Duval aujourd'hui" in line and "★" not in line and "☆" not in line
    assert "mérites" not in line  # aucun bonus compté : rien
    assert present.here_line(_candidate(controlling_power=None, powerplay_state="Unoccupied"), ALD).startswith(
        "Système inoccupé"
    )
    excluded = present.here_header({"candidate": _candidate(status="exclu", reasons=["cause"])}, None, ALD)
    assert excluded["chip"] == "⊘ écarté" and excluded["chip_tip"] == "cause"
    waiting = present.here_header(None, None, ALD)
    assert waiting["name"] == "Aucun système" and waiting["chip"] == "" and not waiting["known"]


# --- C : ton bilan ici ------------------------------------------------------------------------------------------------


def test_the_recap_is_a_total_and_two_short_lines() -> None:
    data = {
        "address": 1,
        "period": "tick",
        "period_label": "depuis le tick",
        "faction": "Survey Union.",
        "system": {
            "name": "Lumen Vale",
            "power": ALD,
            "state": "Stronghold",
            "total_merits": 2278,
            "merits": {"reinforcement": 2278},
            "cp": {"reinforcement": 876},
            "faction": {"missions": 1, "influence_up": 2, "bounties": 12_400_000},
            "faction_present": True,
            "influence": 0.763,
            "influence_delta": 0.012,
            "last_at": "2026-09-25T19:04:00Z",
        },
    }
    summary = present.here_summary(data)
    assert summary["total"] == f"{present._thousands(2278)} mérites" and summary["empty"] == ""
    assert summary["lines"][0].startswith("renforcement ") and "876" in summary["lines"][0]
    assert summary["lines"][1] == (
        "<b>Survey Union.</b> : 1 mission (+2), primes 12,4 M cr · influence 76,3 % (+1,2 pt infl.)"
    )
    assert summary["last"].startswith("dernière action ")
    assert summary["tip"] == present.here_activity_html(data)  # la phrase complète, en infobulle
    assert present.here_summary({"address": None, "period_label": "x"})["empty"] == "en attente d'un système"
    assert (
        present.here_summary({"address": 1, "system": None, "period_label": "x"})["empty"] == "rien ici sur la période"
    )


# --- D : la ligne « Relevés » -----------------------------------------------------------------------------------------


def test_the_readings_line_follows_its_rules() -> None:
    rings = {"rings": [{"kind": "ring", "ring": "Ici 2 A Ring", "key": "2 a", "class": "metallic"}]}
    mining = frozenset({"sell_mined_resources"})
    rival = _candidate(evidence=rings)
    # sape, dans le système, rien de saisi : ouverte d'office ; ailleurs ou déjà saisi : non
    assert present.readings_state(rival, in_system=True, activities=mining, now=NOW)["urgent"]
    assert not present.readings_state(rival, in_system=False, activities=mining, now=NOW)["urgent"]
    entered = present.readings_state({**rival, "ssp": "high"}, in_system=True, activities=mining, now=NOW)
    assert entered["penalties_entered"] and not entered["urgent"] and entered["penalties_offered"]
    state = present.readings_state(rival, in_system=False, activities=mining, now=NOW)
    assert state["summary"].startswith("Pénalités de déstabilisation : non relevées")
    assert state["res_offered"] and state["summary"].endswith("Site d'extraction : " + state["res_text"])
    # chez toi : pas de formulaire, jamais ouverte d'office, le résumé le dit
    home = _candidate(controlling_power=ALD, pp_activity="reinforcement", penalties_apply=False)
    here = present.readings_state(home, in_system=True, activities=mining, now=NOW)
    assert not here["penalties_offered"] and not here["urgent"]
    assert here["summary"].startswith("Pénalités de déstabilisation : sans objet ici (renforcement)")
    # anneaux inconnus : pas de formulaire de RES ; ni minage ni primes cochés : sans objet
    assert here["res_text"] == "anneaux inconnus : la note sera possible après un scan" and not here["res_offered"]
    kills = present.readings_state(rival, in_system=False, activities=frozenset({"power_kills"}), now=NOW)
    assert not kills["res_offered"] and kills["res_text"].startswith("sans objet")
    bounty = present.readings_state(rival, in_system=False, activities=frozenset({"bounty_hunting"}), now=NOW)
    assert bounty["res_offered"]


def test_the_default_target_is_the_squadron_when_one_is_known() -> None:
    """Décision 9 : un nom d'escadron (relevé ou saisi) fait une cible d'escadron ; la faction seule, une cible perso."""
    assert present.default_target_kind({"name": "VALE SURVEY"}) == "squad"
    assert present.default_target_kind({"name": "  ", "faction": "Survey Union."}) == "perso"
    assert present.default_target_kind(None) == "perso"


def test_a_session_is_live_while_the_journal_is_fresh() -> None:
    now = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    stamp = (now - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert present.session_live({"in_game": True, "last_journal_at": stamp}, now)
    assert not present.session_live({"in_game": False, "last_journal_at": stamp}, now)
    old = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert not present.session_live({"in_game": True, "last_journal_at": old}, now)
    assert present.opening_screen({"in_game": True, "last_journal_at": stamp}, now) == "guide"


# --- E : « À faire ici » ----------------------------------------------------------------------------------------------

RINGS = {"rings": [{"kind": "ring", "ring": "Ici 2 A Ring", "key": "2 a", "class": "metallic"}]}


def _stronghold(**extra: Any) -> dict[str, Any]:
    """Un Stronghold de Zemina Torval que tu déstabilises, carrier forteresse jamais vérifié ce cycle, anneaux connus."""
    points = [
        Point(
            "stations et pads (`emerit enrich`)",
            "stations et pads",
            kind="stations",
            automatic=True,
            commands=("emerit enrich",),
        ),
        Point(
            "absence de Porte-vaisseaux de forteresse (scan FSS sur place)",
            "absence de Porte-vaisseaux de forteresse",
            "scan FSS sur place",
            kind="carrier",
        ),
        Point(
            "teneur en Platine sur Ici 2 A Ring à vérifier (prospecter au moins 10 astéroïdes)",
            "teneur en Platine sur Ici 2 A Ring à vérifier",
            "prospecter au moins 10 astéroïdes",
            kind="prospect",
        ),
    ]
    base = _candidate(
        powerplay_state="Stronghold",
        status="à vérifier",
        carrier_status="inconnu",
        evidence=dict(RINGS),
        checklist=[
            "stations et pads (`emerit enrich`)",
            "absence de Porte-vaisseaux de forteresse (scan FSS sur place)",
            "teneur en Platine sur Ici 2 A Ring à vérifier (prospecter au moins 10 astéroïdes)",
        ],
    )
    base.update(extra)
    base["evidence"] = {
        **base["evidence"],
        "check_points": [point.as_dict() for point in points] if "checklist" not in extra else [],
    }
    return base


def _groups(tasks: list[present.HereTask]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {"todo": [], "waiting": [], "done": []}
    for task in tasks:
        groups[task.group].append(task.label)
    return groups


def test_the_tasks_fall_into_three_groups_and_say_who_acts() -> None:
    """Honk fait, présence en cours, carrier en cours de vérification : chaque ligne dans son groupe ; le point de la
    liste qui dit la même chose qu'une mesure en direct passe dans son infobulle, et la colonne d'état dit qui agit."""
    candidate = _stronghold(evidence={**RINGS, "verified": ["hotspot Platine sur Ici 2 A Ring"]})
    live = {
        "system_address": 42,
        "visit": {"honk_at": "2026-09-14T12:00:00Z", "dwell_seconds": 120, "carrier_status": "en cours"},
    }
    tasks = present.here_tasks({"candidate": candidate, "system_address": 42}, live, RULES)
    assert _groups(tasks) == {
        "todo": ["Drop sur le RES", "Mérites par tonne", "Teneur en Platine sur Ici 2 A Ring à vérifier"],
        "waiting": ["Présence après le honk", "Porte-vaisseaux de forteresse", "Stations et pads"],
        "done": ["Honk FSS", "Hotspot Platine sur Ici 2 A Ring"],
    }
    by_label = {task.label: task for task in tasks}
    # la vérification du carrier en direct l'emporte sur le point de la liste, qui passe dans son infobulle
    carrier = by_label["Porte-vaisseaux de forteresse"]
    assert (
        carrier.state == present.WAIT
        and "Aussi : Absence de Porte-vaisseaux de forteresse : scan FSS sur place" in carrier.tip
    )
    # le point de teneur, plus précis, l'emporte sur la ligne de prospection encore à faire : il n'y en a qu'une
    assert [t.kind for t in tasks].count("prospect") == 1
    assert (
        "Aussi : Prospection : prospecter l'anneau du site ; le nombre d'astéroïdes distincts reste à confirmer"
        in by_label[_groups(tasks)["todo"][-1]].tip
    )
    view = present.here_todo(tasks, [], candidate)
    todo, waiting, done = view["groups"]
    assert (todo["title"], todo["count"]) == ("À faire par toi, sur place", 3)
    assert (waiting["title"], waiting["count"], done["count"]) == ("En attente de données (automatique)", 3, 2)
    assert {t["who"] for t in todo["tasks"]} == {"toi"} and {t["who"] for t in waiting["tasks"]} == {"Emerit"}
    assert {t["who"] for t in done["tasks"]} == {"fait"} and done["tasks"][0]["glyph"] == "✓"
    stations = waiting["tasks"][-1]
    assert stations["glyph"] == "…" and stations["detail"] == (
        "Emerit les récupère à la prochaine collecte, ou amarre-toi ici"
    )
    assert "tient le statut « à confirmer sur place »" in stations["tip"]
    assert view["empty"] == ""


def test_no_task_quotes_a_terminal_command() -> None:
    """Ce qu'Emerit obtient seul attend la prochaine collecte, avec le geste sur place qui l'apporte tout de suite :
    plus aucune consigne ne cite une commande de terminal."""
    checks = [
        "stations et pads (`emerit enrich`)",
        "prix et demande (`emerit enrich` ou `emerit markets`)",
        "prix et demande à jour",
        "classe de l'anneau (`emerit enrich`)",
        "classe de Ici 2 A Ring inconnue (`emerit enrich`)",
        "classe de l'anneau du site (Ici 2 A Ring) inconnue : scan du corps ou `emerit enrich`",
        "corps posables du système (scan FSS sur place ou `emerit enrich`)",
        "état Powerplay",
    ]
    labels = [
        "Stations et pads",
        "Prix et demande",
        "Prix et demande à jour",
        "Classe de l'anneau",
        "Classe de Ici 2 A Ring inconnue",
        "Classe de l'anneau du site (Ici 2 A Ring) inconnue",
        "Corps posables du système",
        "État Powerplay",
    ]
    kinds = ["stations", "orders", "orders", "ring_class", "ring_class", "ring_class", "bodies", "powerplay"]
    points = [
        Point(text, label, kind=kind, automatic=True, commands=("emerit enrich",))
        for text, label, kind in zip(checks, labels, kinds, strict=True)
    ]
    candidate = _candidate(checklist=checks, evidence={"check_points": [point.as_dict() for point in points]})
    tasks = present.here_tasks({"candidate": candidate}, None, RULES)
    assert [t.label for t in tasks] == labels
    assert all(t.group == "waiting" and t.state == present.WAIT for t in tasks)
    assert not any("`" in t.label + t.detail or "emerit " in t.label + t.detail for t in tasks)
    assert tasks[0].detail == "Emerit les récupère à la prochaine collecte, ou amarre-toi ici"


def test_mining_lines_need_mining_ticked_and_a_known_site() -> None:
    """Prospection, drop sur le RES et routine du minage : seulement quand le minage est coché et qu'un anneau ou un
    corps posable est connu (le drop : un anneau, et le minage ou la chasse aux primes cochés). Ce qui a eu lieu se
    dit toujours."""
    live = {"system_address": 42, "visit": {"honk_at": None}}

    def labels(candidate: dict[str, Any], state: dict[str, Any] | None = live, **kw: Any) -> set[str]:
        return {t.label for t in present.here_tasks({"candidate": candidate, "system_address": 42}, state, RULES, **kw)}

    unknown = _candidate(evidence={})
    assert labels(unknown) == {"Honk FSS"}
    assert {"Drop sur le RES", "Prospection"} <= labels(_candidate(evidence=dict(RINGS)))
    # un corps posable : la prospection, pas le drop sur un RES (il n'y en a que dans les anneaux)
    body = labels(_candidate(evidence={}, landable_bodies=2))
    assert "Prospection" in body and "Drop sur le RES" not in body
    # la chasse aux primes seule : le drop sur le RES, pas la prospection
    hunt = labels(_candidate(evidence=dict(RINGS)), activities=frozenset({"bounty_hunting"}))
    assert "Drop sur le RES" in hunt and "Prospection" not in hunt
    assert labels(_candidate(evidence=dict(RINGS)), activities=frozenset({"power_kills"})) == {"Honk FSS"}
    # une session en cours : ses mesures se disent, site connu ou non
    session = {**live, "session": {"prospected": 3, "materials": {}, "tons": 4, "duration_s": 300}}
    assert {"Prospection", "Session de minage"} <= labels(unknown, session)
    # hors du système : la routine de la fiche, aux mêmes conditions
    assert labels(unknown, None) == set()
    assert {"Drop sur le RES", "Prospection", "Mérites par tonne"} <= labels(_candidate(evidence=dict(RINGS)), None)


def test_the_carrier_line_only_where_the_rule_makes_it_useful() -> None:
    """Règle `[stronghold_carrier]` : un carrier hostile n'annule que la déstabilisation, et ne se déploie que dans un Stronghold ;
    l'évaluation dit la vérification « sans objet » ailleurs (et chez toi). Un carrier vu se dit toujours."""
    visit = {"honk_at": "2026-09-14T12:00:00Z", "dwell_seconds": 30, "carrier_status": "en cours"}
    honked = {"system_address": 42, "visit": visit}

    def carrier(candidate: dict[str, Any], state: dict[str, Any] = honked, rules: Any = RULES) -> list[str]:
        tasks = present.here_tasks({"candidate": candidate}, state, rules)
        return [f"{t.label}:{t.group}" for t in tasks if t.kind in ("carrier", "presence")]

    assert carrier(_stronghold(checklist=[])) == [
        "Présence après le honk:waiting",
        "Porte-vaisseaux de forteresse:waiting",
    ]
    unhonked = {"system_address": 42, "visit": {"honk_at": None}}
    assert carrier(_stronghold(checklist=[]), unhonked) == ["Porte-vaisseaux de forteresse:todo"]
    assert present.carrier_check_useful(_stronghold(), RULES)
    # hors Stronghold, chez toi, déjà vérifié ce cycle, système écarté : rien à vérifier
    for other in (
        _candidate(carrier_status="sans objet"),
        _stronghold(carrier_status="absent", checklist=[]),
        _stronghold(status="exclu", reasons=["cause"], checklist=[]),
    ):
        assert carrier(other) == [] and not present.carrier_check_useful(other, RULES)
    # la règle coupée dans le fichier (`exclude_when_present = false`) : le carrier ne compte plus, sa ligne non plus
    off = dataclasses.replace(RULES, exclude_stronghold_carrier=False)
    assert carrier(_stronghold(checklist=[]), rules=off) == []
    # un carrier vu pendant la visite : un fait, dit même là où la vérification ne sert pas
    seen = {**honked, "visit": {**honked["visit"], "carrier_status": "présent", "carrier_name": "Stronghold Carrier"}}
    assert carrier(_candidate(carrier_status="sans objet"), seen) == ["Porte-vaisseaux de forteresse:done"]


def test_the_list_says_why_it_is_empty() -> None:
    assert present.here_todo([], [], _candidate())["empty"] == "rien : tout est vérifié"
    assert present.here_todo([], [], None)["empty"] == "rien à lister tant que ce système n'est pas évalué"
    excluded = _candidate(status="exclu", reasons=["cause"])
    assert present.here_todo([], [], excluded)["empty"] == "rien à faire ici pour tes mérites : système écarté"
    waiting = present.HereTask("Stations et pads", present.WAIT, "…", "waiting", "stations")
    assert present.here_todo([waiting], [], _candidate())["empty"] == "rien à faire par toi pour l'instant"


# --- un propriétaire par information : les documents filtrés, `emerit sheet` intact -------------------------------------


def _bare(conn: sqlite3.Connection, settings: Settings) -> dict[str, Any]:
    """Un Stronghold de Zemina Torval dont on ne sait rien : ni anneau, ni station, ni marché ; sa fiche comme
    `emerit sheet` la construit."""
    from emerit import sheet

    _system(conn, 1300, "Nu", "Zemina Torval", "Stronghold")
    candidate = engine.evaluate_one(conn, 1300, "Nu", settings, RULES, now=NOW)
    return sheet.build(conn, candidate, NOW, settings=settings, rules=RULES)


def test_the_window_filters_the_documents_and_gathers_what_is_missing(
    conn: sqlite3.Connection, settings: Settings
) -> None:
    from emerit import sheet

    data = _bare(conn, settings)
    document = sheet.document(data, settings, RULES, NOW)
    before = sheet.render_text(document)
    guide = {**data, "document": document, "system_address": 1300}
    synthesis = present.synthesis(guide, None, RULES)
    shown = present.here_documents(document, synthesis, data["candidate"])
    fiche, summary = shown["sheet"], shown["synthesis"]
    # les faits et la section que les zones de l'écran portent sortent de la fiche ; son titre garde le nom seul
    assert not {"Statut", sheet.CHECKLIST_FACT, "Verdict"} & {label for label, _v in fiche.facts}
    assert sheet.TODO_TITLE not in [s.title for s in fiche.sections] and fiche.status == "" and fiche.name == "Nu"
    assert not {"Verdict", present.FOLLOWED_FACT} & {label for label, _v in summary.facts} and summary.status == ""
    # les phrases qui disent ce qui manque sortent des documents, une par sorte, avec le geste qui la comble
    text = sheet.render_text(fiche) + sheet.render_text(summary)
    for phrase in (sheet.RINGS_UNKNOWN, sheet.NO_STATION, sheet.NO_ORDER, present.NO_TARGET):
        assert phrase not in text
    gaps = {gap["kind"]: gap for gap in shown["gaps"]}
    assert gaps["rings"]["phrase"] == "Anneaux : inconnus"
    assert (
        gaps["stations"]["gesture"]
        == "stations et pads : Emerit les récupère à la prochaine collecte, ou amarre-toi ici"
    )
    assert gaps["orders"]["phrases"] == [
        "Aucun ordre exploitable connu : rien à retenir pour l'évaluation.",
        "aucune option de vente utilisable connue dans ce système",
    ]
    assert not any("`" in gap["phrase"] + gap["gesture"] for gap in shown["gaps"])
    # ce que dit déjà une ligne de « À faire ici » (stations et pads) n'est pas redit en pied : il passe dans son
    # infobulle, et le bloc garde le reste
    tasks = present.here_tasks(guide, None, RULES)
    view = present.here_todo(tasks, shown["gaps"], data["candidate"])
    assert "stations" not in {gap["kind"] for gap in view["gaps"]} and "rings" in {gap["kind"] for gap in view["gaps"]}
    stations = next(t for g in view["groups"] for t in g["tasks"] if t["label"] == "Stations et pads")
    assert "Dans la fiche : Aucune station connue" in stations["tip"]
    # la fiche reçue n'a pas bougé : `emerit sheet` l'écrit toujours entière
    assert sheet.render_text(document) == before


def test_emerit_sheet_still_writes_the_whole_sheet(conn: sqlite3.Connection, settings: Settings) -> None:
    """La sortie texte de `emerit sheet` ne change pas : statut, points à confirmer, routine sur place et phrases des
    manques, commandes comprises, telles qu'avant la tranche."""
    from emerit import sheet

    data = _bare(conn, settings)
    text = sheet.render(data, settings, RULES, NOW)
    assert text == sheet.render_text(sheet.document(data, settings, RULES, NOW))
    lines = text.splitlines()
    assert lines[0] == "FICHE D'ESSAI : Nu" and lines[1].startswith("Statut : à confirmer sur place")
    assert any(line.startswith("À confirmer sur place : ") and "`emerit enrich`" in line for line in lines)
    for phrase in (sheet.RINGS_UNKNOWN, sheet.NO_ORDER, sheet.NO_STATION):
        assert "  " + phrase in lines
    todo = lines[lines.index("À faire sur place") :]
    assert todo[1] == "  Pour lever « à confirmer sur place » :"
    assert "  [ ] honk FSS à l'arrivée et rester au moins 5 min dans le système" in todo
    assert "  [ ] prospecter et noter la teneur en la marchandise visée" in todo
    assert "  [ ] vendre à la station retenue ; les mérites lus après la vente donnent les mérites par tonne" in todo
    # la routine est celle que l'écran Ici range dans « À faire ici »
    assert [key for key, _text in sheet.routine_items(data, RULES)] == ["honk", "drop", "prospect", "sell"]


# --- états vides ----------------------------------------------------------------------------------------------------


def test_the_empty_screen_says_why_and_orients_on_first_launch() -> None:
    reading = {"reading": True, "why": None, "path": "J"}
    empty = present.here_empty(reading, first=True)
    assert empty["title"] == "En attente de ta position : lance Elite Dangerous ou charge ta partie"
    assert [line.split(" : ")[0] for line in empty["lines"]] == ["Où je suis", "Où aller", "Quoi défendre"]
    assert present.here_empty(reading, first=False)["lines"] == []
    other = present.here_empty({"reading": False, "why": "other", "path": "J"}, first=False)
    assert other["title"].startswith("Un autre Emerit collecte déjà : cette fenêtre n'écoute ni les journaux ni EDDN")
    missing = present.here_empty({"reading": False, "why": "missing", "path": r"C:\Journaux"}, first=False)
    assert missing["title"] == r"Dossier des journaux introuvable (C:\Journaux) : Emerit ne peut pas lire ta position."
    off = present.here_empty({"reading": False, "why": "off", "path": "J"}, first=False)
    for said in (other, missing, off):
        assert "`" not in said["title"] and "emerit " not in said["title"]
    assert present.here_header(None, None, ALD)["line"] == ""  # la phrase d'attente est dite une fois, sous l'en-tête


# --- la fenêtre, hors écran -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("transition", ["waiting_to_tasks", "waiting_to_waiting", "groups_and_gaps", "empty"])
def test_replaced_here_content_keeps_its_owner_until_deferred_deletion(
    transition: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replacing content must hide retired widgets without making them windows."""
    from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

    from emerit.app.here_qt import EmptyHere, TaskList

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    previous_font = app.font()
    app.setFont(QFont("Segoe UI", 9))
    host = QWidget()
    box = QVBoxLayout(host)
    content: EmptyHere | TaskList
    if transition == "empty":
        content = EmptyHere(lambda: None, lambda: None)
        content.show_empty({"title": "Previous state", "lines": ["Previous context", "Previous advice"]})
        layouts = (content.lines,)
    else:
        content = TaskList()
        layouts = (content.groups, content.gaps)
        if transition == "groups_and_gaps":
            content.show_todo(
                {
                    "groups": [
                        {
                            "key": "todo",
                            "title": "Tasks",
                            "count": 1,
                            "tasks": [
                                {
                                    "glyph": "•",
                                    "label": "Previous task",
                                    "who": "You",
                                    "links": [
                                        {"action": "open_ground", "text": "Previous deposit", "system_address": 42}
                                    ],
                                }
                            ],
                        }
                    ],
                    "gaps": [{"phrase": "Previous missing data", "gesture": "Check locally"}],
                }
            )
            content.gaps_toggle.setChecked(True)
        else:
            content.show_waiting("Previous calculation")
    box.addWidget(content)
    destroyed: set[int] = set()
    try:
        host.show()
        app.processEvents()
        retired = []
        for layout in layouts:
            for index in range(layout.count()):
                widget = layout.itemAt(index).widget()
                assert widget is not None and widget.parentWidget() is not None
                retired.append((widget, widget.parentWidget(), layout))
        assert retired
        for index, (widget, _parent, _layout) in enumerate(retired):
            widget.destroyed.connect(lambda _object=None, chosen=index: destroyed.add(chosen))

        if isinstance(content, EmptyHere):
            content.show_empty({"title": "Current state", "lines": []})
            assert content.lines.count() == 0 and content.lines_box.isHidden()
        elif transition == "waiting_to_tasks":
            content.show_todo(
                {
                    "groups": [
                        {
                            "key": "todo",
                            "title": "Tasks",
                            "count": 1,
                            "tasks": [{"glyph": "•", "label": "Current task", "who": "You"}],
                        }
                    ],
                    "gaps": [],
                }
            )
            assert content.groups.count() == 2 and content.rows[0]["label"] == "Current task"
        else:
            content.show_waiting("Current calculation")
            assert content.groups.count() == 1 and content.groups.itemAt(0).widget().text() == "Current calculation"
        if isinstance(content, TaskList):
            assert not content._task_links and not content._anchor_indices
        for widget, parent, layout in retired:
            assert widget.parentWidget() is parent
            assert widget.isHidden() and not widget.isWindow()
            assert layout.indexOf(widget) == -1
        assert not destroyed

        loop = QEventLoop()
        QTimer.singleShot(0, loop.quit)
        loop.exec()
        assert destroyed == set(range(len(retired)))
    finally:
        host.close()
        host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.setFont(previous_font)


@pytest.fixture
def window(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Any:
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    from emerit.app.engine import AppEngine
    from emerit.app.qt import MainWindow

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.db_path)
    schema.initialize(conn)
    _twin(conn)
    _system(conn, 60, "Chez Moi", settings.power, "Fortified")
    repo.set_meta(conn, "ui:squad_period", "previous")  # la période du Bilan : la fiche ne la reprend pas
    conn.close()
    engine = AppEngine(settings, enable_journal=False, enable_eddn=False, clock=lambda: NOW)
    engine._job_role_context()
    assert engine.role_snapshot() is not None
    main = MainWindow(engine, settings)
    yield main
    main.timer.stop()
    main.stop_views()
    engine.unsubscribe(main.listener)
    main.quitting = True
    main.close()
    engine.stop()
    # Closing preserves the window for tray use; fixture ownership ends here.
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _follow(window: Any, address: int, name: str) -> None:
    """La fiche consultée de ce système, à l'écran (ce que faisait « Suivre le système courant » décoché) : les tests
    qui l'appellent lisent `window.consulted`."""
    window.open_system(address, name)


def _arrive(window: Any, address: int, name: str) -> None:
    """Tu arrives dans le système, maintenant : le suivi en direct le sait, l'écran Ici le suit."""
    stamp = window.engine.clock().strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {"timestamp": stamp, "event": "Location", "StarSystem": name, "SystemAddress": address, "Docked": False}
    window.engine.live.feed_events([event])
    window.tabs.setCurrentWidget(window.here)
    window.here.refresh_guide()


def _targets(settings: Settings) -> dict[int, str]:
    conn = db.connect_readonly(settings.db_path)
    try:
        return repo.target_systems(conn)
    finally:
        conn.close()


@pytest.mark.parametrize("language", ["fr", "en"])
def test_the_rhino_instruction_reads_whole_at_half_screen(
    window: Any, language: str, request: pytest.FixtureRequest
) -> None:
    """Keep the visible banner stable as live instructions change at 944 px, with the hold row present.

    Every Rhino instruction remains readable in both languages within two lines; shorter text before and after
    these instructions must not move the content below the banner (lot C, M-01, decision 51).
    """
    from PySide6.QtWidgets import QApplication

    from emerit import i18n

    vehicle = {"count": 60, "capacity": 72, "room": 10, "rigs": 2, "rig_tons": 12, "ship_count": 144}
    full = {**vehicle, "count": 0, "room": 0, "ejected": {"thortveitite": 26}}
    # This geometry test supplies its banner; a periodic empty live view must not replace it during layout.
    window.timer.stop()
    window.resize(944, 800)
    window.show()
    request.node.user_properties.extend(
        [("actual_window_width", window.width()), ("application_font", QApplication.font().toString())]
    )
    window.tabs.setCurrentWidget(window.here)
    sheet = window.here
    i18n.install(language)
    try:
        short = "continue" if language == "fr" else "keep mining"
        sell = "rentre vendre" if language == "fr" else "head back to sell"
        transfer = "transfère au vaisseau" if language == "fr" else "transfer to the ship"
        phrases = (
            (short, short),
            (present.rhino_phrase(vehicle), sell),
            (present.rhino_phrase(full), sell),
            (present.rhino_phrase({**vehicle, "count": 72}), transfer),
            (short, short),
        )
        heights = []
        for phrase, instruction in phrases:
            assert phrase is not None and instruction in phrase.split(";")[0]
            sheet._apply_banner(
                {
                    "word": "VENDRE" if language == "fr" else "SELL",
                    "phrase": phrase,
                    "yield_text": (
                        "≈ 34 877 mérites/h estimés (B)" if language == "fr" else "≈ 34,877 merits/h estimated (B)"
                    ),
                    "hold": {"text": "144/214 t · Rhino 60/72 t", "capacity": 214, "used": 144},
                }
            )
            for _ in range(5):
                QApplication.processEvents()
            assert sheet.here_banner_frame.isVisible() and sheet.hold_text.isVisible()
            shown = sheet.verdict_phrase.shown_text()
            assert shown.count("\n") <= 1 and instruction in shown.replace("\n", " "), shown
            assert shown.replace("\n", " ") == phrase and not sheet.verdict_phrase.is_elided()
            width = sheet.verdict_phrase.contentsRect().width() - 2 * sheet.verdict_phrase.margin()
            assert width > 0 and window.width() == 944
            if sheet.verdict_phrase.fontMetrics().horizontalAdvance(phrase) > width:
                assert "\n" in shown
            heights.append((sheet.verdict_phrase.height(), sheet.here_banner_frame.height()))
        assert len(set(heights)) == 1, heights
    finally:
        i18n.install("fr")


def test_the_screen_shows_the_header_the_verdict_and_the_recap(window: Any, settings: Settings) -> None:
    _follow(window, 1700, "Twin")
    assert window.consulted.guide_address == 1700
    assert window.consulted.here_name.text() == "Twin" and not window.consulted.here_status.isHidden()
    assert window.consulted.here_line.text().startswith(
        "Système tenu par Zemina Torval (Exploité) · ici tu déstabilises"
    )
    # The action banner and the system advice have separate visible owners.
    banner = window.consulted._banner
    assert banner is not None and not window.consulted.here_banner_frame.isHidden()
    assert window.consulted.verdict_word.text() == "Aucune action identifiée"
    facets = present.here_facets(window.consulted._documents)
    advice = next(fact for fact in facets["todo"].facts if fact.key == "verdict")
    assert advice == sheet.Fact(
        "verdict",
        "Verdict",
        "CONTINUER : viser \x0ecommodity\x1fplatinum\x1ffr\x1ePlatine\x0f sur 2 A Ring, vente à Twin Port",
        strong=True,
        status_key="EXPLOITER",
    )
    advice_text = sheet.plain(advice.value)
    assert advice_text == "CONTINUER : viser Platine sur 2 A Ring, vente à Twin Port"
    assert advice_text == banner["text"]
    assert sum(fact.key == "verdict" for doc in facets.values() for fact in doc.facts) == 1
    assert banner["text"] in window.consulted.facet_text("todo")
    assert banner["text"] not in window.consulted.observed_phrase.text()
    assert all(
        banner["text"] not in window.consulted.facet_text(key) for key in window.consulted.facet_texts if key != "todo"
    )
    assert window.consulted.hold_gauge.isHidden()  # pas dans le système : la soute n'y est pas lue
    # « Ton bilan ici » garde sa période, jamais celle du Bilan (décision 7)
    assert window.consulted.here_period_box.currentData() == "tick"
    window.consulted.here_period_box.setCurrentIndex(window.consulted.here_period_box.findData("7d"))
    assert window.engine.ui_state("guide_period") == "7d" and window.engine.ui_state("squad_period") == "previous"
    # la copie du nom, collée au nom
    from PySide6.QtWidgets import QApplication

    window.consulted.here_copy.click()
    assert QApplication.clipboard().text() == "Twin"
    # « Voir {destination} » de « Mieux ailleurs » : la destination dans l'écran Ici
    window.consulted._banner = {**banner, "elsewhere": {"address": 60, "name": "Chez Moi", "text": "", "strong": False}}
    window.consulted.open_elsewhere()
    assert window.consulted.followed == (60, "Chez Moi") and window.consulted.guide_address == 60


def test_powerplay_and_bgs_replaces_the_strategy_sheet(window: Any, settings: Settings) -> None:
    """« Fiche Stratégie » (30/09/2026) a laissé sa place à la facette « Powerplay et BGS » (lot B, tranche 4) : la
    fiche Stratégie du système affiché, son encadré, ses jours ciblés et ses courbes, dans la fiche même ; l'écran
    Stratégie n'a plus de fiche."""
    _follow(window, 1700, "Twin")
    sheet = window.consulted
    assert not hasattr(sheet, "here_strategy") and not hasattr(window.strategy_page, "open_detail")
    assert window.engine.has_strategy_sheet(1700)
    sheet.show_facet("powerplay")
    panel = sheet.powerplay_panel
    assert not panel.charts_scroll.isHidden() and "Où en est ce système" in panel.track_box.title.text()
    assert "Powerplay" in panel.detail_text.toPlainText()
    # son retour reste celui de la fiche consultée : ouverte d'Ici, elle y ramène
    window.go_back()
    assert window.tabs.currentWidget() is window.here


def test_pinning_waits_for_a_system_and_powerplay_says_why_it_is_empty(
    window: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    button = window.here.here_pin
    # à la construction, puis sans système affiché : inactif
    assert not button.isEnabled()
    window.tabs.setCurrentWidget(window.here)
    window.here.refresh_guide()
    assert window.here.guide_address is None and not button.isEnabled()
    button.click()  # inactif : rien ne s'épingle
    window.here.toggle_pin()
    assert window.tabs.currentWidget() is window.here
    assert window.pins.model.pinned == [] and window.nav.pins.isHidden() and not button.isChecked()
    # un système sans fiche Stratégie (absent de la table des systèmes : `strategy.detail` n'a rien à montrer) : la
    # facette « Powerplay et BGS » garde les faits Powerplay de la fiche, sans encadré ni courbes
    assert not window.engine.has_strategy_sheet(999_999) and not window.engine.has_strategy_sheet(None)
    assert window.engine.strategy_detail(999_999) is None
    monkeypatch.setattr(window.engine, "strategy_detail", lambda _address, **_kwargs: None)
    _follow(window, 1700, "Twin")
    window.consulted.show_facet("powerplay")
    panel = window.consulted.powerplay_panel
    assert panel.charts_scroll.isHidden() and "Powerplay" in panel.detail_text.toPlainText()


def test_the_elsewhere_button_names_the_destination_it_opens(window: Any, settings: Settings) -> None:
    """Le bouton de « Mieux ailleurs » dit ce qu'il ouvre (« Voir {destination} ») ; la recherche d'un système est
    celle du bandeau de contexte : l'écran Ici n'a plus de bouton « Ouvrir la fiche »."""
    import re

    from PySide6.QtWidgets import QAbstractButton

    _follow(window, 1700, "Twin")
    banner = window.consulted._banner
    elsewhere = {"address": 60, "name": "Chez Moi", "text": "Mieux ailleurs : Chez Moi", "tip": "", "strong": False}
    window.consulted._apply_banner({**banner, "elsewhere": elsewhere})
    button = window.consulted.elsewhere_open
    assert not button.isHidden() and button.text() == "Voir Chez Moi"
    assert button.toolTip() == (
        "Ouvre dans l'écran Ici la fiche de Chez Moi, la première destination de ton classement (écran Destinations)"
    )
    # un nom long se coupe par « … » ; l'infobulle le dit en entier
    long = "Col 999 Sector QQ-Q a0-01 et un nom bien plus long que la place du bouton"
    window.consulted._apply_banner({**banner, "elsewhere": {**elsewhere, "name": long}})
    assert button.text().startswith("Voir Col 999 Sector") and button.text().endswith("…")
    assert len(button.text()) < len(long) and f"la fiche de {long}, la première destination" in button.toolTip()
    # il ouvre bien cette destination, dans l'écran Ici
    window.consulted._apply_banner({**banner, "elsewhere": elsewhere})
    button.click()
    assert window.consulted.guide_address == 60 and window.tabs.currentWidget() is window.consulted
    # sans « Mieux ailleurs », pas de bouton
    window.consulted._apply_banner({**banner, "elsewhere": None})
    assert button.isHidden()
    # plus aucun « Ouvrir la fiche » dans l'écran (la recherche est dans le bandeau de contexte), ni « Garder cette
    # fiche » : aucun bouton ne parle d'une fiche, « Épingler » la garde dans la barre des écrans (D221)
    texts = [child.text() for child in window.consulted.findChildren(QAbstractButton) if child.text()]
    assert [text for text in texts if re.search(r"\bfiche\b", text, re.IGNORECASE)] == [] and "Épingler" in texts
    assert not any(text.startswith("Ouvrir") for text in texts)


def test_the_readings_open_on_arrival_where_penalties_weigh(window: Any, settings: Settings) -> None:
    from emerit.app import theme

    _arrive(window, 1700, "Twin")
    assert window.here.guide_address == 1700
    # dans un système à saper, rien de saisi : la ligne s'ouvre d'office, en couleur d'avertissement
    assert window.here.readings_toggle.isChecked() and not window.here.readings_body.isHidden()
    assert theme.color("warn") in window.here.readings_summary.styleSheet()
    assert not any(widget.isHidden() for widget in window.here.penalty_form_widgets)
    # replier reste ton choix : le rafraîchissement ne la rouvre pas
    window.here.readings_toggle.setChecked(False)
    window.here.refresh_guide()
    assert not window.here.readings_toggle.isChecked() and window.here.readings_body.isHidden()
    # enregistré : plus rien à saisir, plus d'avertissement
    window.here.ssp_box.setCurrentIndex(window.here.ssp_box.findData("standard"))
    window.here.save_penalties()
    assert window.here.readings_summary.styleSheet() == ""
    # les anneaux sont connus et le minage coché : le formulaire du RES, sans niveau présélectionné
    assert (
        not any(widget.isHidden() for widget in window.here.res_form_widgets) and window.here.res_absent_info.isHidden()
    )
    assert window.here.res_level_box.currentData() is None
    window.here.save_res_note()  # sans niveau choisi : rien n'est noté, la barre d'état dit quoi faire
    assert window.statusBar().currentMessage() == "choisis le niveau du RES vu dans la carte du système"
    # chez toi : ni formulaire de pénalités ni ouverture d'office, le résumé le dit ; aucun anneau connu : la phrase
    _follow(window, 60, "Chez Moi")
    assert not window.consulted.readings_toggle.isChecked()
    assert window.consulted.readings_summary.text().startswith(
        "Pénalités de déstabilisation : sans objet ici (renforcement)"
    )
    assert all(widget.isHidden() for widget in window.consulted.penalty_form_widgets)
    assert all(widget.isHidden() for widget in window.consulted.res_form_widgets)
    assert (
        window.consulted.res_absent_info.text()
        == "Site d'extraction : anneaux inconnus : la note sera possible après un scan"
    )


def test_the_target_button_uses_the_squadron_by_default(window: Any, settings: Settings) -> None:
    """Décision 9 : le clic sur « Cibler » crée une cible perso sans escadron connu, d'escadron avec ; la flèche propose
    les deux sortes, et l'invitation quand aucun escadron n'est reconnu."""
    _follow(window, 1700, "Twin")
    window.consulted._fill_here_target_menu()
    actions = window.consulted.here_target_menu.actions()
    assert [action.text() for action in actions] == ["★ Cible d'escadron", "☆ Cible perso"]
    assert actions[0].toolTip().startswith("Aucun escadron reconnu : renseigne-le dans Réglages › Escadron")
    window.consulted.on_here_target_clicked()
    assert _targets(settings) == {1700: "perso"} and window.consulted.here_target.text() == "☆ Cible perso"
    window.consulted.target_here(None)  # décocher la sorte actuelle retire la cible
    assert _targets(settings) == {} and window.consulted.here_target.text() == "Cibler"
    conn = db.connect(settings.db_path)
    repo.set_meta(conn, repo.SQUADRON_META_KEYS["name"], "VALE SURVEY")
    conn.close()
    window.consulted.on_here_target_clicked()
    assert _targets(settings) == {1700: "squad"} and window.consulted.here_target.text() == "★ Cible d'escadron"
    window.consulted.refresh_guide()  # la marque se relit avec la fiche
    assert window.consulted._here_target_kind == "squad"


def test_the_share_menu_lists_the_cards_of_the_system(
    window: Any, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _follow(window, 1700, "Twin")
    card = {"address": 1700, "name": "Twin", "headline": "à faire tomber ce cycle", "kind": "attack"}
    asked: list[int] = []

    def cards(address: int) -> dict[str, Any]:
        asked.append(address)
        return {"address": address, "name": "Twin", "cards": [card]}

    shared: list[tuple[Any, Any]] = []
    monkeypatch.setattr(window.engine, "system_cards", cards)
    monkeypatch.setattr(window.strategy_page, "share_card", lambda c, d=None: shared.append((c, d)))
    window.consulted._fill_here_share_menu()
    actions = window.consulted.here_share_menu.actions()
    assert [action.text() for action in actions] == ["Powerplay : à faire tomber ce cycle"]
    actions[0].trigger()
    assert shared and shared[0][0] is card and shared[0][1]["address"] == 1700
    window.consulted._fill_here_share_menu()  # gardées une minute : pas de second calcul
    assert asked == [1700]


def test_the_screen_lists_what_is_left_to_do_and_filters_the_documents(window: Any, settings: Settings) -> None:
    """Keep existing task facts separate from the single system advice in What to do."""
    _follow(window, 1700, "Twin")
    tasks = window.consulted.here_tasks
    assert (
        not tasks.isHidden()
        and not window.consulted.here_splitter.isHidden()
        and window.consulted._here_empty_holder.isHidden()
    )
    view = tasks.view
    assert [group["key"] for group in view["groups"]] == ["todo", "waiting", "done"]
    assert [title.text() for title in tasks.group_titles][0].startswith("À faire par toi, sur place (")
    assert tasks.rows and all("`" not in row["label"] + row["detail"] for row in tasks.rows)
    facets = {key: window.consulted.facet_text(key) for key in window.consulted.facet_texts}
    # Task and header facts keep their owners; the full advice appears only in What to do.
    assert not any(text.startswith("Twin") or text.startswith("Synthèse") for text in facets.values())
    for key, text in facets.items():
        assert "Statut" not in text and "À faire sur place" not in text
        if key != "todo":
            assert "Verdict" not in text
        assert "Pour lever" not in text
    documents = present.here_facets(window.consulted._documents)
    advice = next(fact for fact in documents["todo"].facts if fact.key == "verdict")
    assert advice == sheet.Fact(
        "verdict",
        "Verdict",
        "CONTINUER : viser \x0ecommodity\x1fplatinum\x1ffr\x1ePlatine\x0f sur 2 A Ring, vente à Twin Port",
        strong=True,
        status_key="EXPLOITER",
    )
    advice_text = sheet.plain(advice.value)
    assert advice_text == "CONTINUER : viser Platine sur 2 A Ring, vente à Twin Port"
    assert advice_text == window.consulted._banner["text"]
    assert sum(fact.key == "verdict" for doc in documents.values() for fact in doc.facts) == 1
    assert advice_text in facets["todo"] and advice_text not in window.consulted.observed_phrase.text()
    assert all(advice_text not in text for key, text in facets.items() if key != "todo")
    assert "Où miner" in facets["mining"] and "Score : mérites par heure" in facets["mining"]  # le reste est là
    assert "Activités ici" in facets["todo"] and "Activités ici, par mérites/h" not in facets["todo"]
    assert "Tes sessions ici" in facets["measures"]


def test_without_a_system_the_screen_waits_for_the_position(window: Any, settings: Settings) -> None:
    """Aucun système : la phrase (ici, les journaux ne sont pas lus : elle dit pourquoi), les lignes d'orientation du
    premier lancement, « Chercher un système » et « Voir les destinations » ; les zones B à F sont masquées."""
    window.tabs.setCurrentWidget(window.here)
    window.here.refresh_guide()
    assert window.here.here_name.text() == "Aucun système" and window.here.here_line.text() == ""
    assert not window.here._here_empty_holder.isHidden()
    for zone in (
        window.here.here_banner_frame,
        window.here.here_recap,
        window.here.here_readings,
        window.here.here_splitter,
    ):
        assert zone.isHidden()
    empty = window.here.here_empty
    assert empty.title.text() == "Lecture des journaux coupée pour cette session : Emerit ne suit pas ta position."
    assert empty.lines.count() == 3 and not empty.lines_box.isHidden()
    empty.destinations_button.click()
    assert window.tabs.currentWidget() is window.candidates_page
    # « Chercher un système » : la recherche du bandeau de contexte, sans changer d'écran
    focused: list[bool] = []
    window.context_bar.focus_search = lambda: focused.append(True)
    empty.search_button.click()
    assert focused == [True] and window.tabs.currentWidget() is window.candidates_page
    assert empty.search_button.toolTip() == "La recherche du bandeau, en haut de la fenêtre : un système connu d'Emerit"
    # le premier système affiché efface les lignes d'orientation, dans les deux fiches et pour de bon
    _follow(window, 1700, "Twin")
    assert (
        window.consulted._here_empty_holder.isHidden()
        and not window.consulted.here_splitter.isHidden()
        and window.consulted._here_oriented
        and window.here._here_oriented
    )
    window.show_here_followed()
    window.here.refresh_guide()
    assert not window.here._here_empty_holder.isHidden() and empty.lines_box.isHidden()


def test_the_tasks_go_above_the_documents_under_1100_px(window: Any, settings: Settings) -> None:
    """Décision 12 et proposition 4.2 : « À faire ici » est une colonne d'environ 360 px à gauche des documents ; sous
    1 100 px de large, elle passe au-dessus d'eux. Chaque disposition retrouve son partage."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from emerit.app.system_sheet import HERE_STACK_WIDTH, HERE_TASKS_WIDTH

    _follow(window, 1700, "Twin")
    window.resize(1400, 860)
    window.show()
    QApplication.processEvents()
    splitter = window.consulted.here_splitter
    assert splitter.orientation() == Qt.Orientation.Horizontal
    assert abs(splitter.sizes()[0] - HERE_TASKS_WIDTH) <= 2
    window.resize(HERE_STACK_WIDTH - 1, 860)
    QApplication.processEvents()
    assert splitter.orientation() == Qt.Orientation.Vertical and splitter.sizes()[0] > 0
    window.resize(HERE_STACK_WIDTH, 860)
    QApplication.processEvents()
    assert splitter.orientation() == Qt.Orientation.Horizontal
    assert abs(splitter.sizes()[0] - HERE_TASKS_WIDTH) <= 2  # le partage en colonnes est revenu
    window.hide()
