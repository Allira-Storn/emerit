# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Présentation pour l'interface : lignes de tableaux et libellés, sans Qt, à partir des vues du moteur."""

from __future__ import annotations

import html
import json
import math
import re
from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal

from emerit import (
    activity_scenario_present,
    archive_zones,
    bgs_goal_present,
    bgs_goals,
    bgs_recap,
    checks,
    contribution,
    i18n,
    local_activity_present,
    market_selection,
    observed_activity,
    rank_prose,
    share,
    sheet,
    strategy,
    terms,
    tracking,
    trials,
)
from emerit import guide as surface_guide
from emerit.acquisition_advice import AcquisitionMiningAdvice
from emerit.acquisition_advice import project as project_acquisition_advice
from emerit.app import track_view, units
from emerit.app.live import SESSION_RECENT
from emerit.app.ship_role_view import RoleProfile, freshness_difference
from emerit.app.ship_role_view import option_role_text as option_role_text
from emerit.app.ship_role_view import role_profile as role_profile
from emerit.applied_rules import ActivityTargetRule
from emerit.bgs import bgs_states, state_key, state_label, states_label
from emerit.candidates import (
    RATE_LABEL_TAIL,
    SCOREABLE_ACTIVITIES,
    STATUS_LABELS,
    TERMS_PARAMETER,
    VERDICT_LABELS,
    _mining_receipt_admits_decision,
    activity_label,
    age_hours,
    body_short,
    carrier_effect,
    carrier_word,
    context_text,
    exclusion_reason,
    expected_price_text,
    fitting_rings,
    fmt_day,
    followed_warning,
    is_belt,
    is_chosen,
    mining_block,
    mining_decision_available,
    mining_receipt_reference_rate,
    mining_stop_text,
    penalties_apply,
    rate_reference_text,
    recorded_ground_placement,
    res_text,
    ring_class_text,
    ring_key,
    sale_price_adjustment,
    status_label,
    status_title,
    tick_suffix,
    verdict,
)
from emerit.catalog import PAD_RANK, ship_name
from emerit.i18n import N_, SOURCE_LANGUAGE, Lang, Nn_, ntr, tr
from emerit.i18n import current as i18n_current
from emerit.journal.status import SurfaceStatus
from emerit.loops import COMBINED, FLOOD, TRANSPORT
from emerit.msg import SEMICOLON, Ago, Msg, say
from emerit.powerplay import focus_name, parse_timestamp
from emerit.rules import (
    ASTEROID_METHODS,
    METHOD_LABELS,
    MINING_ACTIVITY,
    PENALTY_LEARNING,
    PENALTY_LEVELS,
    PENALTY_NOTE,
    PENALTY_SHORT,
    RES_RANK,
    RING_CLASSES,
    GameRules,
    squadron_periods,
)
from emerit.score import CONFIDENCE_HELP, SOURCE_LABELS, fmt_merits, project_mining_notes
from emerit.score import _describe_projected as describe_score
from emerit.score import confidence_help as score_confidence_help
from emerit.score import source_label as score_source_label
from emerit.seed import OFFER_MAX_SYSTEMS
from emerit.sheet import (
    ACTIVITIES_TABLE,
    GAP_ABOVE,
    GAP_BELOW,
    GAP_FOCUS,
    HTML_COLORS,
    SOURCE_NAMES,
    BlockText,
    Document,
    Fact,
    Gap,
    Section,
    Table,
    carrier_moot_text,
    economy_family,
    economy_term,
    ground_task,
    ground_task_body,
    marked_term,
    plain,
    render_html_doc,
    routine_items,
    sale_gap,
    security_text,
    station_tags,
    status_tone,
    tools_text,
    waiting_text,
)
from emerit.trials import rounded_rig_rate

# Les écrans de la fenêtre, dans l'ordre des onglets : clé, nom affiché, infobulle de l'onglet. Seul ce que tu lis
# a changé de nom : les clés reprennent les identifiants du code (`guide_page`, `squad_page`, `activity_page`…).
SCREENS: tuple[tuple[str, str, str], ...] = (
    ("guide", N_("Ici"), N_("Le système où tu es : quoi faire, où vendre, ce qui est vérifié")),
    ("candidates", N_("Destinations"), N_("Où aller gagner des mérites, classé par rendement estimé")),
    (
        "strategy",
        N_("Stratégie"),
        N_("Ce qu'il faut défendre ou attaquer avant le tick, pour ta puissance et ta faction"),
    ),
    ("squad", N_("Bilan"), N_("Ce que tu as fait sur une période, tes sessions de minage, et le rapport à partager")),
    ("rules", N_("Règles"), N_("Ce qui rapporte des mérites, où, et à quelles conditions")),
    ("activity", N_("Collecte"), N_("Lecture des journaux, réception des données, tâches automatiques")),
    ("settings", N_("Réglages"), N_("Escadron, Discord, mise à jour, langue")),
)


def screen(key: str) -> tuple[str, str]:
    """Nom et infobulle d'un écran, dans la langue de l'interface."""
    for name, title, tip in SCREENS:
        if name == key:
            return tr(title), tr(tip)
    raise KeyError(key)


def settings_path(section: str) -> str:
    """Compose a Settings link from the screen and section registries."""
    from emerit.app.settings_view import section_title

    return tr("{0} › {1}").format(screen("settings")[0], section_title(section))


def session_live(live: Mapping[str, Any] | None, now: datetime) -> bool:
    """Une session de jeu est-elle en cours (décision 14) ?

    `live` : l'état du suivi temps réel (`LiveTracker.snapshot`). `in_game` dit qu'aucun `Shutdown` n'a fermé la
    visite ouverte par la dernière position (`Location`, `FSDJump`, `CarrierJump`) ; `last_journal_at`, l'horodatage
    du dernier événement de journal, retenu ou non, relu au démarrage puis suivi en direct. En cours : cet horodatage à
    moins de `SESSION_RECENT` de `now`, avant comme après (un événement écrit juste après compte ; un horodatage très
    en avance vient d'une horloge déréglée)."""
    if not live or not live.get("in_game"):
        return False
    stamp = live.get("last_journal_at") or live.get("last_event_at")
    if not isinstance(stamp, str) or not stamp:
        return False
    try:
        moment = parse_timestamp(stamp)
    except ValueError:
        return False
    return abs(now - moment) < SESSION_RECENT


def opening_screen(live: Mapping[str, Any] | None, now: datetime) -> str:
    """L'écran d'ouverture (décision 14) : « guide » (Ici) si une session de jeu est en cours (`session_live`), sinon
    « strategy » (Stratégie › Maintenant), jamais le dernier écran utilisé. `now` : l'instant de l'ouverture."""
    return "guide" if session_live(live, now) else "strategy"


CANDIDATE_COLUMNS = (
    N_("#"),
    N_("Mérites/h"),
    N_("Activité"),
    N_("Mérites/t"),
    N_("Système"),
    "",
    N_("Vaisseau"),
    N_("AL"),
    N_("Front"),
    N_("Puissance"),
    N_("État"),
    N_("BGS"),
    N_("Effet"),
    N_("Taux"),
    N_("RES"),
    N_("Site"),
    N_("Hotspots"),
    N_("Hot+RES"),
    N_("Station"),
    N_("Pad"),
    N_("Marchandise"),
    N_("Prix"),
    N_("Part"),
    N_("Demande"),
    N_("Relevé"),
    N_("Pénal."),
    N_("Pop."),
    N_("PV forteresse"),
    N_("Vérif"),
    N_("Statut"),
    N_("À confirmer / notes"),
)
# Clés stables des colonnes (tri et filtres mémorisés), alignées sur CANDIDATE_COLUMNS.
COLUMN_KEYS = (
    "rank",
    "score",
    "doing",
    "per_ton",
    "system",
    "copy",
    "ship",
    "distance",
    "front",
    "power",
    "state",
    "bgs",
    "activity",
    "rate",
    "res",
    "site",
    "hotspots",
    "overlap",
    "station",
    "pad",
    "commodity",
    "price",
    "share",
    "demand",
    "observed",
    "penalties",
    "population",
    "carrier",
    "verif",
    "status",
    "notes",
)
assert len(COLUMN_KEYS) == len(CANDIDATE_COLUMNS)
COLUMN_INDEX = {key: index for index, key in enumerate(COLUMN_KEYS)}
# These columns describe the selected mining sale. Its vulnerability multiplier does not apply to bounty hunting.
MINING_COLUMNS: frozenset[str] = frozenset(
    {
        "per_ton",
        "bgs",
        "rate",
        "site",
        "hotspots",
        "overlap",
        "station",
        "pad",
        "commodity",
        "price",
        "share",
        "demand",
        "observed",
    }
)
COPY_COLUMN = COLUMN_INDEX["copy"]
SCORE_COLUMN = COLUMN_INDEX["score"]
STATUS_COLUMN = COLUMN_INDEX["status"]
JOB_COLUMNS = (N_("Tâche"), N_("État"), N_("Dernière exécution"), N_("Prochaine"), N_("Résumé"))
STATUS_ORDER = ("recommandable", "à vérifier", "exclu")
# liste « Statut » des destinations : deux choix sans statut autour des trois statuts, chacun par sa clé
NOT_EXCLUDED, ALL_STATUSES = "not_excluded", "all"
DONE, TODO, WAIT, BAD, INFO = "✓", "à faire", "…", "✗", "·"
FOLLOWED_FACT = N_("Faction suivie")  # l'avertissement de juridiction dans la synthèse de l'écran Ici (décision 6)


def _ui_literal(lang: Lang | None, template: str) -> str:
    """Translate an owned UI shell only on the explicitly admitted path."""
    return lang.tr(template) if lang is not None else template


def fmt_ago(now: datetime, stamp: str | None, *, lang: Lang | None = None) -> str:
    hours = age_hours(now, stamp)
    if hours is None:
        return "?"
    minutes = hours * 60
    if minutes < 1:
        return _ui_literal(lang, N_("à l'instant"))
    if minutes < 90:
        return _ui_literal(lang, N_("il y a {0:.0f} min")).format(minutes)
    if hours < 48:
        return _ui_literal(lang, N_("il y a {0:.0f} h")).format(hours)
    return _ui_literal(lang, N_("il y a {0:.0f} j")).format(hours / 24)


def fmt_clock(stamp: str | None) -> str:
    if not stamp:
        return "?"
    try:
        return parse_timestamp(stamp).strftime("%H:%M:%S")
    except ValueError:
        return "?"


def amount_text(value: float | int | None, *, lang: Lang | None = None) -> str:
    """Format a rounded UI amount without changing its historical formatting pipeline."""
    if value is None:
        return "-"
    text = f"{value:,.0f}"
    return text.replace(",", i18n.THIN_SPACE) if (i18n.interface() if lang is None else lang).source else text


def integer_text(value: int, *, lang: Lang | None = None) -> str:
    """Group an exact integer in the interface language, without floating-point conversion."""
    text = f"{value:,}"
    return text.replace(",", i18n.THIN_SPACE) if (i18n.interface() if lang is None else lang).source else text


def _observed_date(stamp: Any, lang: Lang | None, *, with_time: bool = False) -> str:
    """Show a dated observation at its supplied precision, retaining unrecognised source text."""
    if not isinstance(stamp, str):
        return str(stamp)
    if lang is None:
        return stamp if with_time else stamp[:10]
    try:
        moment = parse_timestamp(stamp)
    except (ValueError, OverflowError):
        return stamp
    if not with_time or len(stamp.strip()) <= 10:
        return lang.date(moment)
    seconds = stamp.strip()[16:17] == ":" or bool(moment.second or moment.microsecond)
    time = moment.strftime("%H:%M:%S" if seconds else "%H:%M")
    if moment.microsecond:
        time += ("," if lang.source else ".") + f"{moment.microsecond:06d}".rstrip("0")
    return f"{lang.date(moment)} {time} UTC"


def _observed_count(value: Any, lang: Lang | None) -> str:
    """Group received integer facts and keep opaque values supplied by older rankings."""
    return lang.quantity(value) if lang is not None and type(value) is int else str(value)


def population_text(value: int | None, *, lang: Lang | None = None) -> str:
    """Keep population thresholds and precision while using the interface decimal separator."""
    if value is None:
        return "?"
    ui = i18n.interface() if lang is None else lang
    if value >= 1_000_000_000:
        return ui.decimal(value / 1_000_000_000, 1) + " G"
    if value >= 1_000_000:
        return ui.decimal(value / 1_000_000, 1) + " M"
    if value >= 1_000:
        return f"{value / 1_000:.0f} k"
    return str(value)


def utc_stamp_text(stamp: str | None) -> str:
    """Format a short UTC UI timestamp with the existing missing and invalid sentinels."""
    if not stamp:
        return "?"
    try:
        moment = parse_timestamp(stamp)
    except ValueError:
        return "?"
    return i18n.interface().date_time(moment)


def fmt_age(now: datetime, stamp: str | None, *, lang: Lang | None = None) -> str:
    """Âge court d'un relevé pour une cellule : « 5 min », « 14 h », « 3 j » ; « ? » sans date."""
    hours = age_hours(now, stamp)
    if hours is None:
        return "?"
    translate = lang.tr if lang is not None else tr
    minutes = hours * 60
    if minutes < 60:
        return translate(N_("{0} min")).format(f"{minutes:.0f}")
    if hours < 48:
        return translate(N_("{0} h")).format(f"{hours:.0f}")
    return translate(N_("{0} j")).format(f"{hours / 24:.0f}")


def _source_name(value: str | None, *, lang: Lang | None = None) -> str:
    if lang is not None and value in SOURCE_NAMES:
        return lang.tr(SOURCE_NAMES[value])
    return SOURCE_NAMES.get(value or "", value or "?")


def _small_share(value: float, *, lang: Lang | None = None) -> str:
    """Format a positive fraction that would otherwise round to zero."""
    if value < 0.001:
        return _ui_literal(lang, N_("< 0,1 %"))
    number = f"{value * 100:.1f}".replace(".", ",") if lang is None else lang.decimal(value * 100, 1)
    return _ui_literal(lang, N_("{0} %")).format(number)


def _precise_share(value: float, *, lang: Lang | None = None) -> str:
    if 0 < value < 0.001:
        return _small_share(value, lang=lang)
    number = f"{value * 100:.1f}".replace(".", ",") if lang is None else lang.decimal(value * 100, 1)
    return _ui_literal(lang, N_("{0} %")).format(number)


def fmt_share(value: float | None, *, lang: Lang | None = None) -> str:
    if value is None:
        return "-"
    if 0 < value < 0.01:
        return _small_share(value, lang=lang)
    return f"{value:.0%}"


def fmt_part(c: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Part mesurée, sinon a priori de la table communautaire précédé de « ~ »."""
    if c.get("best_method") == "core":
        return "◉" if c.get("best_hotspot") else "-"
    if c.get("best_prior") is not None:
        return "~" + fmt_share(float(c["best_prior"]), lang=lang)
    return "-"


def _support_site(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """En acquisition, le minage se fait dans un appui (2 octobre 2026) : l'option retenue (son anneau, sa classe) quand
    l'évaluation y fait miner ; None sinon."""
    evidence = row.get("evidence") or {}
    if not evidence.get("acquisition_source"):
        return None
    best = next(
        (o for o in evidence.get("alternatives") or row.get("alternatives") or []
         if o.get("commodity") == row.get("best_commodity") and o.get("site")),
        None,
    )  # fmt: skip
    return best


def verification_flags(row: dict[str, Any]) -> str:
    flags = []
    if row.get("carrier_status") == "absent":
        flags.append("C")
    evidence = row.get("evidence") or {}
    # en acquisition, le RES d'ici est celui de la chasse aux primes, pas l'anneau visé (il est dans l'appui)
    if (
        (evidence.get("res_source") or row.get("res_source")) in ("drop", "note")
        and row.get("site_kind") != "body"
        and _support_site(row) is None
    ):
        flags.append("R")
    if row.get("best_share") is not None:
        flags.append("T")
    if row.get("locations_seen"):
        flags.append("E")
    if row.get("merits_per_ton") is not None:
        flags.append("V")
    return " ".join(flags) or "-"


def estimate_text(c: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Present another system's received estimate with its confidence."""
    value = c.get("merits_per_hour_est")
    if value is None:
        return _ui_literal(lang, N_("pas de score"))
    return _ui_literal(lang, N_("≈ {0} mérites/h estimés (confiance {1})")).format(
        fmt_merits(value if type(value) is int else float(value), lang=lang), c.get("score_confidence") or "?"
    )


def _ranked_ground_placement(c: Mapping[str, Any], lang: Lang, *, compact: bool = False) -> str:
    if c.get("best_activity") != MINING_ACTIVITY or c.get("status") == "exclu":
        return ""
    evidence = c.get("evidence") or {}
    merit = c.get("merit_score") or evidence.get("merit_score") or {}
    if not isinstance(merit, Mapping) or not merit.get("ground_placement"):
        return ""
    value = c.get("merits_per_hour_est")
    if value != merit.get("merits_per_hour") or not _mining_candidate_available(c) or not _ground_sale_matches(c):
        return ""
    return sheet.ground_placement_text(merit["ground_placement"], value, lang, compact=compact)


def _ground_sale_matches(candidate: Mapping[str, Any]) -> bool:
    """Reject ground factors that belong to a different method or selected sale."""
    receipt = (candidate.get("evidence") or {}).get("mining_basket_receipt")
    sale = receipt.get("selected") if isinstance(receipt, Mapping) else None
    if candidate.get("best_method") not in (None, "planetary"):
        return False
    if sale is None:
        return receipt is None
    return (
        isinstance(sale, Mapping)
        and sale.get("method") in (None, "planetary")
        and _mining_sale_matches(candidate, sale)
    )


def _mining_sale_matches(candidate: Mapping[str, Any], sale: Mapping[str, Any]) -> bool:
    """Check sale identities and the price carried by the score, wherever recorded."""
    evidence = candidate.get("evidence") or {}
    merit = candidate.get("merit_score") or evidence.get("merit_score") or {}
    quote = evidence.get("mining_quote")
    checks = [(key, candidate.get("best_" + key)) for key in ("station", "commodity", "method", "sell_price")]
    checks.append(("sell_price", merit.get("price")))
    if isinstance(quote, Mapping):
        checks.extend((key, quote.get(key)) for key in ("market_id", "station", "commodity", "sell_price", "site"))
    return all(value is None or sale.get(key) in (None, value) for key, value in checks)


def fmt_score(c: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Mérites par heure théoriques et lettre de confiance, ou « - » ; « – (écarté) » pour un système écarté, dont
    l'écran Ici et la fiche ne promettent aucun rendement (le chiffre ignoré reste dans l'infobulle, le tri ne change
    pas)."""
    if exclusion_reason(c):
        return "– (" + status_label("exclu") + ")"
    value = c.get("merits_per_hour_est")
    interval = _ranked_ground_placement(c, lang or i18n.interface(), compact=True)
    if value is None:
        return f"- · {interval}" if interval else "-"
    amount = amount_text(float(value), lang=lang if interval else None)
    central = f"{amount} {c.get('score_confidence') or '?'}"
    return f"{central} · {interval}" if interval else central


def site_text(c: dict[str, Any]) -> str:
    """Cellule Site : corps posable retenu (minage planétaire) ou classes de l'anneau du site ; en acquisition, la
    classe de l'anneau de l'appui où l'évaluation fait miner, sans « ? » : le site est désigné."""
    if c.get("site_kind") == "body":
        return str(c.get("site_label") or "-")
    support = _support_site(c)
    if support is not None and support.get("site_class"):
        return ring_class_text(support["site_class"], short=True)
    rings = ",".join(ring_class_text(r, short=True) for r in c.get("ring_classes") or []) or "-"
    if not c.get("site_summary") and rings != "-":
        rings += " ?"
    return rings


def _hotspot_list(c: dict[str, Any]) -> list[dict[str, Any]]:
    return list(c.get("hotspot_list") or (c.get("evidence") or {}).get("hotspot_list") or [])


def hotspots_text(c: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Hotspots relevés dans le système, les mieux payés ici d'abord : « Platinum, Painite, Serendibite ×2 »."""
    spots = _hotspot_list(c)
    if not spots:
        evidence = c.get("evidence") or {}
        if evidence.get("hotspot_survey_complete", bool(evidence.get("hotspots_by_ring"))):
            return _ui_literal(lang, N_("aucun (relevé)"))
        if (
            evidence.get("hotspots_by_ring")
            or (evidence.get("mining_quote") or {}).get("laser_hotspot_status") == "unknown"
        ):
            return _ui_literal(lang, N_("à vérifier"))
        return "-"
    names = [
        commodity_name(s["commodity"], short=True, terms_code=terms_code)
        + (f" ×{s['count']}" if int(s.get("count") or 0) > 1 else "")
        for s in spots[:3]
    ]
    return ", ".join(names) + (" …" if len(spots) > 3 else "")


def _hotspots_tooltip(c: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    spots = _hotspot_list(c)
    if not spots:
        return None
    name = c.get("system_name")
    lines = []
    for s in spots:
        where = body_short(s.get("ring"), name) or s.get("ring") or "?"
        if s.get("scope") == "body":
            where = _ui_literal(lang, N_("{0} (anneau à identifier)")).format(where)
        price = (
            _ui_literal(lang, N_("{0} cr/t ici")).format(_observed_count(s["price"], lang))
            if s.get("price")
            else _ui_literal(lang, N_("sans acheteur ici, ou méthode non évaluée"))
        )
        lines.append(
            _ui_literal(lang, N_("{0} ×{1} sur {2} : {3}")).format(
                commodity_name(s["commodity"], terms_code=terms_code), s.get("count") or 1, where, price
            )
        )
    return "\n".join(lines)


def _overlaps(c: dict[str, Any]) -> list[dict[str, Any]]:
    # Stored rankings do not yet carry an admission marker for measured event
    # evidence. Independent player notes and community lists remain usable.
    return [
        item
        for item in (c.get("overlaps") or (c.get("evidence") or {}).get("overlaps") or [])
        if item.get("proof") != "mesuré"
    ]


PROOF_LABELS = {"mesuré": N_("mesuré"), "note": N_("noté"), "liste": N_("listé")}
MEASURED_PROOF_WORDS = Nn_(
    "mesuré par toi : {0}/{1} prospection avec une proportion positive après ton drop, {2} fois l'a priori de la table",
    "mesuré par toi : {0}/{1} prospections avec une proportion positive après ton drop,"
    " {2} fois l'a priori de la table",
)


def overlap_text(c: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Meilleur recoupement certain hotspot + RES : « Platinum High (mesuré) », « +n » pour les autres."""
    combos = _overlaps(c)
    if not combos:
        return "-"
    best = combos[0]
    level = res_level_text(best["res_class"], terms_code=terms_code)
    proof = PROOF_LABELS.get(best.get("proof") or "", "?")
    if lang is not None and best.get("proof") in PROOF_LABELS:
        proof = lang.tr(proof)
    text = f"{commodity_name(best['commodity'], short=True, terms_code=terms_code)} {level} ({proof})"
    return text + (f" +{len(combos) - 1}" if len(combos) > 1 else "")


def proof_text(overlap: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Ce qui rend ce recoupement certain, en clair."""
    proof = overlap.get("proof")
    if proof == "mesuré":
        count = overlap.get("asteroids")
        if lang is not None and type(count) is int:
            return lang.ntr(*MEASURED_PROOF_WORDS, count).format(overlap.get("hits"), count, overlap.get("ratio"))
        return _ui_literal(
            lang,
            N_(
                "mesuré par toi : {0}/{1} prospections avec une proportion positive après ton drop,"
                " {2} fois l'a priori de la table"
            ),
        ).format(overlap.get("hits"), overlap.get("asteroids"), overlap.get("ratio"))
    if proof == "note":
        return _ui_literal(lang, N_("noté par toi dans la carte du système"))
    if proof == "liste":
        return _ui_literal(lang, N_("listé par {0}")).format(
            overlap.get("list_source") or _ui_literal(lang, N_("une liste communautaire"))
        )
    return str(proof or "?")


def _overlap_tooltip(
    c: dict[str, Any], rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    combos = _overlaps(c)
    if not combos:
        return None
    name = c.get("system_name")
    lines = []
    for o in combos:
        where = body_short(o.get("ring"), name) or o.get("ring") or "?"
        price = (
            _ui_literal(lang, N_("{0} cr/t ici")).format(_observed_count(o["price"], lang))
            if o.get("price")
            else _ui_literal(lang, N_("sans acheteur ici, ou méthode non évaluée"))
        )
        bonus = rules.res_yield.get(o.get("res_class") or "")
        extra = _ui_literal(lang, N_(", +{0:.0%} de fragments")).format(bonus) if bonus else ""
        head = _ui_literal(lang, N_("{0} ×{1} sur {2}")).format(
            commodity_name(o["commodity"], terms_code=terms_code), o.get("count") or 1, where
        )
        lines.append(
            _ui_literal(lang, N_("{0} : {1}, {2}, {3}{4}")).format(
                head, res_text(o.get("res_class"), terms_code), proof_text(o, lang=lang), price, extra
            )
        )
    return "\n".join(lines)


def hotspot_choices(
    candidate: dict[str, Any] | None, ring: str | None, rules: GameRules | None = None, *, lang: Lang | None = None
) -> list[tuple[str, str]]:
    """Hotspots proposés pour une note de RES : ce que l'anneau choisi peut porter, et lui seul.

    Un anneau relevé (honk, EDDN, Spansh) dit exactement quels hotspots il porte : ils viennent en tête,
    marqués « relevé ici ». Suivent ceux des autres anneaux **de classe compatible**, qui déplacent l'anneau
    choisi quand tu les prends (`ring_choices` filtre sur le hotspot) au lieu de noter un recoupement qui
    n'existe pas ; un anneau jamais relevé n'interdit rien et propose en plus ce que sa classe admet, d'après
    la table communautaire. Rien qui ne puisse pas exister sur cette classe d'anneau n'est proposé.
    """
    lang = lang or i18n.interface()
    evidence = (candidate or {}).get("evidence") or {}
    name = (candidate or {}).get("system_name")
    wanted = ring_key(ring, name) if ring else None
    by_ring = evidence.get("hotspots_by_ring") or {}
    # relevés au niveau de la planète (Spansh) : doublons des anneaux détaillés, et aucun anneau à nommer
    ring_keys = {r.get("key") for r in evidence.get("rings") or [] if r.get("kind") == "ring"}
    klass = _ring_class_of(evidence, wanted)
    here: list[tuple[str, str]] = []
    elsewhere: list[tuple[str, str]] = []
    for key, entry in by_ring.items():
        if key != wanted and key not in ring_keys:
            continue
        for commodity in entry.get("signals") or {}:
            if key == wanted:
                here.append((lang.tr("{0} (relevé ici)").format(commodity_name(commodity)), commodity))
            elif _class_admits(commodity, klass, rules):
                where = body_short(entry.get("ring"), name) or entry.get("ring") or "?"
                elsewhere.append((lang.tr("{0} (relevé sur {1})").format(commodity_name(commodity), where), commodity))
    possible: list[tuple[str, str]] = []
    if wanted is not None and (wanted not in by_ring or by_ring[wanted].get("coverage") in {"partial", "conflicting"}):
        possible = _possible_hotspots(klass, rules, lang)
    choices: list[tuple[str, str]] = [(lang.tr("hotspot non précisé"), "")]
    seen = {""}
    for label, symbol in [*sorted(here), *sorted(elsewhere), *possible]:
        if symbol not in seen:
            seen.add(symbol)
            choices.append((label, symbol))
    return choices


def _ring_class_of(evidence: dict[str, Any], key: str | None) -> str | None:
    """Classe de l'anneau de clé `key` d'après les anneaux du candidat, None si inconnue."""
    for ring in evidence.get("rings") or []:
        if ring.get("key") == key:
            return ring.get("class")
    return None


def _class_admits(commodity: str, ring_class: str | None, rules: GameRules | None) -> bool:
    """Cette classe d'anneau peut-elle porter ce hotspot ? Vrai quand la classe ou la table manquent."""
    if rules is None or ring_class is None:
        return True
    return ring_class in (rules.asteroid.get(commodity) or {})


def _possible_hotspots(ring_class: str | None, rules: GameRules | None, lang: Lang) -> list[tuple[str, str]]:
    """Marchandises qui peuvent faire hotspot sur cette classe d'anneau (documented ring classes)."""
    if rules is None:
        return []
    label = ring_class_text(ring_class, ui_lang=lang) if ring_class else None
    out: list[tuple[str, str]] = []
    for commodity in sorted(rules.hotspots, key=lambda symbol: terms.fold(commodity_name(symbol))):
        classes = rules.asteroid.get(commodity) or {}
        if ring_class is not None and ring_class not in classes:
            continue
        name = commodity_name(commodity)
        display = (
            lang.tr("{0} (possible sur anneau {1})").format(name, label)
            if label
            else lang.tr("{0} (hotspot possible)").format(name)
        )
        out.append((display, commodity))
    return out


def _sale_quote(c: Mapping[str, Any]) -> Mapping[str, Any]:
    evidence = c.get("evidence") or {}
    quote = evidence.get("mining_quote")
    if isinstance(quote, Mapping) and (quote.get("station"), quote.get("commodity")) == (
        c.get("best_station"),
        c.get("best_commodity"),
    ):
        return quote
    return next(
        (
            option
            for option in c.get("alternatives") or evidence.get("alternatives") or ()
            if option.get("station") == c.get("best_station") and option.get("commodity") == c.get("best_commodity")
        ),
        {},
    )


def best_state_price(c: Mapping[str, Any]) -> dict[str, Any] | None:
    """The selected sale's conditional price evidence, with the last known date for legacy rows."""
    return sale_price_adjustment(_sale_quote(c), fallback_date=c.get("best_price_observed_at"))


QUOTE_AGE_LABELS = {
    "recent": N_("récent"),
    "aging": N_("à vérifier"),
    "old": N_("ancien"),
    "unknown": N_("date inconnue"),
}


def candidate_quote_age(c: Mapping[str, Any], now: datetime, *, lang: Lang | None = None) -> tuple[str | None, str]:
    """The direct quote's age label and colour class, using the thresholds recorded by the ranking."""
    if c.get("best_sell_price") is None:
        return None, "-"
    seen = c.get("best_price_observed_at")
    age = fmt_age(now, seen, lang=lang)
    limits = (c.get("evidence") or {}).get("quote_age_limits") or {}
    fresh, old = limits.get("fresh_hours"), limits.get("old_hours")
    if not all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in (fresh, old)):
        return None, age
    band = sheet.quote_age_band(now, seen, fresh, old)
    translate = lang.tr if lang is not None else tr
    label = translate(QUOTE_AGE_LABELS[band])
    return band, label if band == "unknown" else translate(N_("{0} · {1}")).format(age, label)


def quote_age_column(columns: Collection[str]) -> str | None:
    """Keep the age next to the sale when the player hides the dedicated reading column."""
    return next((key for key in ("observed", "price", "station") if key in columns), None)


def bgs_text(c: dict[str, Any]) -> str:
    """État BGS qui fait les prix : celui de la faction qui tient la station retenue (au dernier saut connu), sinon
    celui du système ; « - » inconnu."""
    state = c.get("station_state") or c.get("faction_state")
    if not state:
        return "-"
    states = [s for s in bgs_states(c.get("station_states")) if s != "None"] if c.get("station_state") else []
    return states_label(states, None) if len(states) > 1 else state_label(state, None)


# l'aide courte des cases des boucles de puissance : le détail du catalogue, horodaté, ferait une infobulle d'une page
LOOP_BOX_HELP = {
    TRANSPORT: N_(
        "Prendre des marchandises Powerplay chez le contact d'un système de ta puissance et les livrer dans la cible :"
        " chiffré sur tes livraisons, ton quota par demi-heure et tes boucles mesurées."
    ),
    FLOOD: N_(
        "Revendre dans la cible, à {ceiling} cr/t au plus, des biens peu chers achetés dans un de tes systèmes :"
        " chiffré sur tes reventes et tes boucles mesurées."
    ),
}
LOOP_BOX_COMBINED = N_("Cochée avec l'autre, la boucle combinée « {combined} » compte aussi.")


def activity_box_help(key: str, rules: GameRules, *, context: str = "profile") -> str:
    """Ce que dit une case d'activité de l'écran Destinations : le nom de l'activité et ce qu'elle est ; pour le
    transport et le marché inondé, une phrase courte et la règle de leur boucle combinée."""
    if context not in ("profile", "welcome", "revisit"):
        raise ValueError("Unknown activity-help context")
    activity = rules.activities.get(key)
    label = terms.term("activity", key)
    if key in LOOP_BOX_HELP:
        values = {"ceiling": rules.verification.flood_price_max, "combined": terms.term("activity", COMBINED)}
        text = tr(LOOP_BOX_HELP[key]).format(**values) + " " + tr(LOOP_BOX_COMBINED).format(**values)
    else:
        text = activity.detail if activity else ""
    if context == "revisit":
        return tr(
            "{0} : {1}\nLe score d'un système est celui de sa meilleure activité pratiquée, et la colonne « Activité »"
            " dit laquelle. Clique sur « Enregistrer » pour confirmer tes choix."
        ).format(label, text)
    if context == "welcome":
        return tr(
            "{0} : {1}\nLe score d'un système est celui de sa meilleure activité pratiquée, et la colonne « Activité »"
            " dit laquelle. Tes choix seront enregistrés à la fin de cet accueil, après l'étape des données de départ."
        ).format(label, text)
    return tr(
        "{0} : {1}\nLe score d'un système est celui de sa meilleure activité pratiquée, et la colonne « Activité »"
        " dit laquelle. « Appliquer » mémorise le choix et relance le calcul des destinations, une fois pour tous tes"
        " changements."
    ).format(label, text)


def evaluated_text(parameters: Mapping[str, Any], rules: GameRules) -> str:
    """Ce que la table a évalué : les activités cochées, et les méthodes quand le minage en est."""
    keys = [str(k) for k in (parameters.get("activities") or ["sell_mined_resources"])]
    parts: list[str] = []
    for key in keys:
        if key == "sell_mined_resources":
            methods = [str(m) for m in (parameters.get("mining_methods") or ["laser"])]
            parts.append("minage " + ", ".join(METHOD_LABELS.get(m, m) for m in methods))
        else:
            parts.append(activity_short(key))
    return " + ".join(parts) or "rien de coché"


# --- ce que tu évalues : zone A de l'écran Destinations ----------------------------------------------------------

# les méthodes de minage telles que l'écran les nomme (`METHOD_LABELS` reste la forme des documents), traduites à
# l'affichage
METHOD_NAMES = {
    "laser": N_("laser"),
    "abrasion": N_("abrasion"),
    "subsurface": N_("sous-surface"),
    "core": N_("cœur"),
    "planetary": N_("planétaire (Rhino)"),
}
# une méthode dans une liste déjà entre parenthèses (« minage (laser, planétaire/Rhino) ») : pas de parenthèses
# imbriquées
METHOD_INLINE_NAMES = {"planetary": N_("planétaire/Rhino")}
# « Recalculer » des Destinations : un calcul local (D168 n'interdit qu'un « maintenant » pour un service communautaire)
RECOMPUTE_HELP = N_(
    "Refait le classement tout de suite, avec ce que tu évalues et les données déjà reçues : un calcul local, sans rien"
    " demander aux services. Il se refait aussi seul quand tes journaux avancent, toutes les 30 min et après chaque"
    " rafraîchissement."
)
LOCAL_RECOMPUTE_HELP = N_(
    "Demande le recalcul du classement global avec les données déjà reçues, sans collecte supplémentaire."
    " Le calcul peut commencer plus tard."
)
# tâches automatiques coupées dans la configuration : ni recalcul seul ni « Recalculer » (le moteur n'a pas démarré
# son ordonnanceur) ; dit sans nom de variable (proposition, section 6)
JOBS_OFF_TEXT = N_(
    "Les tâches automatiques sont coupées dans la configuration : le classement ne se calcule pas tant qu'elles le"
    " restent."
)
FRESH_RANKING_HOURS = 24  # au-delà, la pastille de fraîcheur du classement passe en couleur d'avertissement
PROFILE_HELP = N_(
    "Ce que calcule le classement : ta puissance, les activités que tu pratiques, tes méthodes de minage, ta soute de"
    " minage et le pad de ton vaisseau (les stations plus petites sont écartées de l'évaluation et de la fiche d'un"
    " système) ; puis d'où partent les distances. « Modifier ▾ » pour les changer : un seul"
    " recalcul pour tous tes changements. Les filtres, eux, ne changent que ce qui s'affiche."
)
PAD_FILTER_HELP = N_(
    "Masque les destinations dont la station de vente retenue a un pad plus petit. Un filtre d'affichage : ni"
    " l'évaluation ni la fiche d'un système n'en dépendent, elles suivent le pad de ton vaisseau (« Ce que"
    " j'évalue »)."
)
SHIP_PAD_HELP = N_(
    "Pad du profil général. Lors d’une comparaison de flotte, chaque vaisseau utilise son propre pad pour choisir"
    " ses stations. Les autres calculs qui suivent ce profil utilisent la valeur de référence."
)
REFERENCE_HELP = N_(
    "Lieu de départ des distances (colonne AL, fiche de l'écran Ici, marchés de voisinage) : vide = ta dernière"
    " position connue ; sinon un système connu localement, avec ses coordonnées. Mémorisé."
)


def method_name(method: str) -> str:
    """Le nom d'une méthode de minage à l'écran, dans la langue de l'interface."""
    return tr(METHOD_NAMES[method]) if method in METHOD_NAMES else method


def method_inline_name(method: str) -> str:
    """Le nom d'une méthode dans une liste entre parenthèses : « planétaire/Rhino », pas « planétaire (Rhino) »."""
    return tr(METHOD_INLINE_NAMES[method]) if method in METHOD_INLINE_NAMES else method_name(method)


def practised_text(activities: Sequence[str] | frozenset[str], methods: Sequence[str] | frozenset[str]) -> str:
    """Les activités pratiquées dans l'ordre de l'écran, le minage avec ses méthodes : « minage (laser, cœur),
    primes »."""
    chosen = {str(key) for key in activities}
    parts: list[str] = []
    for key in (*SCOREABLE_ACTIVITIES, *sorted(chosen - set(SCOREABLE_ACTIVITIES))):
        if key not in chosen:
            continue
        name = activity_short(key)
        if key == MINING_ACTIVITY:
            wanted = {str(m) for m in methods}
            order = (*METHOD_NAMES, *sorted(wanted - set(METHOD_NAMES)))
            listed = ", ".join(method_inline_name(m) for m in order if m in wanted)
            name = f"{name} ({listed})" if listed else name
        parts.append(name)
    return ", ".join(parts) or tr("aucune activité")


def _origin_word(info: Mapping[str, Any]) -> str:
    origins = {"choisi": tr("choisi"), "commandant": tr("ta position"), "profil": tr("profil")}
    return origins.get(str(info.get("mode")), str(info.get("mode") or ""))


def reference_text(info: Mapping[str, Any] | None) -> str:
    """Describe the origin used to calculate distances when its coordinates are available. reference_warning covers
    a missing position.
    """
    if not info or not info.get("known") or not str(info.get("name") or "").strip():
        return ""
    return tr("distances depuis {0} ({1})").format(info.get("name"), _origin_word(info))


def reference_warning(info: Mapping[str, Any] | None, *, ranked: bool) -> str:
    """L'avertissement du départ, à côté du résumé de « Ce que j'évalue » et en couleur d'avertissement : aucun départ
    (ni puissance ni point de départ, au premier lancement accueil reporté), ou un départ sans coordonnées connues ;
    vide quand les distances partent d'un lieu connu. `ranked` : un classement existe, dont les distances restent
    affichées."""
    if not info:
        return ""
    name = str(info.get("name") or "").strip()
    if not name:
        return "⚠ " + tr("point de départ inconnu : choisis ta puissance ou ton point de départ (« Modifier ▾ »)")
    if info.get("known"):
        return ""
    tail = tr("distances du dernier classement") if ranked else tr("distances inconnues")
    return "⚠ " + tr("coordonnées de {0} ({1}) inconnues : {2}").format(name, _origin_word(info), tail)


MINING_SHIP_HELP = N_(
    "Ton dernier vaisseau équipé d'un outil de minage, lu dans son dernier Loadout : sa soute et ce que son outillage"
    " permet. Ton réglage de soute et tes méthodes restent ceux du calcul ; « Modifier ▾ » pour les accorder à lui."
)


def mining_ship_warning(
    *,
    activities: Sequence[str] | frozenset[str],
    methods: Sequence[str] | frozenset[str],
    capacity: int | None,
    ship: Mapping[str, Any] | None,
) -> str:
    """L'écart entre « Ce que j'évalue » et ton dernier vaisseau de minage (`repo.Fleet.mining`), sans rien changer à
    ton réglage : « ⚠ soute réglée à 192 t : ton dernier vaisseau de minage (Type-11 Prospector) en emporte 214 » ;
    vide sans minage pratiqué, sans vaisseau de minage connu ou sans écart (D195)."""
    if MINING_ACTIVITY not in activities or not ship or not ship.get("name"):
        return ""
    parts: list[str] = []
    tons = ship.get("capacity")
    if capacity and isinstance(tons, int) and tons and int(capacity) != tons:
        parts.append(
            tr("soute réglée à {0} t : ton dernier vaisseau de minage ({1}) en emporte {2}").format(
                capacity, ship["name"], tons
            )
        )
    allowed = {str(m) for m in ship.get("methods") or []}
    missing = [m for m in METHOD_NAMES if m in methods and m not in allowed and m != "planetary"]
    if allowed and missing:
        parts.append(
            tr("méthodes que son outillage ne permet pas : {0}").format(", ".join(method_name(m) for m in missing))
        )
    return "⚠ " + tr(" ; ").join(parts) if parts else ""


def profile_summary(
    *,
    power: str | None,
    activities: Sequence[str] | frozenset[str],
    methods: Sequence[str] | frozenset[str],
    capacity: int | None,
    pad: str | None,
    reference: Mapping[str, Any] | None,
    mining_ship: Mapping[str, Any] | None = None,
    role_profile: RoleProfile | None = None,
) -> str:
    """Summarize the power, docking requirement, mining cargo and reference point before the longer activity list,
    so narrow layouts first elide the list. Show cargo only for mining and explain missing reference coordinates
    separately.
    """
    parts = [tr("Pour {0}").format(power) if power else tr("puissance à choisir")]
    if role_profile is not None and role_profile.status != "absent":
        assignments = set()
        if MINING_ACTIVITY in activities:
            assignments.update(("ring_mining", "planetary_mining"))
        if TRANSPORT in activities:
            assignments.add("power_transport")
        if FLOOD in activities:
            assignments.add("flood")
        if assignments:
            if role_profile.status == "current":
                summaries = (
                    tuple(dict.fromkeys(text for key, text in role_profile.by_assignment if key in assignments))
                    if role_profile.by_assignment
                    else role_profile.summaries
                )
                if summaries:
                    parts.append(tr("configurations par activité : {0}").format(tr(" ; ").join(summaries)))
            else:
                parts.append(
                    tr("configurations de vaisseaux en préparation")
                    if role_profile.status == "pending"
                    else tr("configurations de vaisseaux à vérifier")
                )
        where = reference_text(reference)
        if where:
            parts.append(where)
        parts.append(practised_text(activities, ()))
        return " · ".join(parts)
    if pad:
        parts.append(tr("pad {0}").format(pad))
    if MINING_ACTIVITY in activities:
        tons = (mining_ship or {}).get("capacity")
        if capacity:
            parts.append(tr("soute {0} t").format(capacity))
        elif isinstance(tons, int) and tons:
            # rien de réglé : la soute de ton dernier vaisseau de minage, plus celle du vaisseau courant (D195)
            parts.append(tr("soute {0} t ({1})").format(tons, (mining_ship or {}).get("name")))
        else:
            parts.append(tr("soute du vaisseau actuel"))
    where = reference_text(reference)
    if where:
        parts.append(where)
    parts.append(practised_text(activities, methods))
    return " · ".join(parts)


def ago_text(hours: float, *, lang: Lang | None = None) -> str:
    """« il y a 45 min », « il y a 6 h », « il y a 3 j », « à l'instant » : l'arrondi se fait avant le découpage,
    jamais « 60 min » ni « 48 h »."""
    translate = tr if lang is None else lang.tr
    minutes = round(max(hours, 0.0) * 60)
    if minutes < 1:
        return translate(N_("à l'instant"))
    if minutes < 60:
        return translate(N_("il y a {0} min")).format(minutes)
    whole = round(hours)
    if whole < 48:
        return translate(N_("il y a {0} h")).format(whole)
    return translate(N_("il y a {0} j")).format(round(hours / 24))


RANKING_LISTED_WORDS = Nn_(
    "Classement calculé le {0} UTC, {1} système : {2}.",
    "Classement calculé le {0} UTC, {1} systèmes : {2}.",
)
RANKING_WORDS = Nn_(
    "Classement calculé le {0} UTC, {1} système.",
    "Classement calculé le {0} UTC, {1} systèmes.",
)


RANKING_JOB_OUTCOMES = {
    "capacity": N_("Le classement dépasse la capacité locale"),
    "invalid_data": N_("Certaines données du classement ne peuvent pas être traitées"),
    "storage": N_("Le classement n'a pas pu être préparé"),
}


def job_summary(job: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Render admitted ranking outcomes without inspecting technical error text."""
    outcome = job.get("last_outcome") if job.get("name") == "candidates" else None
    if job.get("last_status") == "erreur" and type(outcome) is str and outcome in RANKING_JOB_OUTCOMES:
        translate = tr if lang is None else lang.tr
        return translate(RANKING_JOB_OUTCOMES[outcome])
    return str(job.get("last_summary") or "")


def ranking_freshness(
    run: Mapping[str, Any] | None,
    now: datetime,
    *,
    power: str | None,
    activities: Sequence[str] | frozenset[str],
    methods: Sequence[str] | frozenset[str],
    pad: str | None,
    running: bool = False,
    error: str | None = None,
    jobs: bool = True,
    terms_lang: str | None = None,
    selection_stamp: str | None = None,
    prose: rank_prose.RankProseContext | None = None,
    job_state: Mapping[str, Any] | None = None,
    role_profile: RoleProfile | None = None,
) -> dict[str, str]:
    """La pastille de fraîcheur du classement, à droite de « Ce que j'évalue » : `text`, `tone` (« muted » : neutre,
    « warn » : avertissement) et `tip`.

    Neutre tant que le classement a moins de `FRESH_RANKING_HOURS` et qu'il a été calculé avec ce que tu évalues ;
    en avertissement au-delà, ou quand il l'a été pour une autre puissance, avec d'autres activités, d'autres méthodes
    de minage (minage pratiqué), un autre pad ou d'autres termes du jeu que ceux affichés (`terms_lang` : sa prose
    rangée, raisons et vérifications, est composée dans les termes de son calcul ; None, rien n'est comparé). `run` :
    la dernière table (`views.candidates_page`, paramètres déjà lus) ; `running` : un recalcul est en cours ;
    `error` : la dernière relecture a échoué ; `jobs` : les tâches automatiques tournent (coupées dans la
    configuration, rien ne recalcule le classement, « Recalculer » non plus)."""
    if prose is not None:
        return _ranking_freshness_context(
            run,
            now,
            power=power,
            activities=activities,
            methods=methods,
            pad=pad,
            error=error,
            selection_stamp=selection_stamp,
            prose=prose,
            job_state=job_state or {},
            role_profile=role_profile,
        )
    button = (
        tr(
            "« Recalculer » refait le classement tout de suite, avec ce que tu évalues et les données déjà reçues (un"
            " calcul local, sans rien demander aux services) ; il se refait aussi seul quand tes journaux avancent et"
            " après les collectes."
        )
        if jobs
        else tr(JOBS_OFF_TEXT)
    )
    if error:
        return {"text": "⚠ " + tr("classement impossible : {0}").format(error), "tone": "warn", "tip": button}
    if not run:
        text = tr("premier classement en calcul…") if running else tr("aucun classement calculé")
        return {"text": text, "tone": "muted", "tip": button}
    parameters = run.get("parameters") or {}
    if not isinstance(parameters, Mapping):
        parameters = {}
    hours = age_hours(now, run.get("generated_at"))
    ago = ago_text(hours) if hours is not None else "?"
    chosen = {str(a) for a in activities}
    differences: list[tuple[str, str]] = []
    role_difference = freshness_difference(parameters, role_profile)
    if role_difference is not None:
        differences.append(role_difference)
    managed_roles = role_profile is not None and role_profile.status != "absent"
    if selection_stamp is not None and parameters.get(market_selection.PARAMETER) != selection_stamp:
        differences.append(
            (
                tr("classement avant le choix de marché"),
                tr(
                    "Les chiffres affichés précèdent le choix enregistré. Le prochain calcul local appliquera ce choix."
                ),
            )
        )
    run_power = str(run.get("power") or "")
    if power and run_power and run_power != power:
        differences.append(
            (
                tr("classement calculé {0} pour {1}").format(ago, run_power),
                tr("Puissance du classement : {0} ; la tienne : {1}.").format(run_power, power),
            )
        )
    listed = parameters.get("activities")
    if isinstance(listed, list) and {str(a) for a in listed} != chosen:
        differences.append(
            (
                tr("classement calculé {0} avec d'autres activités").format(ago),
                tr("Activités du classement : {0} ; les tiennes : {1}.").format(
                    practised_text(listed, parameters.get("mining_methods") or []), practised_text(chosen, methods)
                ),
            )
        )
    run_methods = parameters.get("mining_methods")
    if (
        not managed_roles
        and MINING_ACTIVITY in chosen
        and isinstance(listed, list)
        and MINING_ACTIVITY in listed
        and isinstance(run_methods, list)
        and {str(m) for m in run_methods} != {str(m) for m in methods}
    ):
        differences.append(
            (
                tr("classement calculé {0} avec d'autres méthodes de minage").format(ago),
                tr("Méthodes de minage du classement : {0} ; les tiennes : {1}.").format(
                    ", ".join(method_name(str(m)) for m in run_methods),
                    ", ".join(method_name(m) for m in METHOD_NAMES if m in set(methods)),
                ),
            )
        )
    run_pad = parameters.get("required_pad")
    if not managed_roles and pad and isinstance(run_pad, str) and run_pad and run_pad != pad:
        differences.append(
            (
                tr("classement calculé {0} pour un pad {1}").format(ago, run_pad),
                tr("Pad du classement : {0} ; celui de ton vaisseau : {1}.").format(run_pad, pad),
            )
        )
    run_terms = parameters.get(TERMS_PARAMETER)
    if terms_lang and run_terms != terms_lang:
        shown = terms.choice_label(terms_lang, terms_lang)
        before = (
            terms.choice_label(str(run_terms), str(run_terms))
            if run_terms in terms.LANGS
            else tr("les libellés d'Emerit d'avant ce réglage")
        )
        differences.append(
            (
                tr("classement calculé {0} avec d'autres termes du jeu").format(ago),
                tr(
                    "Termes du jeu du classement : {0} ; ceux de l'affichage : {1}. Ses raisons et ses vérifications"
                    " sont rangées avec lui : elles se récrivent au recalcul, déjà demandé (un calcul local)."
                ).format(before, shown),
            )
        )
    old = hours is None or hours >= FRESH_RANKING_HOURS
    text = differences[0][0] if differences else tr("classement calculé {0}").format(ago)
    warn = old or bool(differences)
    if warn:
        text = "⚠ " + text
    if running:
        text += " · " + tr("recalcul en cours…")
    count = run.get("candidate_count")
    stamp, systems = utc_stamp_text(run.get("generated_at")), amount_text(count) if count is not None else "?"
    cardinal = count if count is not None else 2
    if isinstance(listed, list):
        head = (
            i18n.interface()
            .ntr(*RANKING_LISTED_WORDS, cardinal)
            .format(stamp, systems, practised_text(listed, run_methods if isinstance(run_methods, list) else []))
        )
    else:  # une table d'avant ces paramètres : ce qu'elle a évalué n'est pas dit
        head = i18n.interface().ntr(*RANKING_WORDS, cardinal).format(stamp, systems)
    lines = [head]
    lines.extend(detail for _text, detail in differences)
    if old:
        lines.append(
            tr("Plus de {0} h : prix, demandes et états Powerplay ont pu changer depuis.").format(FRESH_RANKING_HOURS)
        )
    lines.append(button)
    return {"text": text, "tone": "warn" if warn else "muted", "tip": "\n".join(lines)}


def _ranking_freshness_context(
    run: Mapping[str, Any] | None,
    now: datetime,
    *,
    power: str | None,
    activities: Sequence[str] | frozenset[str],
    methods: Sequence[str] | frozenset[str],
    pad: str | None,
    error: str | None,
    selection_stamp: str | None,
    prose: rank_prose.RankProseContext,
    job_state: Mapping[str, Any],
    role_profile: RoleProfile | None = None,
) -> dict[str, str]:
    """Compose independent freshness, read and scheduler facts without rewriting old rows."""
    available = bool(job_state.get("available"))
    running = bool(job_state.get("running"))
    requested = job_state.get("requested") is not None
    job_error = job_state.get("last_status") == "erreur"
    status = (
        tr("recalcul en cours…")
        if running
        else tr("recalcul demandé")
        if available and requested
        else tr("recalcul indisponible")
        if not available and (job_state.get("declared") or job_state.get("jobs_enabled") is False)
        else ""
    )
    action = (
        tr(JOBS_OFF_TEXT)
        if job_state.get("jobs_enabled") is False
        else tr("La tâche attend des données ou des réglages modifiés avant de relancer le classement.")
        if job_state.get("inputs_blocked")
        else tr(LOCAL_RECOMPUTE_HELP)
        if available
        else tr("Le recalcul global est indisponible tant que cette tâche ne peut pas démarrer.")
    )
    facts: list[str] = []
    details: list[str] = []
    warn = bool(error or job_error)
    if run:
        parameters = run.get("parameters")
        parameters = parameters if isinstance(parameters, Mapping) else {}
        role_difference = freshness_difference(parameters, role_profile)
        if role_difference is not None:
            facts.append(role_difference[0])
            details.append(role_difference[1])
            warn = True
        managed_roles = role_profile is not None and role_profile.status != "absent"
        compatibility = rank_prose.run_compatibility(
            parameters, prose, selection_stamp=selection_stamp or "", checks_signature=checks.SIGNATURE
        )
        if selection_stamp is not None and "market_selection" in compatibility.mismatches:
            facts.append(tr("classement avant le choix de marché"))
            details.append(
                tr(
                    "Les chiffres affichés précèdent le choix enregistré."
                    " Le prochain recalcul du classement global appliquera ce choix."
                )
            )
            warn = True
        if any(key != "market_selection" for key in compatibility.mismatches):
            stored = compatibility.stored_context
            facts.append(
                tr("libellés du classement à recalculer")
                if stored
                else tr("langue des libellés du classement inconnue")
            )
            if stored:
                details.append(
                    tr("Libellés du classement : {0} ; termes du jeu : {1} ; version {2}.").format(
                        i18n.LANGUAGES[stored.lang.code],
                        terms.choice_label(stored.terms_code, stored.terms_code),
                        stored.version,
                    )
                )
            else:
                details.append(
                    tr(
                        "La langue, les termes ou la version des anciens libellés ne sont pas connus. "
                        "Ils restent lisibles jusqu'au recalcul du classement global."
                    )
                )
            details.append(
                tr("Libellés attendus : {0} ; termes du jeu : {1}.").format(
                    i18n.LANGUAGES[prose.lang.code], terms.choice_label(prose.terms_code, prose.terms_code)
                )
            )
            warn = True
        hours = age_hours(now, run.get("generated_at"))
        old = hours is None or hours >= FRESH_RANKING_HOURS
        chosen = {str(a) for a in activities}
        listed, recorded_methods = parameters.get("activities"), parameters.get("mining_methods")
        changed = bool(
            (power and run.get("power") and power != run.get("power"))
            or (isinstance(listed, list) and set(listed) != chosen)
            or (
                not managed_roles
                and MINING_ACTIVITY in chosen
                and isinstance(recorded_methods, list)
                and set(recorded_methods) != set(methods)
            )
            or (not managed_roles and pad and parameters.get("required_pad") and parameters.get("required_pad") != pad)
        )
        age = ago_text(hours) if hours is not None else "?"
        profile = (
            tr("profil différent · calculé {0}").format(age) if changed else tr("classement calculé {0}").format(age)
        )
        count = run.get("candidate_count")
        details.append(
            i18n.interface()
            .ntr(*RANKING_WORDS, count if count is not None else 2)
            .format(utc_stamp_text(run.get("generated_at")), amount_text(count) if count is not None else "?")
        )
        if changed:
            details.append(tr("Le classement ne correspond plus à ton profil de calcul actuel."))
        if old:
            details.append(
                tr("Plus de {0} h : prix, demandes et états Powerplay ont pu changer depuis.").format(
                    FRESH_RANKING_HOURS
                )
            )
        warn = warn or old or changed
    else:
        profile = tr("aucun classement calculé")
    if error or job_error:
        facts.append(
            tr("calcul et lecture en erreur")
            if error and job_error
            else tr("lecture du classement en erreur")
            if error
            else tr("dernier calcul en erreur")
        )
        if error:
            details.append(tr("Erreur de lecture : {0}").format(error))
        if job_error:
            details.append(
                tr("Dernier calcul en erreur le {0} UTC : {1}.").format(
                    utc_stamp_text(job_state.get("last_finished_at")), job_summary(job_state) or "?"
                )
            )
    facts.append(profile)
    if status:
        facts.append(status)
    details.extend(item for item in (status, action) if item)
    return {
        "text": ("⚠ " if warn else "") + " · ".join(facts),
        "tone": "warn" if warn else "muted",
        "tip": "\n".join(details),
    }


def doing_text(c: dict[str, Any]) -> str:
    """Ce qui paie le mieux ici parmi les activités pratiquées : c'est de cette activité qu'est le score."""
    key = str(c.get("best_activity") or "")
    if not key:
        return "-"
    return activity_label({"key": key, "label": c.get("best_activity_label")}, short=True)


def _mining_candidate_available(candidate: Mapping[str, Any]) -> bool:
    evidence = candidate.get("evidence")
    if isinstance(evidence, Mapping) and "mining_basket_receipt" in evidence:
        score = candidate.get("merit_score") or evidence.get("merit_score") or {}
        if not isinstance(score, Mapping) or not _mining_receipt_admits_decision(
            evidence, mining_receipt_reference_rate(candidate.get("activity_scores"), score)
        ):
            return False
    return all(mining_decision_available(a) for a in candidate.get("activity_scores") or [])


def doing_tooltip(c: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Describe received activities, optionally with explicit score-surface languages."""
    ticked = c.get("chosen_activities")
    mining_available = _mining_candidate_available(c)

    def available(activity: Mapping[str, Any]) -> bool:
        return mining_decision_available(activity) and (activity.get("key") != MINING_ACTIVITY or mining_available)

    scores = sorted(
        c.get("activity_scores") or [],
        key=lambda s: (
            is_chosen(s, ticked) and available(s),
            is_chosen(s, ticked),
            s.get("merits_per_hour") is not None,
            s.get("merits_per_hour") or 0.0,
        ),
        reverse=True,
    )
    if not scores:
        return (
            tr("Aucune activité pratiquée ne paie de mérites ici.")
            if lang is None
            else lang.tr("Aucune activité pratiquée ne paie de mérites ici.")
        )
    lines = []
    for score in scores:
        admitted = available(score)
        merits = score.get("merits_per_hour") if admitted else None
        value = f"{fmt_merits(merits)} mérites/h" if merits is not None else "non chiffré"
        if lang is not None:
            value = (
                lang.tr("{0} mérites/h").format(fmt_merits(merits, lang=lang))
                if merits is not None
                else lang.tr("non chiffré")
            )
        grade = f" ({score.get('confidence')})" if admitted and score.get("confidence") else ""
        detail = (
            sheet.activity_detail(score, lang=lang, terms_code=terms_code)
            if (admitted or score.get("blocked")) and lang is not None
            else sheet.activity_detail(score)
            if admitted or score.get("blocked")
            else _ui_literal(lang, N_("estimation du minage indisponible"))
        )
        if lang is None:
            lines.append(f"{activity_label(score)}{tick_suffix(score, ticked)} : {value}{grade} — {detail}")
        else:
            lines.append(
                lang.tr("{0} : {1}{2} — {3}").format(
                    activity_label(score, lang=terms_code)
                    + tick_suffix(score, ticked, lang=lang, terms_code=terms_code),
                    value,
                    grade,
                    detail,
                )
            )
        role = option_role_text(score, lang=lang)
        if role:
            lines.append(role)
    return "\n".join(lines)


def activity_text(c: dict[str, Any]) -> str:
    activity = c.get("pp_activity")
    if not activity:
        return "?"
    label = terms.term("effect", activity, short=True)  # une colonne étroite : la forme courte s'il y en a une
    bonus = float(c.get("bonus") or 0.0)
    return f"{label} {bonus:+.0%}" if bonus else label


def per_ton_text(c: dict[str, Any]) -> str:
    """Mérites par tonne de la vente retenue, pénalités du système comprises : « 104 », « - » sans vente."""
    value = c.get("best_merits_per_ton")
    return "-" if value is None else amount_text(float(value))


def _per_ton_tooltip(c: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    value = c.get("best_merits_per_ton")
    if value is None:
        return None
    merit = c.get("merit_score") or {}
    penalty = (merit.get("penalty") or {}).get("value")
    text = _ui_literal(lang, N_("{0} à {1} : {2} mérites par tonne au prix retenu")).format(
        commodity_name(c.get("best_commodity"), terms_code=terms_code),
        c.get("best_station") or "?",
        amount_text(float(value), lang=lang) if lang is not None else f"{float(value):.0f}",
    )
    if penalty is not None and abs(float(penalty) - 1.0) > 0.005:
        factor = f"{float(penalty):.2f}"
        if lang is None or lang.source:
            factor = factor.replace(".", ",")
        text += _ui_literal(lang, N_(", pénalités du système comprises (×{0})")).format(factor)
    return text + _ui_literal(
        lang,
        N_(
            ".\nPour le minage, le score utilise le panier connu, sinon le ratio historique ou ce prix seul ;"
            " sa valeur et ses hypothèses figurent dans le détail."
        ),
    )


def rate_text(c: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Taux du système (vulnérabilité × pénalités) : « ×1,50 », « ~×2,14 » quand il est estimé, « - » inconnu."""
    value = c.get("system_factor")
    if value is None:
        return "-"
    text = "×" + (lang if lang is not None else i18n.interface()).decimal(float(value), 2)
    return ("~" + text) if c.get("system_factor_estimated") else text


def _rate_tooltip(c: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    detail = c.get("system_factor_detail")
    if c.get("system_factor") is None or not detail:
        return None
    head = _ui_literal(lang, N_("estimé")) if c.get("system_factor_estimated") else _ui_literal(lang, N_("mesuré"))
    lines = [
        _ui_literal(lang, N_("Taux du système {0} ({1}), rapporté à la loi de base :")).format(
            rate_text(c, lang=lang), head
        ),
        *str(detail).split(" ; "),
    ]
    reference = rate_reference_text(c, terms_code, ui_lang=lang)
    if reference:
        lines.append(_ui_literal(lang, N_("Référence : {0}")).format(reference))
    return "\n".join(lines)


def effect_word(effect: str | None, *, terms_code: str | None = None) -> str:
    """Un effet Powerplay tel que l'affichage le nomme (« déstabilisation », « Undermining ») : un terme du jeu ; « ? »
    sans effet."""
    return terms.term("effect", effect, terms_code) if effect else "?"


def commodity_name(symbol: str | None, *, short: bool = False, terms_code: str | None = None) -> str:
    """Une marchandise à l'affichage : le nom de son client (Platine, Cristaux de méthanol monohydraté), `short` la
    forme courte d'Emerit des colonnes étroites (Méthanol) ; « - » sans marchandise."""
    return terms.term("commodity", symbol, terms_code, short=short) if symbol else "-"


def res_level_text(level: str | None, *, terms_code: str | None = None) -> str:
    """Le niveau d'un RES dans une colonne : la forme courte du site ([Danger], [Riche], simple ; HAZ, High… pour le
    client anglais), « - » sans niveau."""
    return terms.term("site", level, terms_code, short=True) if level else "-"


def activity_short(key: str) -> str:
    """Le nom court d'une activité (cases et colonne « Activité » des Destinations) : la forme courte de son terme."""
    return terms.term("activity", key, short=True)


def activity_box_label(key: str) -> str:
    """Le libellé d'une case d'activité de « Modifier ▾ » (« Minage », « Mining ») : sa forme courte, une majuscule à
    l'initiale ; les phrases qui nomment la case le reprennent."""
    label = activity_short(key)
    return label[:1].upper() + label[1:]


def _times(value: float, *, lang: Lang | None = None) -> str:
    """« ×0,62 », « ×1 » : un multiplicateur tel que le fichier de règles le donne, avec la virgule du français et le
    point de l'anglais."""
    text = f"×{value:g}"
    source = lang.source if lang is not None else i18n_current() == SOURCE_LANGUAGE
    return text.replace(".", ",") if source else text


def penalty_scale(rules: GameRules, kind: str, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """« standard ×1, modérée ×0,84, élevée ×0,667, très élevée ×0,62 » : la table indicative du fichier de règles,
    ses niveaux dans les termes affichés."""
    table = rules.score.penalties.get(kind) or {}
    return ", ".join(
        f"{penalty_level(level, terms_code=terms_code)} {_times(table[level], lang=lang)}"
        for level in PENALTY_LEVELS
        if level in table
    )


def penalty_level(level: str | None, *, terms_code: str | None = None) -> str:
    """Un niveau de pénalité dans les termes affichés (« très élevée », « Very High ») ; « ? » sans niveau."""
    return terms.term("penalty_level", level, terms_code)


def penalty_note(*, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """La note des listes SSP et BFP : les niveaux dans les termes affichés, ceux que le panneau du jeu affiche
    (statut `panel`, `client` ou `source`) séparés des libellés d'Emerit à confirmer, puis ce qu'Emerit en apprend."""
    if lang is not None:
        proven_keys = [
            level for level in PENALTY_LEVELS if terms.status("penalty_level", level, terms_code) in terms.PROVEN
        ]
        guessed_keys = [level for level in PENALTY_LEVELS if level not in proven_keys]
        words = [penalty_level(level, terms_code=terms_code) for level in PENALTY_LEVELS]
        if not guessed_keys:
            note = lang.tr(PENALTY_NOTE["panel"]).format(", ".join(words))
        elif not proven_keys:
            note = lang.tr(PENALTY_NOTE["emerit"]).format(", ".join(words))
        else:
            note = lang.tr(PENALTY_NOTE["mixed"]).format(
                ", ".join(words),
                ", ".join(penalty_level(level, terms_code=terms_code) for level in proven_keys),
                ", ".join(penalty_level(level, terms_code=terms_code) for level in guessed_keys),
            )
        return f"{note} {lang.tr(PENALTY_LEARNING)}"
    words = [penalty_level(level) for level in PENALTY_LEVELS]
    proven = [penalty_level(level) for level in PENALTY_LEVELS if terms.status("penalty_level", level) in terms.PROVEN]
    guessed = [word for word in words if word not in proven]
    if not guessed:
        note = tr(PENALTY_NOTE["panel"]).format(", ".join(words))
    elif not proven:
        note = tr(PENALTY_NOTE["emerit"]).format(", ".join(words))
    else:
        note = tr(PENALTY_NOTE["mixed"]).format(", ".join(words), ", ".join(proven), ", ".join(guessed))
    return f"{note} {tr(PENALTY_LEARNING)}"


# l'état Powerplay d'un système, et les niveaux de SSP qu'il a d'ordinaire (la définition de la SSP les cite)
SSP_BY_STATE = (
    ("Exploited", ("standard", "moderate")),
    ("Fortified", ("moderate", "high")),
    ("Stronghold", ("very_high",)),
)
SSP_DEFINITION = N_(
    "{0}, {1} : résistance propre du système à la déstabilisation, liée surtout à son état Powerplay ({2}) et à sa"
    " population ; plus elle est haute, moins chaque action de déstabilisation rapporte de mérites. Fichier de règles :"
    " {3}."
)
BFP_DEFINITION = N_(
    "{0}, {1} : pénalité de profondeur derrière la ligne de front, d'après la distance entre la cible et ta ligne de"
    " front, le système {2} ou {3} de ta puissance le plus proche. Fichier de règles : {4}."
)


def penalty_scope_text(rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """« Elle ne pèse qu'en déstabilisation. » : les effets où les pénalités comptent, d'après le fichier de règles."""
    translate = lang.tr if lang is not None else tr
    words = [effect_word(effect, terms_code=terms_code) for effect in rules.score.penalties_effects]
    if not words:
        return translate(N_("Elle ne pèse sur aucun effet."))
    return translate(N_("Elle ne pèse qu'en {0}.")).format(translate(N_(" et ")).join(words))


def ssp_definition(rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Définition de la SSP, ses multiplicateurs lus dans le fichier de règles (jamais recopiés dans une phrase), ses
    niveaux et les états Powerplay dans les termes affichés."""
    # « Exploité : standard ou modérée » : le gabarit traduit porte l'espace française, jamais un « : » écrit ici
    translate = lang.tr if lang is not None else tr
    states = translate(N_(" ; ")).join(
        translate(N_("{0} : {1}")).format(
            terms.term("pp_state", state, terms_code),
            translate(N_(" ou ")).join(penalty_level(level, terms_code=terms_code) for level in levels),
        )
        for state, levels in SSP_BY_STATE
    )
    return (
        translate(SSP_DEFINITION).format(
            terms.term("penalty_name", "ssp", terms_code, short=True),
            terms.term("penalty_name", "ssp", terms_code),
            states,
            penalty_scale(rules, "ssp", lang=lang, terms_code=terms_code),
        )
        + " "
        + penalty_scope_text(rules, lang=lang, terms_code=terms_code)
    )


def bfp_definition(rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Définition de la BFP, ses multiplicateurs lus dans le fichier de règles."""
    translate = lang.tr if lang is not None else tr
    return (
        translate(BFP_DEFINITION).format(
            terms.term("penalty_name", "bfp", terms_code, short=True),
            terms.term("penalty_name", "bfp", terms_code),
            terms.term("pp_state", "Fortified", terms_code),
            terms.term("pp_state", "Stronghold", terms_code),
            penalty_scale(rules, "bfp", lang=lang, terms_code=terms_code),
        )
        + " "
        + penalty_scope_text(rules, lang=lang, terms_code=terms_code)
    )


def penalty_form_offered(c: Mapping[str, Any]) -> bool:
    """Le formulaire SSP et BFP de l'écran Ici n'est proposé que là où ces pénalités pèsent : dans un
    système tenu par une autre puissance, ou d'effet encore inconnu (décision 4)."""
    return penalties_apply(c)


def penalties_out_of_scope_text(
    c: Mapping[str, Any], now: datetime, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """« Pénalités de déstabilisation : sans objet ici (renforcement) », et le relevé ancien d'un système qui a changé
    de main."""
    translate = lang.tr if lang is not None else tr
    text = (
        translate(N_("Pénalités de déstabilisation : sans objet ici ({0})")).format(
            effect_word(c.get("pp_activity"), terms_code=terms_code)
        )
        if lang is None
        else lang.tr(N_("Pénalités de {0} : sans objet ici ({1})")).format(
            effect_word("undermining", terms_code=terms_code),
            effect_word(c.get("pp_activity"), terms_code=terms_code),
        )
    )
    if c.get("ssp") or c.get("bfp"):
        # une date et non « il y a 3 j », qui n'existe qu'en français : la phrase se traduit en entier
        text += translate(N_(" ; relevé ancien, hors du score : SSP {0} / BFP {1}, le {2}")).format(
            penalty_level(c.get("ssp"), terms_code=terms_code),
            penalty_level(c.get("bfp"), terms_code=terms_code),
            fmt_day(c.get("penalties_observed_at"), lang=lang),
        )
    return text


def stale_reading_text(c: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """« relevé du 16/09 (SSP Standard / BFP Very High), quand le système était Exploité : à refaire » : ton
    relevé de pénalités quand il date d'un état Powerplay que le système a quitté (`Candidate.stale_penalties`) ; None
    sinon. La SSP suit l'état : ce relevé n'étiquette plus le système, le score compte l'estimation en attendant."""
    stale = c.get("stale_penalties")
    if not stale:
        return None
    translate = lang.tr if lang is not None else tr
    return translate(N_("relevé du {0} (SSP {1} / BFP {2}), quand le système était {3} : à refaire")).format(
        fmt_day(stale.get("observed_at"), lang=lang),
        penalty_level(stale.get("ssp"), terms_code=terms_code),
        penalty_level(stale.get("bfp"), terms_code=terms_code),
        terms.term("pp_state", stale.get("state"), terms_code),
    )


def penalties_info_text(
    c: dict[str, Any], now: datetime, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """Describe received readings and estimates under an optional UI/client context.

    Estimates remain separate from recorded values and never select form inputs.
    Without an explicit language, preserve the legacy text and child call shape.
    """
    client = terms_code if terms_code is not None else lang.code if lang is not None else None
    translate = tr if lang is None else lang.tr
    separator = N_(" ; ") if lang is None else lang.tr(N_(" ; "))
    if not penalties_apply(c):
        return (
            penalties_out_of_scope_text(c, now)
            if lang is None
            else penalties_out_of_scope_text(c, now, lang=lang, terms_code=client)
        )
    guesses = [
        f"{name if lang is None else terms.term('penalty_name', key, client, short=True)} "
        f"~{penalty_level(guess) if lang is None else penalty_level(guess, terms_code=client)}"
        for key, name, recorded, guess in (
            ("ssp", "SSP", c.get("ssp"), c.get("ssp_estimated")),
            ("bfp", "BFP", c.get("bfp"), c.get("bfp_estimated")),
        )
        if not recorded and guess
    ]
    estimate = translate(N_("estimation {0}, comptée dans le score")).format(" / ".join(guesses)) if guesses else ""
    if c.get("ssp") or c.get("bfp"):
        if (i18n_current() if lang is None else lang.code) == SOURCE_LANGUAGE:
            age = (
                fmt_ago(now, c.get("penalties_observed_at"))
                if lang is None
                else fmt_ago(now, c.get("penalties_observed_at"), lang=lang)
            )
            seen = translate(N_("relevées {0}")).format(age)
        else:
            seen = translate(N_("relevées le {0}")).format(fmt_day(c.get("penalties_observed_at"), lang=lang))
        return separator.join((seen, estimate)) if estimate else seen
    stale = stale_reading_text(c) if lang is None else stale_reading_text(c, lang=lang, terms_code=client)
    if stale:
        return separator.join((stale, estimate)) if estimate else stale
    if estimate:
        return translate(N_("non relevées ; {0} : lis le panneau Powerplay en jeu pour la confirmer")).format(estimate)
    return translate(N_("non relevées : lis le panneau Powerplay du système en jeu"))


def penalties_text(c: dict[str, Any]) -> str:
    """SSP/BFP en abrégé (S, M, H, VH) ; « ~ » quand le niveau est déduit de tes relevés, « - » sans rien ; « – »
    hors déstabilisation, où elles sont sans objet (un relevé ancien ne s'y affiche pas en colonne, la fiche le
    garde)."""
    if not penalties_apply(c):
        return "–"

    def level(recorded: str | None, guessed: str | None) -> str:
        if recorded:
            return PENALTY_SHORT.get(recorded, "?")
        if guessed:
            return "~" + PENALTY_SHORT.get(guessed, "?")
        return "?"

    ssp = level(c.get("ssp"), c.get("ssp_estimated"))
    bfp = level(c.get("bfp"), c.get("bfp_estimated"))
    return "-" if ssp == bfp == "?" else f"{ssp}/{bfp}"


def fortress_text(c: dict[str, Any]) -> str:
    """Carrier forteresse : « - » quand la question ne se pose pas (hors Stronghold), « ? » quand elle reste ouverte."""
    status = str(c.get("carrier_status") or "inconnu")
    return {"sans objet": "-", "inconnu": "?"}.get(status, status)


def commodity_text(c: dict[str, Any]) -> str:
    """Marchandise retenue ; « ◉ » quand un hotspot de cette marchandise est relevé sur l'anneau visé."""
    if not c.get("best_commodity"):
        return "-"
    return commodity_name(c["best_commodity"], short=True) + (" ◉" if c.get("best_hotspot") else "")


def hotspot_summary(c: dict[str, Any]) -> str | None:
    """« Platine ×2, Painite (2 A Ring) ; Tritium (3 B Ring) » : hotspots relevés, anneau par anneau."""
    by_ring = (c.get("evidence") or {}).get("hotspots_by_ring") or {}
    keys = sorted(k for k in by_ring if by_ring[k].get("signals"))
    parts: list[str] = []
    for key in keys:
        entry = by_ring[key]
        located = {ore for other in keys if other.startswith(key + " ") for ore in by_ring[other]["signals"]}
        signals = sorted(
            ((k, v) for k, v in entry["signals"].items() if k not in located), key=lambda kv: (-int(kv[1]), kv[0])
        )
        if not signals:
            continue
        names = ", ".join(f"{commodity_name(k)}{f' ×{v}' if int(v) > 1 else ''}" for k, v in signals)
        where = body_short(entry.get("ring"), c.get("system_name")) or entry.get("ring")
        if entry.get("scope") == "body":
            where = tr("{0} (anneau à identifier)").format(where)
        parts.append(f"{names} ({where})")
    return tr(" ; ").join(parts) or None


def candidate_market_selection(
    c: Mapping[str, Any], *, include_origins: bool = True, lang: Lang | None = None
) -> dict[str, str] | None:
    """Expose local market restrictions from typed provenance only."""
    local = sheet.market_selection_words((c.get("evidence") or {}).get("market_selection"), lang=lang)
    selected = next((s for s in c.get("activity_scores") or [] if s.get("key") == c.get("best_activity")), {})
    origin = sheet.activity_market_selection_words(selected, lang=lang) if include_origins else None
    words = [item for item in (local, origin) if item]
    return (
        {"text": " · ".join(item["text"] for item in words), "tip": "\n".join(item["tip"] for item in words)}
        if words
        else None
    )


def historical_ranking_context(context: Mapping[str, Any] | None) -> str:
    """Describe only the recorded calculation, without borrowing current inputs."""
    data = context or {}
    unknown = tr("non conservé")
    if data.get("activity_preview"):
        return tr(
            "Scores précédents pour {0} au départ de {1} · distances depuis {2}. "
            "Le nouveau calcul peut faire apparaître d’autres systèmes."
        ).format(
            data.get("power") or unknown,
            data.get("reference_system") or unknown,
            data.get("distance_origin") or data.get("reference_system") or unknown,
        )
    if data.get("ship_configuration_recorded"):
        text = tr(
            "Calcul d’origine pour {0} au départ de {1}. La colonne Vaisseau indique la coque associée au taux"
            " lorsqu’elle a été enregistrée. Les distances inconnues sont incluses."
        ).format(data.get("power") or unknown, data.get("reference_system") or unknown)
    else:
        text = tr(
            "Calcul d'origine : puissance {0} · départ {1} · pad {2}. "
            "Vaisseau et soute : non conservés. Distances depuis ce départ ; distances inconnues incluses."
        ).format(
            data.get("power") or unknown, data.get("reference_system") or unknown, data.get("required_pad") or unknown
        )
    text += " " + tr("Date des règles : {0}.").format(data.get("rules_reference_date") or unknown)
    if data.get("mining_policy_legacy") is True:
        text += " " + tr(
            "Ancien calcul : ordre alphabétique ; rangs, mérites/h et filtre d'activité en tête"
            " suspendus jusqu'au recalcul."
        )
    return text


def historical_candidate_row(c: Mapping[str, Any], *, terms_code: str | None = None) -> list[str]:
    """Format recorded facts only; do not derive scores or apply current rules."""

    def number(value: Any) -> str:
        if type(value) not in (int, float) or not math.isfinite(value):
            return "-"
        return amount_text(value)

    def text(key: str) -> str:
        value = c.get(key)
        return str(value) if value is not None and value != "" else "-"

    values = {key: "-" for key in COLUMN_KEYS}
    score = number(c.get("merits_per_hour_est")) if c.get("status") != "exclu" else "-"
    interval = _ranked_ground_placement(c, i18n.interface(), compact=True)
    values.update(
        rank=text("rank"),
        system=text("system_name"),
        copy="",
        ship=sheet.ranked_ship_label(c) or "-",
        score=" · ".join(filter(None, (score, interval))),
        doing=activity_label({"key": c.get("best_activity"), "label": c.get("best_activity_label")}, lang=terms_code)
        if c.get("best_activity")
        else "-",
        per_ton=number(c.get("best_merits_per_ton")),
        distance=number(c.get("distance_ly")),
        front=number(c.get("frontline_distance_ly")),
        power=text("controlling_power"),
        state=terms.term("pp_state", c.get("powerplay_state"), terms_code) if c.get("powerplay_state") else "-",
        activity=terms.term("effect", c.get("pp_activity"), terms_code) if c.get("pp_activity") else "-",
        rate=number(c.get("system_factor")),
        res=res_level_text(c.get("res_level"), terms_code=terms_code),
        site=text("site_label"),
        station=text("best_station"),
        pad=text("best_station_pad"),
        commodity=commodity_name(c.get("best_commodity"), terms_code=terms_code),
        price=number(c.get("best_sell_price")),
        demand=number(c.get("best_demand")),
        observed=text("best_price_observed_at"),
        population=number(c.get("population")),
        status=status_label(c.get("status") or "?"),
        notes=tr(" ; ").join(str(value) for value in (*(c.get("checklist") or ()), *(c.get("reasons") or ()))),
    )
    if c.get("mining_policy_legacy") is True:
        values.update(rank="-", score="-", doing="-", ship="-")
    return [values[key] for key in COLUMN_KEYS]


def candidate_row(
    c: dict[str, Any],
    now: datetime | None = None,
    *,
    visible_columns: frozenset[str] | None = None,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[str]:
    """Valeurs de colonnes pour une ligne de candidat (dictionnaire de `views.candidates_view`).

    `now` date l'âge du relevé de prix et de demande (colonne « Relevé »).
    """
    moment = now or datetime.now(UTC)
    station = c.get("best_station") or "-"
    pad = (c.get("best_station_pad") or "?") if c.get("best_station") else "-"
    quote = _sale_quote(c)
    expected = sheet.quote_mark(quote)
    age_band, age_label = candidate_quote_age(c, moment, lang=lang)
    price = (
        "-"
        if c.get("best_sell_price") is None
        else f"{expected}{integer_text(c['best_sell_price'])}{'*' if c.get('community_goal') else ''}"
    )
    notes = " ; ".join([*(c.get("checklist") or []), *(c.get("reasons") or [])])
    restriction = candidate_market_selection(c, include_origins=False)
    score = fmt_score(c, lang=lang)
    receipt = (c.get("evidence") or {}).get("mining_basket_receipt")
    if c.get("best_activity") == MINING_ACTIVITY and isinstance(receipt, Mapping) and _mining_candidate_available(c):
        branch = receipt.get("branch")
        label = {"historical": N_("panier"), "ratio": N_("ratio"), "single_price": N_("prix seul")}.get(branch)
        if label:
            score += " · " + (_ui_literal(lang, label))
    annotation = ""
    if c.get("market_selection_pending"):
        annotation = tr("avant choix")
    elif restriction:
        annotation = restriction["text"]
    front = c.get("frontline_distance_ly")
    values = [
        str(c.get("rank") or ""),
        score,
        doing_text(c),
        per_ton_text(c),
        str(c.get("system_name") or ""),
        "",
        sheet.ranked_ship_label(c, lang=lang) or "—",
        "?" if c.get("distance_ly") is None else amount_text(c["distance_ly"]),
        "?" if front is None else amount_text(float(front)),
        str(c.get("controlling_power") or "?"),
        terms.term("pp_state", c.get("powerplay_state")),  # la clé reste en base, le terme s'affiche
        bgs_text(c),
        activity_text(c),
        rate_text(c),
        res_level_text(c.get("res_level")),
        site_text(c),
        hotspots_text(c, lang=lang, terms_code=terms_code),
        overlap_text(c, lang=lang, terms_code=terms_code if lang is not None else None),
        station,
        pad,
        commodity_text(c),
        price,
        fmt_part(c, lang=lang),
        "-" if c.get("best_demand") is None else integer_text(c["best_demand"]),
        age_label,
        penalties_text(c),
        "?" if c.get("population") is None else population_text(int(c["population"])),
        fortress_text(c),
        verification_flags(c),
        status_label(c.get("status") or "?"),
        notes,
    ]
    columns = frozenset(COLUMN_KEYS) if visible_columns is None else visible_columns
    age_owner = quote_age_column(columns)
    if age_band and age_owner in ("price", "station"):
        index = COLUMN_INDEX[age_owner]
        values[index] = _ui_literal(lang, N_("{0} · {1}")).format(values[index], age_label)
    owner = next((key for key in ("price", "score", "station", "status") if key in columns), None)
    if annotation and owner is not None:
        index = COLUMN_INDEX[owner]
        values[index] = annotation + " · " + values[index]
    origin = candidate_market_selection(c)
    if origin and origin != restriction and "score" in columns and not c.get("market_selection_pending"):
        origin_words = sheet.activity_market_selection_words(
            next((s for s in c.get("activity_scores") or [] if s.get("key") == c.get("best_activity")), {})
        )
        if origin_words:
            values[COLUMN_INDEX["score"]] = origin_words["text"] + " · " + values[COLUMN_INDEX["score"]]
    return values


# --- filtres ----------------------------------------------------------------------------------------------------

RES_CHOICES = ("res_hazardous", "res_high", "res_low", "res")
# les niveaux de RES du plus dangereux au plus pauvre (infobulle de la colonne)
RES_ORDER = ("res_hazardous", "res_high", "res", "res_low")
CARRIER_CHOICES = ("absent", "sans objet", "inconnu", "présent", "non présent")
# les valeurs du filtre du porte-vaisseaux de forteresse telles que l'écran les dit (la clé reste en base)
CARRIER_LABELS = {
    "absent": N_("absent"),
    "sans objet": N_("sans objet"),
    "inconnu": N_("inconnu"),
    "présent": N_("présent"),
    "non présent": N_("non présent"),
}
ACTIVITY_CHOICES = ("undermining", "reinforcement", "acquisition")
# les lettres de vérification, dans l'ordre de la colonne « Vérif » ; le filtre n'en retient pas d'autres
VERIF_LETTERS = "CRTEV"


def verif_letters(text: str | None) -> str:
    """Les lettres de vérification exigées, dans l'ordre de la colonne : « ce », « E C » ou « CX » deviennent « CE »,
    « CE » et « C » (la requête ignorait déjà les autres caractères : les mêmes lignes passent)."""
    wanted = str(text or "").upper()
    return "".join(letter for letter in VERIF_LETTERS if letter in wanted)


@dataclass(frozen=True)
class CandidateFilter:
    """Filtres de la table des candidats ; chaque champ vide ou None ne filtre pas.

    `search` : un nom de système ou de station, contenu dans le nom (la recherche de l'écran Destinations, Ctrl+F) ;
    `doing` : l'activité en tête de la ligne (`best_activity`, la colonne « Activité »), à ne pas confondre avec
    `activity`, l'effet Powerplay de l'action (colonne « Effet »)."""

    status: str | None = None
    hide_excluded: bool = True
    commodity: str = ""
    max_distance: float | None = None
    power: str | None = None
    power_not: str | None = None
    state: str | None = None
    res: str | None = None
    site: str = ""
    hotspot: str = ""
    overlap: bool = False
    # seulement les systèmes dont la puissance est vulnérable à la vente de minerai (Zemina Torval)
    vulnerable: bool = False
    price_min: int | None = None
    price_max: int | None = None
    demand_min: int | None = None
    pad_min: str | None = None
    carrier: str | None = None
    method: str | None = None
    verif: str = ""
    max_age_hours: float | None = None
    activity: str | None = None
    max_front: float | None = None
    max_population: int | None = None
    ssp_max: str | None = None
    bfp_max: str | None = None
    bgs_state: str | None = None
    search: str = ""
    doing: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> CandidateFilter:
        """Un filtre mémorisé (`ui:candidates_filter`), sous sa forme d'avant ou d'aujourd'hui : une clé absente prend
        sa valeur par défaut (la recherche et l'activité en tête sont nées avec « Destinations : filtres »), une clé
        inconnue est ignorée, les lettres de vérification passent dans l'ordre de la colonne (`verif_letters`)."""
        if not isinstance(data, dict):
            return cls()
        values: dict[str, Any] = {}
        defaults = cls()
        for name, default in asdict(defaults).items():
            raw = data.get(name, default)
            if default is None or raw is None:
                values[name] = raw if raw not in ("", []) else None
            elif isinstance(default, bool):
                values[name] = bool(raw)
            elif isinstance(default, str):
                values[name] = str(raw)
            else:
                values[name] = raw
        values["verif"] = verif_letters(values.get("verif"))
        # un état BGS mémorisé sous une écriture rangée (« Civil Liberty », « Terrorism ») revient à sa clé
        values["bgs_state"] = state_key(values.get("bgs_state"))
        try:
            return cls(**values)
        except TypeError:
            return cls()

    @property
    def is_default(self) -> bool:
        return self == CandidateFilter()


# Filtre initial de la fenêtre : 500 AL autour de la référence (ta demande du 15 septembre 2026). « Tout effacer » y
# revient ; les puces se comptent par différence avec lui, jamais avec CandidateFilter() (contrôle, contradiction 4).
UI_DEFAULT_FILTER = CandidateFilter(max_distance=500.0)

# Les trois étages des filtres de l'écran Destinations (proposition, section 4.4). Rapides : toujours visibles, leur
# valeur est dans leur contrôle, jamais répétée en puce. Avancés : le panneau repliable, par groupe, chacun en puce
# quand il s'écarte de UI_DEFAULT_FILTER.
QUICK_FIELDS = ("search", "max_distance", "status", "hide_excluded", "doing", "power", "power_not", "res", "pad_min")
ADVANCED_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("site", ("site", "hotspot", "overlap", "method")),
    ("sale", ("commodity", "price_min", "price_max", "demand_min", "max_age_hours", "bgs_state")),
    (
        "powerplay",
        ("state", "activity", "max_front", "max_population", "ssp_max", "bfp_max", "vulnerable", "carrier"),
    ),
    ("checks", ("verif",)),
)
ADVANCED_FIELDS = tuple(name for _group, names in ADVANCED_GROUPS for name in names)
GROUP_TITLES = {
    "site": N_("Site"),
    "sale": N_("Vente"),
    "powerplay": N_("Powerplay"),
    "checks": N_("Vérifications"),
}
# ce qui ne parle que de ce qui se vend : minage non pratiqué, ces filtres gardent leur valeur sans rien filtrer (la
# table ne se viderait sur un critère que plus aucun score n'alimente, relevé du 22/09/2026) et leurs champs se
# masquent (`shown_fields`) : tout le groupe Site, la marchandise, les prix et la demande du groupe Vente, le pad et la
# vulnérabilité au minage. L'âge des prix et l'état BGS n'en sont pas : ils filtrent toujours, et restent à l'écran.
MINING_FIELDS = frozenset(
    {"commodity", "site", "hotspot", "overlap", "vulnerable", "price_min", "price_max", "demand_min", "pad_min"}
    | {"method"}
)
FILTER_LABELS = {
    "search": N_("Chercher"),
    "max_distance": N_("Distance"),
    "status": N_("Statut"),
    "doing": N_("Activité en tête"),
    "power": N_("Puissance"),
    "res": N_("RES"),
    "pad_min": N_("Pad"),
    "site": N_("Anneau ou corps"),
    "hotspot": N_("Hotspot"),
    "overlap": N_("Hotspot + RES"),
    "method": N_("Méthode"),
    "commodity": N_("Marchandise"),
    "price_min": N_("Prix min"),
    "price_max": N_("Prix max"),
    "demand_min": N_("Demande min"),
    "max_age_hours": N_("Âge des prix max"),
    "bgs_state": N_("État BGS"),
    "state": N_("État PP"),
    "activity": N_("Effet"),
    "max_front": N_("Distance au front max"),
    "max_population": N_("Population max"),
    "ssp_max": N_("SSP max"),
    "bfp_max": N_("BFP max"),
    "vulnerable": N_("Vulnérable au minage"),
    "carrier": N_("Stronghold Carrier"),
    "verif": N_("Vérifications exigées"),
}
# les lettres de vérification en clair, sur leur bouton : la lettre, puis ce qu'elle vérifie
VERIF_NAMES = {
    "C": N_("Stronghold Carrier absent"),
    "R": N_("RES confirmé"),
    "T": N_("teneur mesurée"),
    "E": N_("emplacements vus"),
    "V": N_("vente mesurée"),
}
VERIF_HELP = {
    "C": N_("C : absence de Porte-vaisseaux de forteresse vérifiée par ton honk, ce cycle"),
    "R": N_("R : RES de l'anneau visé confirmé par ton drop de supercroisière ou ta note"),
    "T": N_("T : teneur mesurée par tes prospections sur l'anneau du site"),
    "E": N_("E : emplacements d'extraction planétaire vus par toi (signaux FSS) sur le corps retenu"),
    "V": N_("V : ventes de minerai de ce système payées en mérites dans tes journaux (mérites par tonne mesurés)"),
}
MINING_FILTERS_HIDDEN = N_("filtres de minage masqués (minage non pratiqué)")
# pied de table : le nombre de lignes affichées, et « Afficher plus » par paliers (ceux de l'ancien compteur « lignes »)
ROWS_DEFAULT, ROWS_STEP, ROWS_MIN, ROWS_MAX = 150, 50, 20, 5000
ROWS_JUMPS = (500, 1000, 5000)  # « Lignes ▾ » : d'un coup, sans cliquer dix fois sur « Afficher plus »
LIMIT_KEY = "candidates_limit"  # méta `ui:` : le nombre de lignes affichées
PAGE_SIZE_KEY = "candidates_page_size"
PAGE_SIZE_DEFAULT, PAGE_SIZE_MIN, PAGE_SIZE_MAX = 25, 20, 150
PAGE_SIZE_CHOICES = (25, 50, 100, 150)
PANEL_KEY = "candidates_filters_open"  # méta `ui:` : le panneau des filtres avancés, ouvert (« 1 ») ou fermé
# base presque vide : le même seuil que l'offre des données de départ au premier lancement
ALMOST_EMPTY_SYSTEMS = OFFER_MAX_SYSTEMS


def shown_fields(group: str, *, mining: bool) -> tuple[str, ...]:
    """Les champs d'un groupe du panneau avancé que l'écran montre, dans leur ordre : tous minage pratiqué, sinon ceux
    qui filtrent encore (hors `MINING_FIELDS`) ; un groupe sans champ montré se masque tout entier."""
    names = dict(ADVANCED_GROUPS).get(group, ())
    return tuple(name for name in names if mining or name not in MINING_FIELDS)


def effective_filter(spec: CandidateFilter, *, mining: bool) -> CandidateFilter:
    """Ce qui filtre vraiment : minage non pratiqué, les filtres du minage (`MINING_FIELDS`) gardent leur valeur dans
    l'écran mais ne filtrent plus (comme les filtres grisés d'avant)."""
    if mining:
        return spec
    default = CandidateFilter()
    return replace(spec, **{name: getattr(default, name) for name in MINING_FIELDS})


def limit_value(stored: str | None) -> int:
    """Le nombre de lignes mémorisé, borné ; illisible : la valeur par défaut."""
    try:
        value = int(str(stored or "").strip())
    except ValueError:
        return ROWS_DEFAULT
    return min(max(value, ROWS_MIN), ROWS_MAX)


def candidate_page_size(stored: str | None, legacy: str | None = None) -> int:
    """Use the explicit page size, or interpret the legacy value without writing it."""
    raw = stored if stored is not None else legacy
    if type(raw) is not str or not raw.strip().isascii() or not raw.strip().isdecimal():
        return PAGE_SIZE_DEFAULT
    try:
        value = int(raw.strip())
    except ValueError:
        return PAGE_SIZE_DEFAULT
    if value < PAGE_SIZE_MIN:
        return PAGE_SIZE_DEFAULT
    if stored is not None and value > PAGE_SIZE_MAX:
        return PAGE_SIZE_DEFAULT
    if stored is None and value == ROWS_DEFAULT:
        return PAGE_SIZE_DEFAULT
    return min(value, PAGE_SIZE_MAX)


def more_rows(limit: int) -> int:
    """« Afficher plus » : le palier suivant, comme la flèche de l'ancien compteur (pas de 50, jusqu'à 5 000)."""
    return min(int(limit) + ROWS_STEP, ROWS_MAX)


def fewer_rows(limit: int) -> int:
    return max(int(limit) - ROWS_STEP, ROWS_MIN)


def _count_text(singular: str, plural: str, count: int) -> str:
    """Un compte accordé, chaque forme traduite à part (le catalogue n'a pas de formes plurielles) : en français zéro
    prend le singulier (« 0 système connu »), en anglais le pluriel (« 0 known systems »). Les deux formes passent
    marquées par N_()."""
    one = count in (0, 1) if i18n_current() == SOURCE_LANGUAGE else count == 1
    return tr(singular if one else plural)


def decimal_text(value: float, digits: int) -> str:
    """Un nombre à virgule dans la langue de l'interface (« 1,5 » en français, « 1.5 » en anglais), sans « ,0 » : la
    forme des puces, et celle des champs de nombres du panneau avancé (`destinations_qt.DecimalBox`)."""
    text = f"{float(value):.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",") if i18n_current() == SOURCE_LANGUAGE else text


_decimal = decimal_text


def _filter_value(name: str, value: Any) -> str:
    """La valeur d'un filtre avancé telle que sa puce la dit."""
    if name in ("price_min", "price_max"):
        return tr("{0} cr").format(amount_text(float(value)))
    if name == "demand_min":
        return tr("{0} t").format(amount_text(float(value)))
    if name == "max_age_hours":
        return tr("{0} h").format(_decimal(float(value), 1))
    if name == "max_front":
        return tr("{0} AL").format(amount_text(float(value)))
    if name == "max_population":
        return tr("{0} M hab.").format(_decimal(float(value) / 1_000_000, 1))
    if name in ("ssp_max", "bfp_max"):
        return penalty_level(str(value))
    if name == "state":
        return terms.term("pp_state", str(value))
    if name == "activity":
        return effect_word(str(value))
    if name == "method":
        return method_name(str(value))
    if name == "bgs_state":
        return state_label(str(value), None)
    if name == "carrier":
        return tr(CARRIER_LABELS[value]) if value in CARRIER_LABELS else str(value)
    if name == "verif":
        return " ".join(verif_letters(str(value)))
    return str(value)


def filter_chips(spec: CandidateFilter, *, mining: bool) -> list[dict[str, Any]]:
    """Les puces des filtres avancés posés : une par filtre qui s'écarte de UI_DEFAULT_FILTER et filtre vraiment (minage
    non pratiqué, ceux du minage n'en font pas : ils ne filtrent pas, `hidden_mining_filters` les dit). Chacune :
    `text` (« libellé : valeur »), `field` (ce que son ✕ remet par défaut), `tip`. « Tout effacer » n'en laisse
    aucune ; les filtres rapides n'en ont pas, leur valeur est dans leur contrôle (contradiction 4 du contrôle)."""
    chips: list[dict[str, Any]] = []
    for name in ADVANCED_FIELDS:
        value = getattr(spec, name)
        if value == getattr(UI_DEFAULT_FILTER, name) or (not mining and name in MINING_FIELDS):
            continue
        label = tr(FILTER_LABELS[name])
        if isinstance(value, bool):
            text = label
        elif isinstance(value, str) and not value.strip():
            continue
        else:
            text = tr("{0} : {1}").format(label, _filter_value(name, value))
        chips.append({"text": text, "field": name, "tip": tr("Retirer ce filtre : {0}").format(text)})
    return chips


def hidden_mining_filters(spec: CandidateFilter, *, mining: bool) -> list[str]:
    """Minage non pratiqué : les filtres du minage qui gardent une valeur sans filtrer (ils reviennent tels quels quand
    tu recoches le minage), en « libellé : valeur »."""
    if mining:
        return []
    kept = []
    for name in (*ADVANCED_FIELDS, "pad_min"):
        value = getattr(spec, name)
        if name not in MINING_FIELDS or value == getattr(UI_DEFAULT_FILTER, name):
            continue
        if isinstance(value, str) and not value.strip():
            continue
        label = tr(FILTER_LABELS[name])
        kept.append(label if isinstance(value, bool) else tr("{0} : {1}").format(label, _filter_value(name, value)))
    return kept


# le libellé du multiplicateur de référence tel que `score.max_system_factor` le range (`candidates.RATE_LABEL_TAIL`)
_RATE_LABEL_TAIL = RATE_LABEL_TAIL
_RATE_NO_TARGET = "puissance non vulnérable"


def _factor_text(value: float) -> str:
    """« ×1,50 » : un multiplicateur à deux décimales, la virgule du français, le point de l'anglais."""
    text = f"×{float(value):.2f}"
    return text.replace(".", ",") if i18n_current() == SOURCE_LANGUAGE else text


def rate_reference_line(c: Mapping[str, Any]) -> str | None:
    """Le multiplicateur de référence au pied de la table, dans la langue de l'interface : « au mieux ×1,50 : Zemina
    Torval en SSP et BFP Standard (×1,83 dans la ⌖ cible Powerplay de ta puissance) »
    (`candidates.rate_reference_text`, la forme de la fiche et des
    infobulles, reste en français)."""
    best = c.get("system_factor_max")
    if best is None:
        return None
    label = str(c.get("system_factor_max_label") or "")
    reference = (c.get("evidence") or {}).get("rate_reference")
    if isinstance(reference, Mapping) and isinstance(reference.get("targets"), list):
        targets = ", ".join(str(name) for name in reference["targets"]) or tr("puissance non vulnérable")
        where = tr("{0} en SSP et BFP {1}").format(targets, penalty_level(str(reference.get("ssp") or "standard")))
    elif label.endswith(_RATE_LABEL_TAIL):
        targets = label[: -len(_RATE_LABEL_TAIL)]
        targets = tr("puissance non vulnérable") if targets == _RATE_NO_TARGET else targets
        where = tr("{0} en SSP et BFP {1}").format(targets, penalty_level("standard"))
    else:
        where = label or "?"
    text = tr("au mieux {0} : {1}").format(_factor_text(float(best)), where)
    focused = c.get("system_factor_max_focused")
    if focused is not None and float(focused) > float(best):
        text += " " + tr("({0} dans la ⌖ cible Powerplay de ta puissance)").format(_factor_text(float(focused)))
    return text


def rows_footer(shown: int, filtered: int, total: int) -> str:
    """Le pied de table : « 150 affichées sur 819 · 12 671 au total »."""
    return _count_text(N_("{0} affichée sur {1}"), N_("{0} affichées sur {1}"), shown).format(
        amount_text(float(shown)), amount_text(float(filtered))
    ) + tr(" · {0} au total").format(amount_text(float(total)))


def candidate_page_footer(offset: int, shown: int, filtered: int, total: int) -> str:
    """Describe the admitted page and the independently counted totals."""
    if not shown:
        return rows_footer(0, filtered, total)
    return tr("{0}–{1} sur {2} · {3} au total").format(
        integer_text(offset + 1), integer_text(offset + shown), integer_text(filtered), integer_text(total)
    )


def lead_activity_items(stats: Mapping[str, Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Le menu « Activité en tête » : chaque activité chiffrée par le dernier classement, la plus payante d'abord, avec
    sa médiane et son nombre de systèmes (la table « Ce que chaque activité rapporte » de l'écran Règles), puis dans
    combien de systèmes non écartés elle est en tête (`lead`). En tête seulement dans des systèmes écartés (`rows`,
    toutes les lignes) : elle se choisit, avec le statut « tous » ; en tête nulle part : elle ne se choisit pas."""
    items = []
    for key, data in (stats or {}).items():
        name = activity_short(str(key))
        median, count, lead = data.get("median"), int(data.get("count") or 0), int(data.get("lead") or 0)
        rows = max(int(data.get("rows") or 0), lead)
        parts = [name]
        if median is not None:
            parts.append(tr("médiane {0} mérites/h").format(amount_text(float(median))))
        if count:
            parts.append(_count_text(N_("{0} système"), N_("{0} systèmes"), count).format(amount_text(float(count))))
        if lead:
            parts.append(tr("en tête dans {0}").format(amount_text(float(lead))))
        elif rows:
            parts.append(tr("en tête seulement dans des systèmes écartés"))
        else:
            parts.append(tr("en tête nulle part"))
        items.append({"key": key, "name": name, "text": " · ".join(parts), "enabled": rows > 0, "median": median})
    items.sort(key=lambda item: (item["median"] is None, -(item["median"] or 0.0), item["name"]))
    return items


def job_retry_text(job: Mapping[str, Any], jobs_enabled: bool) -> str:
    """Describe the next attempt using the scheduler facts shared by both displays."""
    if job.get("inputs_blocked"):
        return tr("Le calcul pourra être relancé après une modification des données ou des réglages.")
    if job.get("running"):
        return tr("Nouvel essai en cours.")
    due = job.get("due_in_seconds")
    if job.get("name") == "candidates" and (due is None or not jobs_enabled or job.get("enabled") is False):
        return tr("Aucun nouvel essai automatique n'est actuellement prévu.")
    if due is None or not jobs_enabled:
        return tr("Il reprendra à la prochaine demande.")
    if due <= 0:
        return tr("Nouvel essai imminent.")
    return tr("Nouvel essai dans {0}.").format(job_wait(due))


def ranking_progress(job: Mapping[str, Any], *, jobs: bool, running: bool, first_ranking: bool = False) -> str | None:
    """Describe a queued task or a scheduled first run. A later periodic check leaves a usable ranking idle."""
    if job.get("running", running):
        return "computing"
    if not jobs or not job.get("available") or job.get("inputs_blocked"):
        return None
    if job.get("requested") is not None or (first_ranking and job.get("due_at") and job.get("last_status") != "erreur"):
        return "scheduled"
    return None


def ranking_progress_title(progress: str) -> str:
    return tr("Recalcul en cours") if progress == "computing" else tr("Recalcul prévu")


RANKING_AUTOMATIC_DETAIL = N_("Le nouveau classement s’affichera automatiquement à la fin du calcul.")


def destinations_empty(
    *,
    run: Mapping[str, Any] | None,
    filtered: int,
    total: int,
    known_systems: int | None,
    running: bool,
    jobs: bool,
    ranking_state: str | None = None,
    ranking_head_presence: str | None = None,
    job_state: Mapping[str, Any] | None = None,
    read_error: bool = False,
) -> dict[str, Any] | None:
    """Explain an empty destination view from its ranking, filters and actual job state."""
    if ranking_state == "unavailable" and (ranking_head_presence != "absent" or read_error):
        job = job_state or {}
        progress = ranking_progress(job, jobs=jobs, running=running)
        if not read_error:
            if progress and (progress == "computing" or job.get("last_status") != "erreur"):
                return {
                    "kind": progress,
                    "title": ranking_progress_title(progress),
                    "lines": [tr(RANKING_AUTOMATIC_DETAIL)],
                    "action": None,
                }
            if job.get("last_status") == "erreur" or job.get("inputs_blocked"):
                return {
                    "kind": "calculation_failed",
                    "title": tr("Le recalcul du classement a échoué"),
                    "lines": [job_retry_text(job, jobs)],
                    "action": None,
                }
        return {
            "kind": "ranking_unavailable",
            "title": tr("Classement indisponible"),
            "lines": [
                tr("Emerit n’a pas pu lire les destinations enregistrées.")
                if read_error
                else tr("Le classement ne peut pas être utilisé avec les données et réglages actuels.")
            ],
            "action": None,
        }
    if filtered > 0:
        return None
    almost_empty = known_systems is not None and known_systems < ALMOST_EMPTY_SYSTEMS
    small_base = None
    if almost_empty and (run is None or total == 0):
        small_base = {
            "kind": "almost_empty",
            "title": tr("Emerit ne connaît encore presque aucun système"),
            "lines": [
                _count_text(
                    N_(
                        "{0} système connu : le classement se remplit à mesure que les données arrivent (tes journaux,"
                        " EDDN) ou avec les données de départ."
                    ),
                    N_(
                        "{0} systèmes connus : le classement se remplit à mesure que les données arrivent (tes"
                        " journaux, EDDN) ou avec les données de départ."
                    ),
                    int(known_systems or 0),
                ).format(amount_text(float(known_systems or 0))),
            ],
            "action": "settings",
        }
    if run is None:
        job = job_state or {}
        failed = job.get("last_status") == "erreur"
        if job.get("running", running):
            kind, title = "computing", tr("Premier classement en calcul…")
            detail = (
                tr("Nouvel essai en cours.") if failed else tr("Les destinations s’afficheront à la fin du calcul.")
            )
        elif failed or job.get("inputs_blocked"):
            kind, title = "calculation_failed", tr("Le premier classement a échoué")
            detail = job_retry_text(job, jobs)
        elif jobs and job.get("available") and job.get("last_status") == "roles_pending":
            kind, title = "waiting", tr("En attente des paramètres des vaisseaux")
            detail = tr("Le classement pourra commencer quand les paramètres des vaisseaux seront prêts.")
        elif jobs and job.get("available") and (job.get("due_at") or job.get("requested") is not None):
            kind, title = "scheduled", tr("Premier classement en attente")
            detail = tr("Le calcul est prévu. Les destinations s’afficheront quand il sera terminé.")
        elif small_base:
            if not jobs:
                small_base["lines"].append(tr(JOBS_OFF_TEXT))
            return small_base
        else:
            kind, title = "no_run", tr("Aucun classement calculé")
            detail = (
                tr(JOBS_OFF_TEXT)
                if not jobs
                else tr("Aucun calcul global n’est programmé. L’écran Collecte indique l’état des tâches.")
            )
        return {
            "kind": kind,
            "title": title,
            "lines": [detail, *(small_base["lines"] if small_base else [])],
            "action": "settings" if small_base else None,
        }
    if small_base:
        return small_base
    if total == 0:
        return {
            "kind": "no_result",
            "title": tr("Le dernier classement n'a retenu aucun système"),
            "lines": [tr("Vérifie ce que tu évalues (« Modifier ▾ »), puis demande un nouveau calcul si nécessaire.")],
            "action": None,
        }
    return {
        "kind": "no_result",
        "title": tr("Aucun système ne passe ces filtres"),
        "lines": [
            _count_text(
                N_("{0} destination classée : élargis la distance ou retire un filtre."),
                N_("{0} destinations classées : élargis la distance ou retire un filtre."),
                total,
            ).format(amount_text(float(total)))
        ],
        "action": "clear",
    }


def status_filter_items() -> list[tuple[str, str]]:
    """Libellés et valeurs de la liste « Statut » : les systèmes non écartés, chaque statut par son mot, tous."""
    return [
        (tr("non écartés"), NOT_EXCLUDED),
        *((status_label(key), key) for key in STATUS_ORDER),
        (tr("tous"), ALL_STATUSES),
    ]


def status_filter_value(spec: CandidateFilter) -> str:
    """Valeur de la liste « Statut » qui correspond à un filtre."""
    return spec.status or (NOT_EXCLUDED if spec.hide_excluded else ALL_STATUSES)


def _contains(needle: str, *texts: Any) -> bool:
    """Le texte cherché est-il dans l'un des textes, accents et casse pliés (`terms.fold`) ?"""
    folded = terms.fold(needle)
    return not folded or any(folded in terms.fold(t) for t in texts if t)


def _site_matches(row: Mapping[str, Any], text: str, ring_classes: set[str], body_classes: set[str]) -> bool:
    """La recherche « site » : une classe d'anneau ou de corps par sa clé (les deux clients), ou le nom d'un anneau ou
    d'un corps, plié ; jamais la prose, où « RES [Riche] » ressemble à la classe « riche ». Un classement d'avant, sans
    ces noms, se compare par sa prose rangée."""
    if ring_classes & set(row.get("ring_classes") or []) or body_classes & set(row.get("body_classes") or []):
        return True
    names = row.get("site_names")
    if names is None:
        return _contains(text, row.get("site_label"), row.get("site_summary"), row.get("planetary_summary"))
    return any(_contains(text, name) for name in names if name)


def _penalty_rank(level: str | None) -> int | None:
    return PENALTY_LEVELS.index(level) if level in PENALTY_LEVELS else None


def filter_candidates(
    rows: list[dict[str, Any]],
    *,
    status: str | None = None,
    commodity: str | None = None,
    max_distance: float | None = None,
    hide_excluded: bool = True,
    spec: CandidateFilter | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Lignes qui passent les filtres ; `spec` remplace les arguments simples quand il est donné.

    Référence en Python des mêmes prédicats que `views.candidates_page` applique en SQL.
    """
    f = spec or CandidateFilter(
        status=status, commodity=commodity or "", max_distance=max_distance, hide_excluded=hide_excluded
    )
    moment = now or datetime.now(UTC)
    # la recherche porte sur les deux clients, les formes courtes et les alias, quel que soit le réglage
    commodities = terms.match("commodity", f.commodity) if f.commodity else set()
    hotspots = terms.match("commodity", f.hotspot) if f.hotspot else set()
    ring_classes = terms.match("ring_class", f.site) if f.site else set()
    body_classes = terms.match("body_class", f.site) if f.site else set()
    result = []
    for row in rows:
        if f.status and row.get("status") != f.status:
            continue
        if not f.status and f.hide_excluded and row.get("status") == "exclu":
            continue
        if f.commodity:
            names = [
                row.get("best_commodity") or "",
                *(o.get("commodity") or "" for o in row.get("alternatives") or []),
            ]
            if not any(name in commodities or _contains(f.commodity, name) for name in names if name):
                continue
        if f.max_distance and row.get("distance_ly") is not None and float(row["distance_ly"]) > f.max_distance:
            continue
        if f.power and (row.get("controlling_power") or "").lower() != f.power.lower():
            continue
        if f.power_not and (row.get("controlling_power") or "").lower() == f.power_not.lower():
            continue
        if f.state and (row.get("powerplay_state") or "").lower() != f.state.lower():
            continue
        if f.res == "any" and not row.get("res_level"):
            continue
        if f.res and f.res != "any" and row.get("res_level") != f.res:
            continue
        if f.site and not _site_matches(row, f.site, ring_classes, body_classes):
            continue
        if f.hotspot and not any(
            s.get("commodity") in hotspots or _contains(f.hotspot, s.get("commodity")) for s in _hotspot_list(row)
        ):
            continue
        if f.overlap and not _overlaps(row):
            continue
        if f.vulnerable and not float(row.get("vulnerability") or 1.0) > 1.0:
            continue
        price = row.get("best_sell_price")
        if f.price_min is not None and (price is None or price < f.price_min):
            continue
        if f.price_max is not None and (price is None or price > f.price_max):
            continue
        if f.demand_min is not None and (row.get("best_demand") is None or row["best_demand"] < f.demand_min):
            continue
        if f.pad_min:
            pad = row.get("best_station_pad")
            if pad not in PAD_RANK or PAD_RANK[pad] < PAD_RANK.get(f.pad_min, 0):
                continue
        carrier = str(row.get("carrier_status") or "inconnu")
        if f.carrier == "non présent" and carrier == "présent":
            continue
        if f.carrier and f.carrier != "non présent" and carrier != f.carrier:
            continue
        if f.method and row.get("best_method") != f.method:
            continue
        if f.verif:  # seulement les lettres de la colonne, comme la requête
            flags = verification_flags(row)
            if any(letter not in flags for letter in verif_letters(f.verif)):
                continue
        if f.max_age_hours is not None:
            age = age_hours(moment, row.get("best_price_observed_at"))
            if age is None or age > f.max_age_hours:
                continue
        if f.activity and row.get("pp_activity") != f.activity:
            continue
        front = row.get("frontline_distance_ly")
        if f.max_front is not None and front is not None and float(front) > f.max_front:
            continue
        population = row.get("population")
        if f.max_population is not None and population is not None and int(population) > f.max_population:
            continue
        # hors sape, SSP et BFP sont sans objet : leurs filtres ignorent la ligne, comme ceux du minage décoché
        ssp_rank, bfp_rank = _penalty_rank(row.get("ssp")), _penalty_rank(row.get("bfp"))
        counted = penalties_apply(row)
        if counted and f.ssp_max and ssp_rank is not None and ssp_rank > (_penalty_rank(f.ssp_max) or 0):
            continue
        if counted and f.bfp_max and bfp_rank is not None and bfp_rank > (_penalty_rank(f.bfp_max) or 0):
            continue
        if f.bgs_state:
            # par clé : toutes les écritures rangées d'un état (« Civil Liberty », « CivilLiberty ») se valent
            wanted = state_key(f.bgs_state)
            states = {state_key(s) for s in (row.get("faction_states") or [])}
            states.update(state_key(s) for s in (row.get("faction_state"), row.get("station_state")) if s)
            if wanted not in states:
                continue
        if f.search.strip():
            # un nom de système ou de station contenu dans le nom : le système, la station retenue et les autres
            # stations d'achat évaluées ; la casse pliée comme en base (`casefold`, toutes les écritures)
            stations = [row.get("best_station"), *(o.get("station") for o in row.get("alternatives") or [])]
            needle = f.search.strip().casefold()
            if not any(needle in str(text).casefold() for text in (row.get("system_name"), *stations) if text):
                continue
        if f.doing and row.get("best_activity") != f.doing:
            continue
        result.append(row)
    return result


def filter_choices(rows: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Valeurs présentes dans la table pour les listes déroulantes : puissances, états, méthodes, activités."""
    powers = sorted({str(r["controlling_power"]) for r in rows if r.get("controlling_power")})
    states = sorted({str(r["powerplay_state"]) for r in rows if r.get("powerplay_state")})
    methods = [m for m in METHOD_LABELS if any(r.get("best_method") == m for r in rows)]
    activities = [a for a in ACTIVITY_CHOICES if any(r.get("pp_activity") == a for r in rows)]
    bgs = sorted({str(s) for r in rows for s in (r.get("faction_state"), r.get("station_state")) if s})
    doing = sorted({str(r["best_activity"]) for r in rows if r.get("best_activity")})
    return {"power": powers, "state": states, "method": methods, "activity": activities, "bgs": bgs, "doing": doing}


# --- tri --------------------------------------------------------------------------------------------------------

SortSpec = tuple[tuple[str, bool], ...]
DEFAULT_SORT: SortSpec = (("status", False), ("rank", False))
SORTABLE_KEYS = frozenset(key for key in COLUMN_KEYS if key != "copy")
# premier clic : sens le plus utile (les grandes valeurs d'abord pour prix, part, demande, score, RES, pad, vérif)
DESCENDING_FIRST = frozenset(
    {"price", "share", "demand", "observed", "score", "verif", "res", "pad", "hotspots", "overlap", "rate", "per_ton"}
)
SORT_COLORS = ("#3b78c2", "#2f9e5b", "#c99a1e")  # niveaux 1, 2, 3 (les suivants reprennent le dernier)
_SUPERSCRIPTS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
CARRIER_ORDER = {"absent": 0, "sans objet": 1, "inconnu": 2, "présent": 3}


def sort_value(key: str, row: dict[str, Any]) -> Any:
    """Valeur typée d'une colonne pour le tri ; None = valeur absente (toujours en fin de liste).

    Référence en Python des expressions que `views.candidates_page` applique en SQL.
    """
    if key == "rank":
        return int(row.get("rank") or 0)
    if key == "score":
        return None if row.get("merits_per_hour_est") is None else float(row["merits_per_hour_est"])
    if key == "system":
        return str(row.get("system_name") or "").lower()
    if key == "ship":
        return (row.get("evidence") or {}).get("best_ship_sort") or None
    if key == "distance":
        return None if row.get("distance_ly") is None else float(row["distance_ly"])
    if key == "front":
        return None if row.get("frontline_distance_ly") is None else float(row["frontline_distance_ly"])
    if key == "power":
        return (str(row.get("controlling_power")).lower()) if row.get("controlling_power") else None
    if key == "state":
        return (str(row.get("powerplay_state")).lower()) if row.get("powerplay_state") else None
    if key == "activity":
        return str(row["pp_activity"]) if row.get("pp_activity") else None
    if key == "rate":
        return None if row.get("system_factor") is None else float(row["system_factor"])
    if key == "doing":
        return str(row.get("best_activity") or "") or None
    if key == "per_ton":
        return None if row.get("best_merits_per_ton") is None else float(row["best_merits_per_ton"])
    if key == "bgs":
        state = row.get("station_state") or row.get("faction_state")
        return str(state).lower() if state else None
    if key == "res":
        return RES_RANK.get(row.get("res_level") or "") if row.get("res_level") else None
    if key == "site":
        if row.get("site_kind") == "body":
            return str(row.get("site_label") or "").lower() or None
        classes = row.get("ring_classes") or []
        return json.dumps(classes, separators=(",", ":")).lower() if classes else None
    if key == "hotspots":
        prices = [float(s["price"]) for s in _hotspot_list(row) if s.get("price")]
        return max(prices) if prices else None
    if key == "overlap":
        prices = [float(o["price"]) for o in _overlaps(row) if o.get("price")]
        return max(prices) if prices else None
    if key == "station":
        return str(row["best_station"]).lower() if row.get("best_station") else None
    if key == "pad":
        return PAD_RANK.get(str(row.get("best_station_pad") or ""))
    if key == "commodity":
        return terms.fold(commodity_name(row["best_commodity"], short=True)) if row.get("best_commodity") else None
    if key == "price":
        return None if row.get("best_sell_price") is None else int(row["best_sell_price"])
    if key == "share":
        if row.get("best_share") is not None:
            return float(row["best_share"])
        return None if row.get("best_prior") is None else float(row["best_prior"])
    if key == "demand":
        return None if row.get("best_demand") is None else int(row["best_demand"])
    if key == "observed":
        return str(row["best_price_observed_at"]) if row.get("best_price_observed_at") else None
    if key == "penalties":
        ssp, bfp = _penalty_rank(row.get("ssp")), _penalty_rank(row.get("bfp"))
        return None if ssp is None or bfp is None or not penalties_apply(row) else ssp + bfp
    if key == "population":
        return None if row.get("population") is None else int(row["population"])
    if key == "carrier":
        return CARRIER_ORDER.get(str(row.get("carrier_status") or ""))
    if key == "verif":
        return sum(1 for letter in verification_flags(row) if letter.isalpha())
    if key == "status":
        return STATUS_ORDER.index(row["status"]) if row.get("status") in STATUS_ORDER else len(STATUS_ORDER)
    if key == "notes":
        text = " ; ".join([*(row.get("checklist") or []), *(row.get("reasons") or [])])
        return text.lower() or None
    return None


def sort_rows(rows: list[dict[str, Any]], spec: SortSpec = DEFAULT_SORT) -> list[dict[str, Any]]:
    """Tri stable multi-clés : la première clé domine, les suivantes départagent ; valeurs absentes en fin."""
    ordered = list(rows)
    for key, descending in reversed(spec or DEFAULT_SORT):
        if key not in SORTABLE_KEYS:
            continue
        keyed = [(sort_value(key, row), row) for row in ordered]
        with_value = [(value, row) for value, row in keyed if value is not None]
        with_value.sort(key=lambda pair: pair[0], reverse=descending)
        ordered = [row for _value, row in with_value] + [row for value, row in keyed if value is None]
    return ordered


def sort_candidates(rows: list[dict[str, Any]], spec: SortSpec = DEFAULT_SORT) -> list[dict[str, Any]]:
    return sort_rows(rows, spec)


def toggle_sort(spec: SortSpec, key: str, *, extend: bool = False, remove: bool = False) -> SortSpec:
    """Clic sur un en-tête : tri simple (re-clic : inverse) ; Maj : ajoute un niveau ; Ctrl : retire la colonne."""
    if key not in SORTABLE_KEYS:
        return spec
    if remove:
        return tuple(entry for entry in spec if entry[0] != key) or DEFAULT_SORT
    default_direction = key in DESCENDING_FIRST
    if extend:
        if any(entry[0] == key for entry in spec):
            return tuple((k, not d) if k == key else (k, d) for k, d in spec)
        return (*spec, (key, default_direction))
    if len(spec) == 1 and spec[0][0] == key:
        return ((key, not spec[0][1]),)
    return ((key, default_direction),)


def sort_levels(spec: SortSpec) -> dict[int, int]:
    """Index de colonne -> niveau de tri (1 = clé principale)."""
    return {COLUMN_INDEX[key]: level for level, (key, _d) in enumerate(spec, start=1) if key in COLUMN_INDEX}


def sort_color(level: int) -> str:
    return SORT_COLORS[min(level, len(SORT_COLORS)) - 1]


def sort_label(spec: SortSpec) -> str:
    parts = []
    for key, descending in spec:
        title = tr(CANDIDATE_COLUMNS[COLUMN_INDEX[key]]) if key in COLUMN_INDEX else key
        parts.append(f"{title} {'▼' if descending else '▲'}")
    return " › ".join(parts)


def sort_hint(spec: SortSpec, rows: list[dict[str, Any]]) -> str | None:
    """Le niveau 2 ne fait que départager les égalités du niveau 1 : quand les lignes affichées n'en ont aucune
    (Mérites/h, presque toujours), il ne change rien. Le dire évite de croire le tri cassé (18/09/2026 : Taux en
    niveau 2 sous Mérites/h, « la colonne se met en vert mais les lignes ne se trient pas »)."""
    if len(spec) < 2 or len(rows) < 2:
        return None
    # l'ordre avec et sans le niveau 2, départagé par le rang comme en base : les lignes qu'il déplace vraiment
    # (des systèmes à égalité de mérites ont presque toujours le même taux, le compte des égalités ne suffit pas)
    base = sort_rows(rows, (spec[0], ("rank", False)))
    finer = sort_rows(rows, (spec[0], spec[1], ("rank", False)))
    moved = sum(1 for x, y in zip(base, finer, strict=True) if x is not y)
    if moved * 10 > len(rows):
        return None  # plus d'une ligne sur dix déplacée : le niveau 2 se voit
    a, b = (
        tr(CANDIDATE_COLUMNS[COLUMN_INDEX[key]]) if key in COLUMN_INDEX else key for key in (spec[0][0], spec[1][0])
    )
    effect = (
        tr("ici il ne change rien")
        if not moved
        else tr("ici il ne déplace que {0} lignes sur {1}").format(moved, len(rows))
    )
    return tr(
        "Le niveau 2 (« {b} ») ne départage que les égalités de « {a} » : {effect}. Pour trier d'abord par « {b} » :"
        " clic sur « {b} », puis Maj+clic sur « {a} »."
    ).format(a=a, b=b, effect=effect)


def header_labels(spec: SortSpec) -> list[str]:
    """Titres de colonnes avec la flèche du sens et, à plusieurs niveaux, le numéro du niveau en exposant."""
    levels = {key: level for level, (key, _d) in enumerate(spec, start=1)}
    directions = dict(spec)
    labels = []
    for key, title in zip(COLUMN_KEYS, CANDIDATE_COLUMNS, strict=True):
        title = tr(title) if title else title  # dans la langue de l'interface, comme les puces du tri
        if key in levels:
            arrow = "▼" if directions[key] else "▲"
            number = "".join(_SUPERSCRIPTS[int(ch)] for ch in str(levels[key])) if len(spec) > 1 else ""
            labels.append(f"{title} {arrow}{number}")
        else:
            labels.append(title)
    return labels


def encode_sort(spec: SortSpec) -> str:
    return ",".join(f"{key}:{'desc' if descending else 'asc'}" for key, descending in spec)


def parse_sort(text: str | None) -> SortSpec:
    """Chaîne mémorisée -> tri ; toute clé inconnue rend le tri par défaut."""
    if not text:
        return DEFAULT_SORT
    spec: list[tuple[str, bool]] = []
    for part in text.split(","):
        key, _sep, direction = part.strip().partition(":")
        if key not in SORTABLE_KEYS or direction not in ("asc", "desc", ""):
            return DEFAULT_SORT
        spec.append((key, direction == "desc"))
    return tuple(spec) or DEFAULT_SORT


def _ticked(candidate: Mapping[str, Any], activities: Sequence[str] | frozenset[str] | None) -> frozenset[str]:
    """Les activités cochées : celles de la fenêtre si elles sont données, sinon celles de l'évaluation ; vide pour
    une ligne d'avant les cases, où tout compte."""
    if activities is not None:
        return frozenset(activities)
    return frozenset(str(key) for key in candidate.get("chosen_activities") or [])


def _site_rings(candidate: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Include rings identified by extraction drops, site notes and community lists even before the body catalogue
    records them.
    """
    return [
        site
        for site in (candidate.get("evidence") or {}).get("sites") or []
        if site.get("ring") and not is_belt(str(site.get("ring")))
    ]


def rings_known(candidate: Mapping[str, Any]) -> bool:
    """Au moins un anneau connu dans le système (pas une ceinture d'étoile) : du catalogue, ou désigné par un site."""
    evidence = candidate.get("evidence") or {}
    return any(r.get("kind") == "ring" for r in evidence.get("rings") or []) or bool(_site_rings(candidate))


def site_known(candidate: Mapping[str, Any]) -> bool:
    """Read a known local site or the retained planetary acquisition support."""
    if rings_known(candidate) or int(candidate.get("landable_bodies") or 0) > 0:
        return True
    if (
        exclusion_reason(candidate)
        or candidate.get("pp_activity") != "acquisition"
        or candidate.get("best_method") != "planetary"
        or candidate.get("site_kind") != "body"
        or "planetary" not in (candidate.get("mining_methods") or ())
    ):
        return False
    evidence = candidate.get("evidence") or {}
    source = evidence.get("acquisition_source")
    if not isinstance(source, Mapping):
        return False
    address = _ground_access_address(source.get("address"))
    target = _ground_access_address(candidate.get("system_address"))
    if address is None or target is None or address == target or not _ground_access_name(source.get("name")):
        return False
    body = ground_task_body(candidate)
    if not isinstance(body, Mapping) or not _ground_access_name(body.get("name")):
        return False
    body_id = body.get("body_id")
    if isinstance(body_id, bool) or not isinstance(body_id, int) or body_id < 0:
        return False
    if not any(body == known for known in evidence.get("bodies") or [] if isinstance(known, Mapping)):
        return False
    commodity, station = candidate.get("best_commodity"), candidate.get("best_station")
    if not commodity or not station:
        return False
    return any(
        isinstance(option, Mapping)
        and option.get("usable") is True
        and option.get("commodity") == commodity
        and option.get("station") == station
        and option.get("method") == "planetary"
        and option.get("body") == body
        for option in evidence.get("alternatives") or []
    )


def carrier_check_useful(candidate: Mapping[str, Any], rules: GameRules) -> bool:
    """La vérification d'absence du carrier forteresse sert-elle ici ? Ce que l'évaluation a jugé d'après la règle
    `[stronghold_carrier]` du fichier : un carrier hostile n'annule que la déstabilisation (`exclude_when_present`), il
    ne se déploie que dans un Stronghold (`only_in_stronghold`), et le tien ne gêne pas ton renforcement ; l'évaluation
    dit alors « sans objet ». Il reste à vérifier quand elle le dit « inconnu » : un Stronghold hostile que tu
    déstabilises, sans passage vérifié ce cycle. Rien pour un système écarté."""
    return (
        bool(candidate)
        and rules.exclude_stronghold_carrier
        and candidate.get("carrier_status") == "inconnu"
        and not exclusion_reason(candidate)
    )


def _live_prospect_detail(
    session: Mapping[str, Any],
    candidate: Mapping[str, Any],
    minimum: int,
    *,
    live_address: Any = None,
    lang: Lang | None,
    terms_code: str | None,
) -> tuple[str, bool]:
    """Describe live event observations without interpreting legacy mentions as events."""

    def translate(text: str) -> str:
        return _ui_literal(lang, text)

    def plural(singular: str, multiple: str, count: int) -> str:
        if lang is not None:
            return lang.ntr(singular, multiple, count)
        return singular if count <= 1 else multiple

    count = session.get("prospected")
    if type(count) is not int or count < 0:
        return translate(N_("nombre de prospections inconnu")), False
    headline = plural(*Nn_("{0} prospection reçue", "{0} prospections reçues"), count).format(count)
    packet = session.get("prospect_events")
    if not isinstance(packet, Mapping):
        return headline + translate(N_(" · détails de prospection indisponibles")), False
    records = packet.get("materials")
    unknown = packet.get("unattributable_events")
    if (
        packet.get("source") != "live"
        or packet.get("aligned") is not True
        or type(packet.get("events")) is not int
        or packet["events"] != count
        or type(unknown) is not int
        or not 0 <= unknown <= count
        or not isinstance(records, Mapping)
    ):
        return headline + translate(N_(" · détails de prospection indisponibles")), False

    def valid(row: Any) -> bool:
        if not isinstance(row, Mapping):
            return False
        known, positive, uncertain, cores = (
            row.get(key) for key in ("known_events", "positive_events", "unknown_named_events", "cores")
        )
        if not all(type(value) is int for value in (known, positive, uncertain, cores)):
            return False
        if not (0 <= positive <= known <= count and 0 <= uncertain <= count - known and 0 <= cores <= count):
            return False
        mean = row.get("mean_known")
        if mean is not None and (
            isinstance(mean, bool)
            or not isinstance(mean, (int, float))
            or not 0 <= mean <= 100
            or not math.isfinite(mean)
        ):
            return False
        if known == 0 and mean is not None:
            return False
        if mean is not None and ((mean == 0 and positive > 0) or (mean > 0 and positive == 0)):
            return False
        fraction = row.get("mass_fraction")
        if fraction is not None and (
            isinstance(fraction, bool)
            or not isinstance(fraction, (int, float))
            or not 0 <= fraction <= 1
            or not math.isfinite(fraction)
        ):
            return False
        if fraction is not None and ((fraction == 0 and positive > 0) or (fraction > 0 and positive == 0)):
            return False
        presence = row.get("presence")
        if presence is not None and (
            isinstance(presence, bool)
            or not isinstance(presence, (int, float))
            or not 0 <= presence <= 1
            or not math.isfinite(presence)
        ):
            return False
        if presence is not None and ((presence == 0 and positive > 0) or (presence > 0 and positive == 0)):
            return False
        if (fraction is not None or presence is not None) and (known != count or uncertain or unknown):
            return False
        return True

    if any(not isinstance(name, str) or not name or not valid(row) for name, row in records.items()):
        return headline + translate(N_(" · détails de prospection indisponibles")), False

    top = sorted(records.items(), key=lambda pair: (-pair[1]["known_events"], pair[0]))[:5]
    details = []
    for name, row in top:
        known, mean = row["known_events"], row.get("mean_known")
        material = commodity_name(name) if lang is None else commodity_name(name, terms_code=terms_code)
        if known and mean is not None:
            if 0 < mean < 0.1:
                amount = translate(N_("< 0,1 %"))
            else:
                number = f"{mean:.1f}".replace(".", ",") if lang is None else lang.decimal(float(mean), 1)
                amount = translate(N_("{0} %")).format(number)
            item = plural(
                *Nn_(
                    "{0} : {1} proportion exploitable, moyenne {2}", "{0} : {1} proportions exploitables, moyenne {2}"
                ),
                known,
            ).format(material, known, amount)
        else:
            item = translate(N_("{0} : proportion inconnue")).format(material)
        cores = row["cores"]
        if cores:
            item += translate(N_(" · ")) + plural(
                *Nn_("{0} signalement de cœur à confirmer", "{0} signalements de cœur à confirmer"), cores
            ).format(cores)
        if known < count or row["unknown_named_events"] or unknown:
            item += translate(N_(" · relevés partiels"))
        elif row.get("mass_fraction") is None:
            item += translate(N_(" · estimation indisponible"))
        details.append(item)
    if not details:
        details.append(translate(N_("aucune proportion exploitable")))
    remaining = len(records) - len(top)
    if remaining:
        details.append(plural(*Nn_("{0} autre minerai", "{0} autres minerais"), remaining).format(remaining))

    commodity = candidate.get("best_commodity")
    target = records.get(commodity) if isinstance(commodity, str) else None
    selected_station = candidate.get("best_station")
    option = next(
        (
            option
            for option in candidate.get("alternatives") or []
            if isinstance(option, Mapping)
            and option.get("usable") is True
            and option.get("commodity") == commodity
            and isinstance(selected_station, str)
            and bool(selected_station.strip())
            and option.get("station") == selected_station
            and option.get("method") in ("laser", "abrasion", "subsurface")
            and option.get("site")
        ),
        None,
    )
    system = candidate.get("system_name")
    actual = ring_key(session.get("body_name"), system) if isinstance(session.get("body_name"), str) else None
    desired = ring_key(option.get("site"), system) if option is not None else None
    target_address = candidate.get("system_address")
    evidence = candidate.get("evidence")
    support = evidence.get("acquisition_source") if isinstance(evidence, Mapping) else None
    same_system = (
        type(live_address) is int
        and live_address > 0
        and type(target_address) is int
        and live_address == target_address
        and candidate.get("pp_activity") != "acquisition"
        and not support
    )
    complete = (
        count >= minimum
        and count > 0
        and target is not None
        and same_system
        and actual is not None
        and actual == desired
        and unknown == 0
        and target["known_events"] == count
        and target["unknown_named_events"] == 0
        and target["positive_events"] > 0
        and target.get("mean_known") is not None
        and target.get("presence") is not None
        and target.get("mass_fraction") is not None
    )
    if (
        isinstance(target, Mapping)
        and same_system
        and actual is not None
        and actual == desired
        and unknown == 0
        and target["known_events"] == count
        and target["mass_fraction"] is not None
        and count > 0
        and not target["positive_events"]
    ):
        details.append(translate(N_("présence du minerai retenu non confirmée")))
    if complete:
        details.append(translate(N_("nombre d'astéroïdes distincts non confirmé")))
    return headline + translate(N_(" · ")) + translate(N_(" ; ")).join(details), False


def _live_tasks(
    live: Mapping[str, Any],
    rules: GameRules,
    candidate: Mapping[str, Any],
    ticked: frozenset[str],
    address: int | None = None,
    *,
    hold_visible: bool = True,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[HereTask]:
    """L'état temps réel de la visite, ligne par ligne ; `address` : le système affiché, seul dont la dernière vente
    est citée. Les lignes du carrier forteresse (présence après le honk comprise) ne viennent que là où la vérification
    sert (`carrier_check_useful`) ; celles du minage (drop sur le RES, prospection) seulement quand une activité qui se
    joue sur le site est cochée et qu'un site est connu. Ce qui a eu lieu se dit toujours : un carrier vu, un drop, une
    session (les faits priment).

    Captured context owns live visit, session and docking shells. Received
    advice and names retain their producer's text and identity.
    """
    tasks: list[HereTask] = []
    code = (terms_code or lang.code) if lang is not None else None
    visit = live.get("visit") or {}
    evidence = candidate.get("evidence") or {}
    required = int(visit.get("dwell_required_seconds") or rules.verification.carrier_absence_min_dwell_seconds)
    honk = visit.get("honk_at")
    honk_detail = f"fait à {fmt_clock(honk)} UTC" if honk else "faire un scan de découverte à l'arrivée"
    if lang is not None:
        honk_detail = (
            lang.tr(N_("fait à {0} UTC")).format(fmt_clock(honk))
            if honk
            else lang.tr(N_("faire un scan de découverte à l'arrivée"))
        )
    tasks.append(
        _live_task(
            "Honk FSS",
            DONE if honk else TODO,
            honk_detail,
            "honk",
        )
    )
    useful = carrier_check_useful(candidate, rules)
    dwell = visit.get("dwell_seconds")
    if honk and useful:
        if dwell is not None and dwell >= required:
            detail = _ui_literal(lang, N_("{0} min sur place")).format(dwell // 60)
            tasks.append(_live_task("Présence après le honk", DONE, detail, "presence"))
        else:
            detail = _ui_literal(lang, N_("{0} min sur {1} min")).format((dwell or 0) // 60, required // 60)
            tasks.append(_live_task("Présence après le honk", WAIT, detail, "presence"))
    carrier = visit.get("carrier_status")
    if carrier == "présent":
        seen = _ui_literal(lang, N_("signal vu à {0} : {1}")).format(
            fmt_clock(visit.get("carrier_seen_at")), visit.get("carrier_name") or "?"
        )
        tasks.append(_live_task(CARRIER_TASK, BAD, seen, "carrier"))
    elif useful and carrier == "absent":
        detail = _ui_literal(lang, N_("aucun signal pendant la visite : absence vérifiée pour ce cycle"))
        tasks.append(_live_task(CARRIER_TASK, DONE, detail, "carrier"))
    elif useful and carrier == "en cours":
        tasks.append(_live_task(CARRIER_TASK, WAIT, _ui_literal(lang, N_("aucun signal pour l'instant")), "carrier"))
    elif useful:
        tasks.append(
            _live_task(CARRIER_TASK, TODO, _ui_literal(lang, N_("vérification impossible sans honk")), "carrier")
        )
    everything = not ticked  # une ligne d'avant les cases : tout compte
    res_site = (everything or bool(RES_ACTIVITIES & ticked)) and rings_known(candidate)
    mining_site = (everything or MINING_ACTIVITY in ticked) and site_known(candidate)
    drops = visit.get("res_drops") or []
    if drops:
        last = drops[-1]
        where = last.get("body_name") or _ui_literal(lang, N_("anneau inconnu"))
        res = (
            res_text(last.get("res_class"))
            if lang is None
            else lang.tr(N_("RES {0}")).format(terms.term("site", last.get("res_class"), code, short=True))
        )
        tasks.append(
            _live_task(
                "Drop sur le RES",
                DONE,
                _ui_literal(lang, N_("{0} sur {1} à {2} UTC")).format(res, where, fmt_clock(last.get("at"))),
                "drop",
            )
        )
    elif res_site:
        classes = ", ".join(
            res_level_text(k) if lang is None else res_level_text(k, terms_code=code)
            for k in visit.get("res_classes") or []
        )
        detail = (
            _ui_literal(lang, N_("signaux RES vus : {0}")).format(classes)
            if classes
            else _ui_literal(lang, N_("aucun signal RES vu pour l'instant"))
        )
        advice = evidence.get("drop_advice")
        if advice:
            detail += f" ; {advice}" if lang is None else lang.tr(N_(" ; ")) + str(advice)
        tasks.append(_live_task("Drop sur le RES", TODO, detail, "drop"))
    session = live.get("session")
    if session and not session.get("vehicle"):
        detail, verified = _live_prospect_detail(
            session,
            candidate,
            rules.verification.prospect_min_asteroids,
            live_address=live.get("system_address"),
            lang=lang,
            terms_code=code,
        )
        task = _live_task("Prospection", DONE if verified else WAIT, detail, "prospect")
        tasks.append(task if verified else replace(task, rank=LIVE_TODO_RANK))
    if session:
        tons = int(session.get("tons") or 0)
        rate = session.get("tons_per_hour")
        refined = ", ".join(
            f"{commodity_name(k) if lang is None else commodity_name(k, terms_code=code)} {v}"
            for k, v in sorted((session.get("refined") or {}).items(), key=lambda kv: -kv[1])
        )
        translate = tr if lang is None else lang.tr
        detail = translate(N_("{0} t en {1}")).format(tons, trials.fmt_duration(session.get("duration_s"))) + (
            " (" + translate(N_("{0} t/h")).format(f"{rate:.0f}") + ")" if rate else ""
        )
        if refined:
            detail = translate(N_("{0} : {1}")).format(detail, refined)
        ejected = sum(int(v) for v in (session.get("ejected") or {}).values())
        hold = hold_summary({"candidate": candidate}, live)
        vehicle = live.get("vehicle") or {}
        if ejected and not (
            session.get("open")
            and session.get("started_at")
            and hold
            and hold.get("vehicle_session_started_at") == session["started_at"]
            and hold.get("vehicle_ejected") == ejected
            and session.get("vehicle") == vehicle.get("vehicle")
            and session["started_at"] == vehicle.get("segment_started_at", vehicle.get("launched_at"))
            and session.get("ejected") == vehicle.get("ejected")
            and hold_visible
        ):
            detail += translate(N_(" ; ")) + translate(N_("{0} t larguées pendant cette session")).format(ejected)
        access = session_ground_access(live, rules) if lang is None else session_ground_access(live, rules, lang=lang)
        tasks.append(
            replace(
                _live_task("Session de minage", INFO, detail, "session"),
                actions=(access.action,) if access and access.action else (),
                notice=access.reason if access else "",
            )
        )
    elif mining_site and candidate.get("site_kind") == "body":
        # au sol, les gisements du corps retenu, pas les astéroïdes d'un anneau (`sheet.ground_task`) ; une ligne de la
        # zone E est un libellé : le mot du terme, jamais ses marques
        ground = ground_task(candidate) if lang is None else ground_task(candidate, lang=lang, terms_code=terms_code)
        if ground:
            tasks.append(
                replace(
                    _live_task("Gisements au sol", TODO, plain(ground), "prospect"),
                    actions=ground_task_actions(candidate, address),
                )
            )
    elif mining_site:
        detail = _ui_literal(
            lang, N_("prospecter l'anneau du site ; le nombre d'astéroïdes distincts reste à confirmer")
        )
        tasks.append(_live_task("Prospection", TODO, detail, "prospect"))
    sold = (
        docking_sale(live.get("docking_sales"), address)
        if lang is None
        else docking_sale(live.get("docking_sales"), address, lang=lang, terms_code=code)
    )
    if sold is not None:
        tasks.append(_live_task("Dernière vente", sold[0], sold[1], "sale"))
    return tasks


def better_elsewhere(
    candidate: Mapping[str, Any], top: Mapping[str, Any] | None, rules: GameRules
) -> dict[str, Any] | None:
    """Le premier de la table des destinations quand il fait nettement mieux qu'ici : au moins `next_margin` de plus
    que le rendement estimé ici (`[verification]` du fichier de règles), ou ici sans rendement (écarté, pas de score).
    Une seule règle pour la ligne « Ailleurs » de la liste, les repères de la synthèse et « Mieux ailleurs » du bandeau
    de l'écran Ici ; None sinon."""
    theirs = (top or {}).get("merits_per_hour_est")
    if not top or theirs is None or top.get("system_address") == candidate.get("system_address"):
        return None
    if top.get("status") == "exclu" or exclusion_reason(top):
        return None  # la destination, évaluée à l'instant, est écartée : rien à annoncer
    mine = None if exclusion_reason(candidate) else candidate.get("merits_per_hour_est")
    if mine is not None and float(theirs) < float(mine) * (1.0 + rules.verification.next_margin):
        return None
    return {
        "address": top.get("system_address"),
        "name": top.get("system_name"),
        "status": top.get("status"),
        "merits_per_hour": float(theirs),
        "confidence": top.get("score_confidence"),
        "distance_ly": top.get("distance_ly"),
        "mine": None if mine is None else float(mine),
    }


FULL_HOLD_MARGIN = 0.03  # soute pleine à 3 % près : il est temps de vendre


def ship_label(ship: str | None) -> str | None:
    """Le nom court d'un vaisseau dans une colonne (« Type-11 ») : la table des noms de `catalog`, la même que la fiche
    et le transport, jamais la clé brute du journal."""
    return ship_name(ship, short=True)


def _sale_origin(sale: Mapping[str, Any]) -> str:
    """D'où vient le minerai d'une vente, tel que la règle Powerplay le juge : reliquat à quai, carrier, ici ou
    ailleurs."""
    here = sale.get("mined_here")
    if sale.get("from_carrier"):
        return N_("minerai repris du carrier")
    if sale.get("quay_tons") and int(sale["quay_tons"]) >= int(sale.get("tons") or 0):
        return N_("reliquat sorti de la raffinerie à quai")
    if int(sale.get("quay_tons") or 0) + int(sale.get("backlog_tons") or 0) >= int(sale.get("tons") or 0) > 0:
        return N_("minerai rendu par la raffinerie après soute pleine")
    if here:
        return N_("minerai extrait ici")
    if here is not None:
        return N_("minerai extrait dans un autre système")
    return N_("origine du minerai inconnue")


def sale_check(sale: Mapping[str, Any]) -> tuple[str, str] | None:
    """Vérification d'une vente de minerai : mérites reçus contre les mérites attendus (la loi du score, pénalités du
    système, cible du jour relevée et avantage d'escadron compris) et la règle du même système."""
    if not sale.get("mined"):
        return None
    expects = sale.get("rule_expects")
    merits = sale.get("merits")
    expected = sale.get("expected_merits")
    where = _sale_origin(sale)
    if sale.get("payment_pending"):
        return WAIT, sheet.SALE_PAYMENT_PENDING
    if sale.get("donation_overlap") and merits is None:
        return INFO, sheet.sale_control(dict(sale))
    if expects == 0:
        if merits:
            return (BAD, f"{where} : {merits} mérites reçus alors que la règle n'en prévoit pas, règle infirmée")
        if merits is None:
            return (DONE, N_("{0}, aucun mérite attendu").format(where))
        return (DONE, f"{where} : aucun mérite, conforme à la règle Powerplay")
    if merits is None:
        if expects:
            return (WAIT, f"{where} : {waiting_text(float(expected or 0.0))}")
        return (INFO, N_("{0}, aucun gain retrouvé pour cette vente").format(where))
    gap = sale_gap(sale)
    if gap is None:
        return (INFO, f"{where} : {merits} mérites")
    deviation, cause = gap
    text = f"{where} : {merits} mérites, {deviation:+.0%} par rapport aux mérites attendus"
    # les mérites attendus portent déjà les pénalités du système, la cible relevée et l'avantage d'escadron : hors
    # marge, seule une cible du jour non relevée a une cause connue ; le reste est dit sans cause, avec ses pistes
    if cause == GAP_FOCUS:
        text += (
            " (ce que paie la ⌖ cible Powerplay de ta puissance : non relevée ce jour-là ? Coche le jour dans la ligne"
            " « Relevés »)"
        )
    elif cause == GAP_ABOVE:
        text += (
            " (plus qu'attendu, sans cause connue : avantage d'escadron non déclaré, ou pénalités du système plus"
            " douces qu'au relevé ?)"
        )
    elif cause == GAP_BELOW:
        text += (
            " (moins qu'attendu, sans cause connue : pénalités SSP/BFP du système non relevées, ou plus fortes qu'au"
            " relevé ?)"
        )
    if origins := _refinery_parts([sale], None):
        text = N_("{0} (dont {1})").format(text, N_(" et ").join(origins))
    return (DONE if cause is None else INFO, text)


def _utc_moment(stamp: Any, lang: Lang) -> str:
    """Show the sale time in UTC using the language of its receipt."""
    try:
        return lang.date_time(parse_timestamp(str(stamp)))
    except ValueError:
        return "?"


def _refinery_parts(sales: Sequence[Mapping[str, Any]], lang: Lang | None) -> list[str]:
    """Describe the origin of sold tonnes without assigning part of a bulk award to them."""
    quay, backlog = 0, 0
    for sale in sales:
        tons = max(0, int(sale.get("tons") or 0))
        released = min(tons, max(0, int(sale.get("quay_tons") or 0)))
        quay += released
        backlog += min(tons - released, max(0, int(sale.get("backlog_tons") or 0)))
    parts = []
    ui = lang or i18n.lang(SOURCE_LANGUAGE)
    if quay:
        parts.append(_ui_literal(lang, N_("{0} t de reliquat sorti à quai")).format(amount_text(quay, lang=ui)))
    if backlog:
        parts.append(
            _ui_literal(lang, N_("{0} t rendues par la raffinerie après soute pleine")).format(
                f"≈ {amount_text(backlog, lang=ui)}"
            )
        )
    return parts


def _unpaid_parts(sales: Sequence[Mapping[str, Any]], *, lang: Lang | None = None) -> list[str]:
    """Group the origins of sale lines whose saved rule predicts zero and which have no positive award."""
    parts = _refinery_parts(sales, lang)
    others: dict[str, int] = {}
    for sale in sales:
        rest = int(sale.get("tons") or 0) - int(sale.get("quay_tons") or 0) - int(sale.get("backlog_tons") or 0)
        if rest > 0:
            origin = _sale_origin({**sale, "quay_tons": 0, "backlog_tons": 0})
            others[origin] = others.get(origin, 0) + rest
    ui = lang or i18n.lang(SOURCE_LANGUAGE)
    parts.extend(
        _ui_literal(lang, N_("{0} t de {1}")).format(amount_text(tons, lang=ui), _ui_literal(lang, origin))
        for origin, tons in others.items()
    )
    return parts


def docking_sale(
    docking: Mapping[str, Any] | None,
    address: int | None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> tuple[str, str] | None:
    """Describe the most recent sale docking in the displayed system. Show its confirmed merits, refinery remainder
    or estimated reward while payment is pending. Keep the whole docking together and return None when that sale
    belongs elsewhere.
    """
    if not docking or address is None or docking.get("system_address") != address:
        return None
    sales = [s for s in docking.get("sales") or [] if int(s.get("tons") or 0) > 0]
    if not sales:
        return None
    code = (terms_code or lang.code) if lang is not None else None
    ui = lang or i18n.lang(SOURCE_LANGUAGE)
    goods: dict[str, list[int]] = {}
    for sale in sales:
        tons = int(sale["tons"])
        entry = goods.setdefault(str(sale.get("commodity") or ""), [0, 0])
        entry[0] += tons
        entry[1] += int(sale.get("total_sale") or 0) or int(sale.get("sell_price") or 0) * tons
    what = ", ".join(
        _ui_literal(lang, N_("{0} {1} t à {2} cr/t")).format(
            commodity_name(commodity) if lang is None else commodity_name(commodity, terms_code=code),
            amount_text(tons, lang=ui),
            amount_text(total / tons, lang=ui),
        )
        for commodity, (tons, total) in goods.items()
    )
    station = docking.get("station_name") or sales[-1].get("station_name") or _ui_literal(lang, N_("station inconnue"))
    head = _ui_literal(lang, N_("Dernière vente, {0} UTC : {1}, {2}")).format(
        _utc_moment(docking.get("sold_at") or sales[-1].get("sold_at"), ui), what, station
    )
    merits = sum(int(s["merits"]) for s in sales if s.get("merits"))
    notes = []
    for s in sales:
        if not (s.get("payment_pending") or s.get("donation_overlap")) or s.get("merits") is not None:
            continue
        key = str(s.get("commodity") or "")
        name = commodity_name(key) if lang is None else commodity_name(key, terms_code=code)
        detail = sheet.SALE_PAYMENT_PENDING if s.get("payment_pending") else sheet.SALE_DONATION_OVERLAP
        notes.append(
            _ui_literal(lang, N_("{0} t · {1} · {2}")).format(
                amount_text(s["tons"], lang=ui), name, _ui_literal(lang, detail)
            )
        )
    # une revente au marché inondé a aussi ses mérites attendus (D239) : dus tant qu'ils ne sont pas tombés
    waiting = [
        s
        for s in sales
        if s.get("merits") is None
        and ((s.get("mined") and s.get("rule_expects") == 1) or (not s.get("mined") and s.get("expected_merits")))
    ]
    expected = sum(float(s.get("expected_merits") or 0.0) for s in waiting)
    contradicted = [s for s in sales if s.get("rule_expects") == 0 and s.get("merits")]
    # payée comme la règle le prévoit : faite ; des mérites encore attendus : en attente ; la règle démentie : à revoir
    state = BAD if contradicted else WAIT if waiting else DONE
    if merits:
        text = (
            f"{head}, {fmt_merits(merits)} mérites"
            if lang is None
            else lang.ntr(*Nn_("{0}, {1} mérite", "{0}, {1} mérites"), merits).format(
                head, amount_text(merits, lang=ui)
            )
        )
        zero_sales, other_sales = [], []
        for sale in sales:
            if sale.get("payment_pending") or sale.get("donation_overlap"):
                continue
            batch = (
                zero_sales
                if sale.get("mined") and sale.get("rule_expects") == 0 and not sale.get("merits")
                else other_sales
            )
            batch.append(sale)
        unpaid = _unpaid_parts(zero_sales) if lang is None else _unpaid_parts(zero_sales, lang=lang)
        if unpaid:
            if lang is None:
                text += f" (dont {' et '.join(unpaid)}, sans mérite)"
            else:
                text = lang.tr(N_("{0} (dont {1}, sans mérite)")).format(text, lang.tr(N_(" et ")).join(unpaid))
        if origins := _refinery_parts(other_sales, lang):
            text = _ui_literal(lang, N_("{0} (dont {1})")).format(text, _ui_literal(lang, N_(" et ")).join(origins))
        if waiting:
            waiting_detail = waiting_text(expected) if lang is None else waiting_text(expected, lang=lang)
            text = _ui_literal(lang, N_("{0}, {1}")).format(text, waiting_detail)
        if contradicted:
            origins = _ui_literal(lang, N_(" ; ")).join(
                _ui_literal(lang, origin) for origin in dict.fromkeys(_sale_origin(s) for s in contradicted)
            )
            text = _ui_literal(lang, N_("{0} ; des mérites pour du {1}, règle infirmée")).format(text, origins)
        if notes:
            return state if contradicted or waiting else INFO, " · ".join([text, *notes])
        return state, text
    if notes:
        if waiting:
            notes.append(waiting_text(expected) if lang is None else waiting_text(expected, lang=lang))
        return WAIT if waiting or any(s.get("payment_pending") for s in sales) else INFO, " · ".join([head, *notes])
    if waiting:
        waiting_detail = waiting_text(expected) if lang is None else waiting_text(expected, lang=lang)
        return WAIT, _ui_literal(lang, N_("{0} : {1}")).format(head, waiting_detail)
    mined = [s for s in sales if s.get("mined")]
    if mined and all(s.get("rule_expects") == 0 for s in mined):
        origins = _ui_literal(lang, N_(" ; ")).join(
            _ui_literal(lang, origin) for origin in dict.fromkeys(_sale_origin(s) for s in mined)
        )
        return DONE, _ui_literal(lang, N_("{0} : aucun mérite attendu ({1})")).format(head, origins)
    if all(s.get("merits") is None for s in sales):
        return INFO, _ui_literal(lang, N_("{0} · aucun gain retrouvé pour cette vente")).format(head)
    return INFO, _ui_literal(lang, N_("{0} : aucun mérite reçu")).format(head)


def low_value_cargo(
    candidate: dict[str, Any],
    hold: Mapping[str, int],
    plan: dict[str, Any] | None,
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str | None:
    """Describe carried goods below the existing relative merit threshold, without changing the sale plan."""
    if not hold or not plan:
        return None
    best_value, best_name = 0.0, None
    for entry in ((candidate.get("evidence") or {}).get("ring_options") or {}).values():
        for option in entry.get("options") or []:
            value = option.get("merits_per_ton")
            if option.get("usable") and value and float(value) > best_value:
                best_value, best_name = float(value), option["commodity"]
    if not best_value:
        return None
    # le plan de vente porte les pénalités du système, les mérites par tonne d'une option non : même multiplicateur
    best_value *= float(((candidate.get("merit_score") or {}).get("penalty") or {}).get("value") or 1.0)
    items = {item["commodity"]: item for item in plan.get("items") or []}
    flagged: list[tuple[int, str]] = []
    for commodity, tons in hold.items():
        best = (items.get(commodity) or {}).get("best")
        per_ton = float(best["merits"]) / float(best["sellable"]) if best and best.get("sellable") else 0.0
        if per_ton < best_value * rules.verification.low_value_ratio:
            if per_ton <= 0:
                # The plan counts merit-eligible tonnes, not all physically sellable cargo.
                if best and best.get("sellable"):
                    detail_key = N_("aucun gain en mérites estimé")
                elif best and type(best.get("sellable")) in (int, float) and best["sellable"] == 0:
                    detail_key = N_("aucun tonnage retenu pour les mérites")
                else:
                    detail_key = N_("estimation des mérites indisponible")
                detail = detail_key if lang is None else lang.tr(detail_key)
            else:
                detail = (
                    f"{per_ton:.0f} mérites/t" if lang is None else lang.tr("{0} mérites/t").format(f"{per_ton:.0f}")
                )
            if lang is None:
                text = f"{commodity_name(commodity)} ({tons} t, {detail})"
            else:
                text = lang.tr("{0} ({1} t, {2})").format(
                    marked_term("commodity", commodity, lang.code if terms_code is None else terms_code),
                    str(tons),
                    detail,
                )
            flagged.append((int(tons), text))
    if not flagged:
        return None
    flagged.sort(key=lambda pair: -pair[0])
    if lang is not None:
        reference = lang.tr("référence {0} {1} mérites/t").format(
            marked_term("commodity", best_name, lang.code if terms_code is None else terms_code),
            f"{best_value:.0f}",
        )
        return ", ".join(text for _tons, text in flagged) + lang.tr(" ; ") + reference
    return (
        ", ".join(text for _tons, text in flagged)
        + f" ; référence {commodity_name(best_name)} {best_value:.0f} mérites/t"
    )


def hold_state(guide: Mapping[str, Any] | None, live: Mapping[str, Any] | None) -> dict[str, Any]:
    """La soute telle que le suivi en direct la voit : minerai par marchandise, tonnes, capacité (celle de
    l'évaluation), place libre, soute pleine à `FULL_HOLD_MARGIN` près, drones, vaisseau. Sans suivi en direct (le
    système affiché n'est pas celui où tu es), rien n'est connu de la soute ici."""
    candidate = (guide or {}).get("candidate") or {}
    evidence = candidate.get("evidence") or {}
    live = live or {}
    known = live.get("hold_known") is not False  # Older snapshots did not distinguish unknown from empty.
    hold = {k: int(v) for k, v in (live.get("hold") or {}).items() if known and isinstance(v, int) and v > 0}
    held = sum(hold.values())
    capacity = evidence.get("cargo_capacity")
    cargo_count = live.get("cargo_count")
    free = None
    if isinstance(capacity, int) and capacity > 0 and isinstance(cargo_count, int):
        free = max(0, capacity - cargo_count)
    return {
        "hold": hold,
        "known": known,
        "held": held,
        "capacity": capacity if isinstance(capacity, int) and capacity > 0 else None,
        "cargo_count": cargo_count if isinstance(cargo_count, int) else None,
        "free": free,
        "full": free is not None and free <= max(2, round(int(capacity) * FULL_HOLD_MARGIN)),
        # ce qui occupe la soute sans être du minerai : drones surtout (l'inventaire lu les exclut)
        "drones": (max(0, cargo_count - held) if isinstance(cargo_count, int) else 0) if known else None,
        "docked": bool(live.get("docked")),
        "ship": ship_label(live.get("ship") or evidence.get("ship")),
    }


HOLD_CONTENTS_UNKNOWN = N_("{0} t en soute · contenu inconnu")


def _known_sale_plan(guide: Mapping[str, Any] | None, live: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """An old guide must not offer to sell goods whose current inventory is unknown."""
    return {} if (live or {}).get("hold_known") is False else (guide or {}).get("sale_plan") or {}


def hold_line(soute: Mapping[str, Any], plan: Mapping[str, Any] | None, *, lang: Lang | None = None) -> str:
    """Describe what is currently aboard, including eligible mined cargo."""
    if lang is not None:
        plan = plan or {}
        stations = plan.get("stations") or []
        cargo_count, free, capacity = soute.get("cargo_count"), soute.get("free"), soute.get("capacity")
        if soute.get("known") is False:
            text = (
                lang.tr(HOLD_CONTENTS_UNKNOWN).format(lang.num(cargo_count))
                if isinstance(cargo_count, int)
                else lang.tr("Soute inconnue (inventaire non lu)")
            )
        elif soute.get("hold"):
            held = int(soute.get("held") or 0)
            text = lang.tr("{0} t de marchandises identifiées").format(lang.num(held))
            if plan.get("items"):
                merits = plan.get("total_merits")
                text += " " + lang.tr("→ ≈ {0} mérites").format("-" if merits is None else lang.num(merits))
                if len(stations) > 1:
                    text += ", " + lang.tr("{0} stations : {1}").format(lang.num(len(stations)), ", ".join(stations))
            if isinstance(cargo_count, int):
                text += lang.tr(" ; ") + lang.tr("{0} t non détaillées").format(lang.num(max(0, cargo_count - held)))
        elif isinstance(cargo_count, int):
            if cargo_count == 0:
                text = lang.tr("Soute vide")
            else:
                text = lang.tr("Cargaison : {0} t").format(lang.num(cargo_count))
                text += " · " + lang.tr("contenu non détaillé")
                if cargo_count > 0 and soute.get("full"):
                    text += " · " + lang.tr("près de sa capacité")
        else:
            text = lang.tr("Cargaison inconnue")
        if free is not None:
            text += (" · " if soute.get("known") is False else lang.tr(" ; ")) + lang.tr("{0} t libres sur {1}").format(
                lang.num(free), lang.num(capacity)
            )
        return lang.tr("{0} : {1}").format(soute["ship"], text) if soute.get("ship") else text
    plan = plan or {}
    stations = plan.get("stations") or []
    cargo_count, free, capacity = soute.get("cargo_count"), soute.get("free"), soute.get("capacity")
    if soute.get("known") is False:
        text = (
            tr(HOLD_CONTENTS_UNKNOWN).format(cargo_count)
            if isinstance(cargo_count, int)
            else tr("Soute inconnue (inventaire non lu)")
        )
    elif soute.get("hold"):
        held = int(soute.get("held") or 0)
        text = f"{held} t de minerai"
        if plan.get("items"):
            text += f" → ≈ {fmt_merits(plan.get('total_merits'))} mérites"
            text += f", {len(stations)} stations : {', '.join(stations)}" if len(stations) > 1 else ""
        if isinstance(cargo_count, int):
            text += f" ; {max(0, cargo_count - held)} limpets"
    else:
        text = "soute vide de minerai"
        if isinstance(cargo_count, int):
            text += f" ({cargo_count} limpets"
            text += ", qui remplissent la soute)" if soute.get("full") else ")"
    if free is not None:
        text += (
            " · " + tr("{0} t libres sur {1}").format(free, capacity)
            if soute.get("known") is False
            else f" ; {free} t libres sur {capacity}"
        )
    return f"{soute['ship']} : {text}" if soute.get("ship") else text


def mining_ticked(candidate: Mapping[str, Any]) -> bool:
    """Le minage est-il coché pour cette ligne ? Une ligne sans liste de cases est d'avant : tout y compte."""
    ticked = candidate.get("chosen_activities")
    return not ticked or MINING_ACTIVITY in ticked


def lead_activity(
    candidate: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None
) -> dict[str, Any] | None:
    """Describe the retained nonmining activity and its original calculation context."""
    key = str(candidate.get("best_activity") or "")
    value = candidate.get("merits_per_hour_est")
    if not key or key == MINING_ACTIVITY or value is None:
        return None
    score = next((s for s in candidate.get("activity_scores") or [] if str(s.get("key") or "") == key), {})
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    label = {"key": key, "label": candidate.get("best_activity_label") or score.get("label")}
    return {
        "key": key,
        "label": activity_label(label) if lang is None else sheet.activity_name(label, lang=lang, terms_code=code),
        "merits_per_hour": float(value),
        "confidence": candidate.get("score_confidence"),
        "detail": " ".join(
            part
            for part in (
                sheet.activity_detail(score)
                if lang is None
                else sheet.activity_detail(score, lang=lang, terms_code=code),
                option_role_text(score) if lang is None else option_role_text(score, lang=lang),
            )
            if part
        ),
    }


def rhino_phrase(vehicle: Mapping[str, Any] | None, *, lang: Lang | None = None) -> str | None:
    """Describe the existing return, transfer or rig-recovery instruction in the received UI context."""
    translate = tr if lang is None else lang.tr
    plural = ntr if lang is None else lang.ntr
    if not vehicle:
        return None
    capacity = vehicle.get("capacity")
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity <= 0:
        return None
    count = vehicle.get("count")
    room = vehicle.get("room")
    if room is not None and room <= 0:
        return translate(
            N_(
                "soute du vaisseau pleine avec ce que porte le Rhino : rentre vendre ; ce qu'il "
                "récolte encore sera largué avant l'amarrage"
            )
        )
    if count is not None and int(count) >= capacity:
        return translate(
            N_(
                "soute du Rhino pleine : transfère au vaisseau ; ce que sa raffinerie traite en "
                "attendant ressortira sans mérite"
            )
        )
    rigs = vehicle.get("rigs")
    reach = max(1, int(rigs or 1)) * int(vehicle.get("rig_tons") or 0)
    if room is not None and 0 < room <= reach:
        if rigs:
            return plural(
                *Nn_(
                    "{1} foreuse posée : relève-la sans la reposer, puis rentre vendre ; plus que {0}"
                    " t de place à bord",
                    "{1} foreuses posées : relève-les sans les reposer, puis rentre vendre ; plus que"
                    " {0} t de place à bord",
                ),
                int(rigs),
            ).format(room, rigs)
        return translate(
            N_("ne repose plus de foreuse, puis rentre vendre : une récolte remplira les {0} t qui restent à bord")
        ).format(room)
    return None


# --- la portée des foreuses, en direct (D229) -------------------------------------------------------------------------

# chaque niveau a ses mots (la couleur ne faisait que les répéter, jusque dans la mini-boussole) : sans
# signe en deçà de l'avertissement, « ⚠ » et la limite au-delà, « reviens » à l'alerte ; la forme courte tient dans
# les 222 px de texte de la mini-boussole
RIG_WARN_GLYPH = "⚠"
RIG_FAR_WORDS = N_("Foreuse la plus lointaine, si encore posée : {0}")
RIG_LIMIT_WORDS = N_("Si elle est encore posée : foreuse à {0}, autodestruction au-delà de {1}")
RIG_BACK_WORDS = N_("Si elle est encore posée, reviens vers la foreuse à {0} : autodestruction au-delà de {1}")
RIG_BEYOND_WORDS = N_("Ancienne position de foreuse à {0} : hors de portée ({1} max)")
RIG_BAR_WORDS = N_("foreuse supposée à {0}")
RIG_BAR_LIMIT_WORDS = N_("si posée : {0} ({1} max)")
RIG_BAR_BACK_WORDS = N_("si posée, reviens ({0})")
RIG_BAR_BEYOND_WORDS = N_("position hors portée : {0}")
RIG_STALE_WORDS = N_("Position supposée de foreuse à {0} ({1} max)")
POSITION_READ_WORDS = N_("Position lue {0}")
POSITION_UNDATED_WORDS = N_("Position non datée")
RIG_TIP_WORDS = Nn_(
    "La distance de toi à la plus lointaine des foreuses que tes récoltes de cette sortie ont situées ({0}"
    " foreuse). Leur présence reste supposée : le jeu n'écrit ni la pose ni la récupération ; une foreuse jamais"
    " récoltée n'y est pas. « Foreuses relevées » déclare que tu les as toutes récupérées. Au-delà"
    " de {1} du Rhino, une foreuse s'autodétruit : Emerit avertit au-delà de {2}, alerte au-delà de {3}.",
    "La distance de toi à la plus lointaine des foreuses que tes récoltes de cette sortie ont situées ({0}"
    " foreuses). Leur présence reste supposée : le jeu n'écrit ni la pose ni la récupération ; une foreuse jamais"
    " récoltée n'y est pas. « Foreuses relevées » déclare que tu les as toutes récupérées. Au-delà"
    " de {1} du Rhino, une foreuse s'autodétruit : Emerit avertit au-delà de {2}, alerte au-delà de {3}.",
)
RIG_TONES = {"warn": "warn", "alert": "danger"}
# depuis quand la plus lointaine n'a pas été récoltée (D232) : relevée, le jeu ne l'écrit pas ; son âge te laisse juger
RIG_IDLE_WORDS = N_(
    "La plus lointaine n'a pas été récoltée depuis {0} (sa dernière récolte, à {1} UTC) : si tu l'as relevée depuis,"
    " elle ne risque rien."
)


def _idle_text(minutes: float) -> str:
    """« 1 min », « 25 min », « 1 h 05 », « 3 h » : depuis quand une foreuse n'a pas été récoltée, à la minute."""
    whole = max(1, round(minutes))
    if whole < 60:
        return tr(track_view.DURATION_MINUTES).format(whole)
    hours, rest = divmod(whole, 60)
    if rest:
        return tr(track_view.DURATION_HOURS_MINUTES).format(hours, f"{rest:02d}")
    return tr(track_view.DURATION_HOURS).format(hours)


def distance_text(meters: float) -> str:
    """« 350 m », « 2,4 km », « 112 km » (la virgule en français)."""
    if meters < 1000:
        return f"{round(meters)} m"
    if meters < 100_000:
        return f"{i18n.interface().decimal(meters / 1000, 1)} km"
    return f"{round(meters / 1000)} km"


def position_age_text(age: float | None) -> str:
    """Name the reading's age explicitly instead of implying a current position."""
    if age is None:
        return tr(POSITION_UNDATED_WORDS)
    return tr(POSITION_READ_WORDS).format(track_view.age(age / 3600))


def rig_range_line(
    rigs: Any, now: datetime | None = None, *, position_age: float | None = None
) -> dict[str, str] | None:
    """Describe inferred rig positions consistently on all four live surfaces.

    Harvests locate rigs but cannot establish that they remain deployed. Warnings therefore stay conditional;
    beyond the destruction range, show the old position without directing the player to return to it.
    """
    if rigs is None:
        return None
    far = distance_text(rigs.farthest_m)
    limit = distance_text(rigs.range_m)
    stale = surface_guide.position_stale(position_age)
    if stale:
        text = tr("{0} : {1}").format(position_age_text(position_age), tr(RIG_STALE_WORDS).format(far, limit))
        short = tr(RIG_BAR_WORDS).format(far)
    elif rigs.farthest_m > rigs.range_m:
        text = f"{RIG_WARN_GLYPH} {tr(RIG_BEYOND_WORDS).format(far, limit)}"
        short = f"{RIG_WARN_GLYPH} {tr(RIG_BAR_BEYOND_WORDS).format(far)}"
    elif rigs.level == "alert":
        text = f"{RIG_WARN_GLYPH} {tr(RIG_BACK_WORDS).format(far, limit)}"
        short = f"{RIG_WARN_GLYPH} {tr(RIG_BAR_BACK_WORDS).format(far)}"
    elif rigs.level:
        text = f"{RIG_WARN_GLYPH} {tr(RIG_LIMIT_WORDS).format(far, limit)}"
        short = f"{RIG_WARN_GLYPH} {tr(RIG_BAR_LIMIT_WORDS).format(far, limit)}"
    else:
        text, short = tr(RIG_FAR_WORDS).format(far), tr(RIG_BAR_WORDS).format(far)
    tip = ntr(*RIG_TIP_WORDS, rigs.rigs).format(
        rigs.rigs, distance_text(rigs.range_m), distance_text(rigs.warn_m), distance_text(rigs.alert_m)
    )
    if stale:
        tip = tr("{0} : {1}").format(position_age_text(position_age), tip)
    last = getattr(rigs, "farthest_last", None)
    if last:
        try:
            moment = parse_timestamp(str(last)).astimezone(UTC)
        except ValueError:
            moment = None
        if moment is not None:
            minutes = ((now or datetime.now(UTC)) - moment).total_seconds() / 60
            tip += " " + tr(RIG_IDLE_WORDS).format(_idle_text(minutes), f"{moment:%H:%M}")
    return {
        "text": text,
        "short": short,
        "tone": "muted" if stale else RIG_TONES.get(str(rigs.level), "muted"),
        "tip": tip,
    }


# Le bandeau de l'écran Ici hors des verdicts du minage : ces mots-là n'ont pas de clé de statut
NOTHING_WORD = N_("RIEN À EXPLOITER ICI")
UNEVALUATED_WORD = N_("Système non évalué")


def guide_verdict(
    guide: Mapping[str, Any] | None,
    live: Mapping[str, Any] | None,
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> dict[str, Any] | None:
    """Compose one received verdict, preserving its legacy defaults and priority order."""
    candidate = (guide or {}).get("candidate") or {}
    if not candidate:
        return None
    translate = tr if lang is None else lang.tr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    live = live or {}
    evidence = candidate.get("evidence") or {}
    soute = hold_state(guide, live)
    hold, held, capacity, cargo_count, free = (soute[k] for k in ("hold", "held", "capacity", "cargo_count", "free"))
    session = live.get("session") or {}
    drops = (live.get("visit") or {}).get("res_drops") or []
    here = session.get("body_name") or (drops[-1].get("body_name") if drops else None)
    prospected = int(session.get("prospected") or 0) if session.get("body_name") == here else 0
    best_commodity = candidate.get("best_commodity")
    best_demand = candidate.get("best_demand")
    held_best = hold.get(best_commodity or "", 0)
    plan = _known_sale_plan(guide, live)
    stations = plan.get("stations") or []
    exclusion = exclusion_reason(candidate) if lang is None else exclusion_reason(candidate, lang=lang)
    mining_stop = mining_block(candidate)
    lead = lead_activity(candidate) if lang is None else lead_activity(candidate, lang=lang, terms_code=code)
    mining = mining_ticked(candidate)
    ring = (
        (
            verdict(candidate, here, prospected, rules)
            if lang is None
            else verdict(
                candidate,
                here,
                prospected,
                rules,
                lang=lang,
                terms_code=code,
                commodity_text=lambda key: sheet.marked_term("commodity", key, code),
            )
        )
        if here and mining
        else None
    )
    rule = verdict_help(rules) if lang is None else verdict_help(rules, lang=lang)

    def said(state: str, phrase: str, word: str | None = None, help_text: str = rule) -> dict[str, Any]:
        shown = word if word is not None else status_label(state) if lang is None else status_label(state, ui_lang=lang)
        return {
            "state": state,
            "word": shown,
            "phrase": phrase,
            "text": f"{shown} : {phrase}" if lang is None else lang.tr(N_("{0} : {1}")).format(shown, phrase),
            "help": help_text,
            "ring": ring,
        }

    rhino = rhino_phrase(live.get("vehicle")) if lang is None else rhino_phrase(live.get("vehicle"), lang=lang)
    if rhino is not None:
        return said("STOP", rhino)
    if soute["full"] and held > 0:
        full = translate(N_("pleine")) if free == 0 else translate(N_("presque pleine"))
        if not soute["docked"] and soute["drones"] > 0:
            phrase = translate(
                N_("soute {0} ({1}/{2} t) : fais de la place maintenant (drones en trop), ou va vendre")
            ).format(full, cargo_count, capacity)
        else:
            phrase = translate(N_("soute {0} ({1}/{2} t), va vendre")).format(full, cargo_count, capacity)
        if stations and plan.get("total_merits"):
            phrase += translate(N_(" : {0}, ≈ {1} mérites")).format(
                ", ".join(stations), fmt_merits(plan.get("total_merits"))
            )
        elif plan.get("items"):
            phrase += (
                tr(" ; ce minerai ne rapporte aucun mérite ici (voir « Soute : où vendre » dans « Quoi faire »)")
                if lang is None
                else lang.tr(N_(" ; ce minerai ne rapporte aucun mérite ici (voir « {0} » dans « {1} »)")).format(
                    lang.tr(N_("Soute : où vendre")), lang.tr(N_("Quoi faire"))
                )
            )
        if not soute["docked"]:
            phrase += (
                translate(
                    N_(". Ce que la raffinerie traite soute pleine ressort sans mérite : rappelle tes collecteurs")
                )
                if soute["drones"] == 0
                else translate(N_(". Ce que la raffinerie traite soute pleine ressort sans mérite"))
            )
        return said("STOP", phrase)
    if (
        rules.state_prices.demand_limits_sale
        and best_commodity
        and isinstance(best_demand, int)
        and 0 < best_demand <= held_best
    ):
        return said(
            "STOP",
            translate(
                N_(
                    "la demande de {0} ({1} t à {2}) est déjà couverte par ta soute ({3} t) : vends, "
                    "ou passe à une autre marchandise"
                )
            ).format(
                commodity_name(best_commodity)
                if lang is None
                else sheet.marked_term("commodity", best_commodity, code),
                best_demand,
                candidate.get("best_station"),
                held_best,
            ),
        )
    if exclusion:
        return said("EXCLU", exclusion)
    if lead is not None:
        estimate = translate(N_("≈ {0} mérites/h estimés")).format(fmt_merits(lead["merits_per_hour"]))
        help_text = translate(
            N_(
                "La meilleure activité cochée ici, telle que l'évaluation la retient : son rendement "
                "estimé, puis d'où vient le chiffre (tableau « Activités ici » de la synthèse)."
            )
        )
        if lead["detail"]:
            help_text += "\n" + lead["detail"]
        return {
            "state": "activity",
            "word": lead["label"],
            "phrase": lead["detail"] or estimate,
            "text": f"{lead['label']} : {estimate}"
            if lang is None
            else lang.tr(N_("{0} : {1}")).format(lead["label"], estimate),
            "help": help_text,
            "ring": ring,
        }
    if mining_stop:
        return said(
            "EXCLU",
            mining_stop_text(mining_stop) if lang is None else mining_stop_text(mining_stop, lang=lang),
            help_text=translate(
                N_(
                    "À ÉVITER : le minage ne paie aucun mérite ici, et aucune autre activité cochée "
                    "n'a de rendement connu dans ce système."
                )
            ),
        )
    if ring is not None and ring["state"] == "next":
        return said("NEXT", str(ring["detail"]))
    if ring is not None:
        phrase = str(ring["detail"]) + (
            translate(N_(" ; {0} t de soute libre")).format(free) if free is not None else ""
        )
        return said("EXPLOITER", phrase)
    if mining and best_commodity:
        site = next(
            (o.get("site") for o in evidence.get("alternatives") or [] if o.get("commodity") == best_commodity), None
        )
        phrase = translate(N_("viser {0}")).format(
            commodity_name(best_commodity) if lang is None else sheet.marked_term("commodity", best_commodity, code)
        )
        if site:
            phrase += translate(N_(" sur {0}")).format(body_short(site, candidate.get("system_name")) or site)
        phrase += translate(N_(", vente à {0}")).format(candidate.get("best_station") or "?")
        advice = project_acquisition_advice(candidate)
        if advice is not None and advice.copy_name is not None:
            result = said(
                "EXPLOITER", translate(N_("miner à {0}, puis vendre ici : ")).format(advice.copy_name) + phrase
            )
            result["acquisition_target_phrase"] = phrase
            return result
        return said("EXPLOITER", phrase)
    phrase = (
        translate(N_("aucune vente exploitable connue dans ce système"))
        if mining
        else translate(N_("aucune activité cochée n'a de rendement connu ici"))
    )
    return said(
        "nothing",
        phrase,
        translate(NOTHING_WORD),
        translate(
            N_(
                "Rien à exploiter ici : aucune activité cochée n'a de rendement estimé dans ce "
                "système. « Mieux ailleurs » dit où aller quand une destination en a un."
            )
        ),
    )


def _synthesis_hold_section(
    soute: Mapping[str, Any],
    plan: Mapping[str, Any],
    selection: Mapping[str, Any] | None,
    *,
    lang: Lang,
    terms_code: str,
) -> Section:
    """Describe a received mining sale plan without inferring other cargo rewards."""
    section = Section(lang.tr("Soute : où vendre"), key="hold")
    restriction = sheet.market_selection_words(selection, lang=lang)
    if restriction:
        section.strong(restriction["text"])
        section.note(restriction["tip"])
    hold = soute.get("hold") or {}
    if hold:
        items = {item["commodity"]: item for item in plan.get("items") or []}
        rows: list[list[str]] = []
        for commodity, tons in sorted(hold.items(), key=lambda kv: (-kv[1], kv[0])):
            item = items.get(commodity) or {}
            best = item.get("best")
            if best:
                tags = station_tags(
                    best.get("pad"),
                    best.get("station_type"),
                    best.get("dist_ls"),
                    body=best.get("body"),
                    lang=lang,
                )
                expected = sheet.quote_mark(best)
                price = "-" if best.get("sell_price") is None else lang.num(best["sell_price"])
                station = best.get("station") or lang.tr("station inconnue")
                where = f"{station} ({tags}) " + lang.tr("{0} cr/t").format(expected + price)
                demand = "-" if best.get("demand") is None else lang.num(best["demand"])
                sellable = "-" if best.get("sellable") is None else lang.num(best["sellable"])
                if item.get("leftover"):
                    sellable += " " + lang.tr("(reste {0} t)").format(lang.num(item["leftover"]))
                merits = "-" if best.get("merits") is None else lang.num(best["merits"])
                if not best.get("fresh", True):
                    merits += " (" + lang.tr("fraîcheur du prix non confirmée") + ")"
            else:
                where, demand, sellable, merits = lang.tr("aucun acheteur retenu ici"), "-", "-", "-"
            rows.append(
                [marked_term("commodity", commodity, terms_code), lang.num(tons), where, demand, sellable, merits]
            )
        section.table(
            Table(
                (
                    lang.tr("Marchandise"),
                    "t",
                    lang.tr("Destination"),
                    lang.tr("Demande"),
                    lang.tr("Pris en compte (t)"),
                    lang.tr("Mérites ≈"),
                ),
                rows,
                numeric=frozenset({1, 3, 4, 5}),
                strong=frozenset({2}),
            )
        )
        section.strong(hold_line(soute, plan, lang=lang))
        if plan.get("items"):
            source = plan.get("source") or lang.tr("source non indiquée")
            section.note(lang.tr("Source du calcul minier (texte reçu) : {0}.").format(source))
            section.note(lang.tr("Ce calcul reprend les facteurs de l'évaluation, y compris son facteur de pénalité."))
        foreign = [
            f"{marked_term('commodity', item['commodity'], terms_code)} {lang.num(item['foreign'])} t"
            for item in plan.get("items") or []
            if item.get("foreign")
        ]
        if foreign:
            section.note(lang.tr("Quantités hors calcul minier de ce plan : {0}").format(", ".join(foreign)))
    else:
        section.p(hold_line(soute, plan, lang=lang))
    return section


def _surface_routes_table(
    routes: Sequence[Mapping[str, Any]], evidence: Mapping[str, Any], system: str | None, lang: Lang, code: str | None
) -> Table:
    """List each documented mineral's own site, ship, buyer and trip estimate."""
    ships = {item["fingerprint"]: item for item in evidence.get("mining_ship_options") or () if item.get("fingerprint")}
    rows = []
    for route in sorted(
        routes, key=lambda row: (row.get("merits_per_hour") is None, -(row.get("merits_per_hour") or 0))
    ):
        nominal = route.get("merits_per_hour")
        placement = recorded_ground_placement(route.get("ground_placement"), nominal)
        observed = route.get("ground_rigs")
        if placement and placement["low_rigs"] == placement["high_rigs"]:
            rigs = sheet.ground_placement_text(placement, nominal, lang, compact=True)
        elif placement:
            assumed = placement["rank_rigs"]
            rigs = lang.tr(N_("{0}–{1} · tri à {2}")).format(
                lang.num(placement["low_rigs"]),
                lang.num(placement["high_rigs"]),
                lang.num(assumed) if float(assumed).is_integer() else lang.decimal(assumed),
            )
        elif type(observed) is int and observed > 0:
            rigs = lang.ntr("{0} observée", "{0} observées", observed).format(lang.num(observed))
        else:
            rigs = lang.tr(N_("Placement inconnu"))
        score = lang.num(nominal) if nominal is not None else "—"
        if nominal is not None and route.get("score_confidence") in {"A", "B", "C"}:
            score += " " + route["score_confidence"]
        if placement and placement.get("low_rate") is not None and placement["low_rigs"] != placement["high_rigs"]:
            score += " · " + sheet.ground_placement_text(placement, nominal, lang, compact=True)
        source = route.get("source_system") or system
        site = body_short(route.get("site"), source)
        if source and source != system and site:
            site = lang.tr("{0} · {1}").format(source, site)
        fingerprint = route.get("ship_fingerprint")
        ship = ships.get(fingerprint) if fingerprint else route.get("ship")
        rows.append(
            [
                marked_term("commodity", route["commodity"], code),
                site or route.get("site") or "—",
                sheet._fleet_ship_name(ship, lang) if ship else "—",
                route.get("station") or "—",
                rigs,
                score,
            ]
        )
    return Table(
        (
            lang.tr("Marchandise"),
            lang.tr("Corps"),
            lang.tr("Vaisseau"),
            lang.tr("Station"),
            lang.tr("Foreuses"),
            lang.tr("Mérites/h"),
        ),
        rows,
        numeric=frozenset({4, 5}),
        key="ground_routes",
    )


def _synthesis_targets_section(
    candidate: Mapping[str, Any],
    evidence: Mapping[str, Any],
    rules: GameRules,
    exclusion: str | None,
    mining_stop: str | None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Section:
    """Render received mining options through one shared selection algorithm."""
    translate = lang.tr if lang is not None else lambda text: text
    code = (lang.code if terms_code is None else terms_code) if lang is not None else None
    targets = Section("Cibles ici, par mérites" if lang is None else lang.tr("Quoi miner ici"), key="targets_here")
    rate = ((candidate.get("merit_score") or {}).get("tons_per_hour") or {}).get("value")
    mining_available = _mining_candidate_available({**candidate, "evidence": evidence})
    ground_routes = evidence.get("ground_routes") or ()
    if exclusion or mining_stop:
        ground_routes = ()
    elif not mining_available:
        ground_routes = [route for route in ground_routes if route.get("merits_per_hour") is None]
    if ground_routes:
        targets.strong(translate(N_("Minerais relevés au sol")))
        targets.table(
            _surface_routes_table(ground_routes, evidence, candidate.get("system_name"), lang or i18n.lang("fr"), code)
        )
        if any(route.get("ground_placement") for route in ground_routes):
            targets.note(
                translate(
                    N_(
                        "La fourchette indique le revenu de la même rotation avec les deux placements envisagés. "
                        "Un gisement peut accueillir davantage de foreuses."
                    )
                )
            )
    options = [
        (site, o)
        for site, entry in (evidence.get("ring_options") or {}).items()
        for o in entry.get("options") or []
        if o.get("usable")
    ]
    if not options:
        # Without a named or measured ring, show the scored options and the rings each class makes eligible.
        system_name = candidate.get("system_name")
        rings = evidence.get("rings") or []

        def where(option: dict[str, Any]) -> str:
            names = [body_short(r, system_name) or r for r in fitting_rings(option, rings, rules)]
            return (
                ", ".join(names[:2]) + (" …" if len(names) > 2 else "")
                if names
                else translate(N_("anneau non désigné"))
            )

        options = [(o.get("site") or where(o), o) for o in evidence.get("alternatives") or [] if o.get("usable")]
    # les mérites par tonne au niveau de pénalités de ce système, comme la fiche et le score
    scale = float(((candidate.get("merit_score") or {}).get("penalty") or {}).get("value") or 1.0)

    # Every hourly rate belongs to its own qualified option; never compare it to a per-ton value.
    def admitted_rate(option: Mapping[str, Any]) -> float | None:
        value = option.get("merits_per_hour")
        return float(value) if option.get("rate_admitted") is True and value is not None else None

    options.sort(
        key=lambda pair: (
            admitted_rate(pair[1]) is None,
            -(admitted_rate(pair[1]) if admitted_rate(pair[1]) is not None else pair[1].get("merits_per_ton") or 0.0),
            -(pair[1].get("sell_price") or 0),
        )
    )
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, dict[str, Any]]] = []
    surveyed = {(route["commodity"], route.get("site")) for route in ground_routes}
    for site, o in options:  # une ligne par marchandise et anneau : la meilleure station seulement
        if (o["commodity"], site) in surveyed and o.get("method") == "planetary":
            continue
        if (o["commodity"], site) not in seen:
            seen.add((o["commodity"], site))
            unique.append((site, o))
    if exclusion or mining_stop:
        # un système exclu n'a pas de cible à promettre, même si ses anneaux ont des options ; un minage annulé ici
        # (carrier forteresse, acquisition) non plus
        unique = []
    if unique:
        rows = []
        # RES certain dans la zone du hotspot visé, pas seulement sur l'anneau
        res_by_ring = {(o.get("ring"), o.get("commodity")): o.get("res_class") for o in evidence.get("overlaps") or []}
        for site, o in unique[:4]:
            if o.get("measured"):
                if lang is None:
                    proof = f"mesuré {o['share']:.0%}" if o.get("share") is not None else "mesuré"
                else:
                    proof = (
                        lang.tr("mesuré {0}").format(
                            lang.tr("{0} %").format(lang.decimal(float(o["share"]) * 100, digits=0))
                        )
                        if o.get("share") is not None
                        else lang.tr("mesuré")
                    )
            elif o.get("hotspot"):
                proof = translate(N_("hotspot"))
            elif o.get("prior"):
                # l'ordre des cibles a priori suit prix × fréquence dans les astéroïdes (table communautaire)
                proof = (
                    f"a priori ~{float(o['prior']):.0%}"
                    if lang is None
                    else lang.tr("a priori ~{0}").format(
                        lang.tr("{0} %").format(lang.decimal(float(o["prior"]) * 100, digits=0))
                    )
                )
            else:
                proof = translate(N_("a priori"))
            if o.get("laser_hotspot_status") == "unknown":
                proof = (
                    translate(N_("{0} · hotspot à vérifier")).format(proof)
                    if o.get("measured") or (o.get("prior") and not o.get("hotspot"))
                    else translate(N_("hotspot à vérifier"))
                )
            overlap = res_by_ring.get((site, o["commodity"]))
            if overlap:
                proof += (
                    f" + {res_text(overlap)}"
                    if lang is None
                    else " + " + lang.tr("RES {0}").format(marked_term("site", overlap, code, short=True))
                )
            per_ton = None if o.get("merits_per_ton") is None else float(o["merits_per_ton"]) * scale
            value = admitted_rate(o)
            per_hour = "-" if value is None else fmt_merits(float(value)) if lang is None else lang.quantity(value)
            rows.append(
                [
                    marked_term("commodity", o["commodity"])
                    if lang is None
                    else marked_term("commodity", o["commodity"], code),
                    body_short(site, candidate.get("system_name")) or site,
                    f"{o.get('station') or '?'} ({o.get('pad') or '?'})",
                    "-" if per_ton is None else f"{per_ton:.0f}" if lang is None else lang.num(per_ton),
                    per_hour,
                    proof,
                ]
            )
        receipt = evidence.get("mining_basket_receipt")
        merit = candidate.get("merit_score") or {}
        factor = merit.get("merits_per_ton") or {}
        if (
            mining_available
            and isinstance(factor, Mapping)
            and type(factor.get("value")) in (int, float)
            and math.isfinite(factor["value"])
        ):
            number = (
                lang.decimal(float(factor["value"]), 2)
                if lang is not None
                else f"{float(factor['value']):.2f}".replace(".", ",")
            )
            detail = sheet._factor_source(dict(factor), lang=lang, terms_code=code)
            targets.note(translate(N_("Valeur retenue par le score : {0} mérites/t ; {1}.")).format(number, detail))
            if isinstance(receipt, Mapping) and receipt.get("reason") == "details_missing":
                targets.note(translate(N_("Certains détails du calcul sont indisponibles.")))
        if (
            isinstance(receipt, Mapping)
            and receipt.get("branch") == "historical"
            and receipt.get("state") in {"complete", "partial"}
            and mining_available
        ):
            context = [translate(N_("Estimation minière de l'évaluation : panier historique"))]
            address = receipt.get("source_address")
            source = evidence.get("acquisition_source")
            source_name = candidate.get("system_name") if candidate.get("system_address") == address else None
            if isinstance(source, Mapping) and source.get("address") == address:
                source_name = source.get("name") or source_name
            if source_name:
                context.append(
                    translate(
                        N_(
                            "Cette estimation reprend la composition de tes sessions à {0} ;"
                            " son lien avec le site et la méthode choisis n’est pas établi."
                        )
                    ).format(source_name)
                )
            else:
                context.append(translate(N_("Lien avec le site et la méthode choisis non établi.")))
            if receipt.get("summary_scope") == "family":
                context.append(translate(N_("Historique regroupé par famille de véhicule")))
            targets.note(" · ".join(context))
        elif not mining_available:
            targets.note(translate(N_("estimation du minage retenu indisponible")))
        elif "mining_basket_receipt" not in evidence and merit.get("merits_per_ton"):
            targets.note(translate(N_("Détail de ce calcul antérieur indisponible.")))
        targets.note(translate(N_("Les mérites/h ne sont affichés que pour les options évaluées séparément.")))
        targets.table(
            Table(
                (
                    translate(N_("Marchandise")),
                    translate(N_("Anneau")),
                    translate(N_("Station")),
                    translate(N_("Mérites/t")),
                    translate(N_("Mérites/h")),
                    translate(N_("Preuve")),
                ),
                rows,
                numeric=frozenset({3, 4}),
                highlight=frozenset({0}),
            )
        )
        if rate and mining_available:
            targets.note(_targets_note(candidate, rate) if lang is None else _targets_note(candidate, rate, lang=lang))
    else:
        if exclusion:
            targets.p(translate(N_("aucune : système écarté")))
        elif mining_stop:
            targets.p(
                f"aucune : {mining_stop_text(mining_stop)}"
                if lang is None
                else lang.tr("Le minage ne rapporte pas de mérites ici. Motif (texte reçu) : {0}.").format(
                    mining_stop_text(mining_stop)
                )
            )
        elif not ground_routes:
            targets.p(
                NO_TARGET
                if lang is None
                else Gap(
                    lang.tr("aucune option de vente utilisable connue dans ce système"),
                    NO_TARGET.key,
                    NO_TARGET.annotations,
                )
            )
    return targets


def synthesis(
    guide: dict[str, Any] | None,
    live: dict[str, Any] | None,
    rules: GameRules,
    top: dict[str, Any] | None = None,
    *,
    observed: bool = False,
    lang: Lang | None = None,
    terms_code: str | None = None,
    activity_rule_anchors: Mapping[str, str] | None = None,
) -> Document | None:
    """Summarise the current verdict, cargo, local targets and alternatives in other systems."""
    candidate = (guide or {}).get("candidate") or {}
    if not candidate:
        personal = (guide or {}).get("local_activities") or []
        evaluations = (guide or {}).get("local_activity_evaluations") or []
        doing = activities_section(
            {},
            local=personal,
            evaluations=evaluations,
            observed=observed,
            **({"lang": lang, "terms_code": terms_code} if lang is not None else {}),
        )
        if doing is None:
            return None
        return Document(
            name=N_("Synthèse"),
            status="",
            facts=[],
            sections=[
                doing,
                *local_activity_present.details(
                    personal, **({"lang": lang, "terms_code": terms_code} if lang is not None else {})
                ),
                *activity_scenario_present.details(
                    evaluations, **({"lang": lang, "terms_code": terms_code} if lang is not None else {})
                ),
            ],
            kind="synthesis",
        )
    live = live or {}
    evidence = candidate.get("evidence") or {}
    soute = hold_state(guide, live)
    hold = soute["hold"]
    plan = _known_sale_plan(guide, live)
    exclusion = exclusion_reason(candidate)
    mining_stop = mining_block(candidate)
    decided = (
        guide_verdict(guide, live, rules)
        if lang is None
        else guide_verdict(guide, live, rules, lang=lang, terms_code=terms_code)
    ) or {}
    # la synthèse garde les clés de verdict pour sa couleur ; sans verdict de minage (une autre activité, rien à
    # exploiter), le statut du système
    state = str(decided.get("state") or "?")
    if state not in VERDICT_LABELS:
        state = str(candidate.get("status") or "?")
    text = str(decided.get("text") or "")
    facts: list[Fact] = [
        Fact("verdict", "Verdict", text, strong=True, status_key=state if state in VERDICT_LABELS else "")
    ]
    potential = (
        potential_text(candidate) if lang is None else potential_text(candidate, lang=lang, terms_code=terms_code)
    )
    if potential and not exclusion:
        facts.append(
            Fact(
                "potential",
                _ui_literal(lang, N_("Potentiel ici")),
                potential,
                strong=True,
                gap_key=potential.key if isinstance(potential, Gap) else "",
            )
        )
    ignore = (
        low_value_cargo(candidate, hold, plan, rules)
        if lang is None
        else low_value_cargo(candidate, hold, plan, rules, lang=lang, terms_code=terms_code)
    )
    if ignore:
        facts.append(Fact("ignore", _ui_literal(lang, N_("À ignorer")), ignore, strong=True, tone="warn"))
    # l'état du suivi en direct prime sur celui de la dernière dérivation, plus ancien
    quay = live.get("quay_cargo") if live.get("quay_cargo") is not None else (guide or {}).get("quay_cargo")
    leftover = (
        quay_fact(quay or {}, hold) if lang is None else quay_fact(quay or {}, hold, lang=lang, terms_code=terms_code)
    )
    if leftover:
        facts.insert(1, Fact("quay", _ui_literal(lang, N_("Reliquat de raffinerie")), leftover))
    backlog = live.get("backlog_cargo") if live.get("backlog_cargo") is not None else (guide or {}).get("backlog_cargo")
    late = (
        backlog_fact(backlog or {}, hold)
        if lang is None
        else backlog_fact(backlog or {}, hold, lang=lang, terms_code=terms_code)
    )
    if late:
        facts.insert(1, Fact("backlog", _ui_literal(lang, N_("Rendu après soute pleine")), late))
    # chez la faction suivie, l'activité retenue gardée avec l'avertissement le porte juste sous le verdict : c'est ici
    # que le joueur est sur place, arme en main (décision 6)
    warning_args = (
        evidence,
        candidate.get("pp_activity"),
        candidate.get("controlling_power"),
        rules,
        str(candidate.get("best_activity") or ""),
    )
    if lang is None:
        warning = followed_warning(*warning_args)
    else:
        with rank_prose.structured():
            warning = followed_warning(*warning_args)
    if warning and not exclusion:
        value = warning
        if lang is not None:
            code = lang.code if terms_code is None else terms_code
            value = warning.render(lang, code) if isinstance(warning, Msg) else _here_text(warning, lang, code)
        facts.insert(1, Fact("followed", _ui_literal(lang, FOLLOWED_FACT), value, strong=True))
    facts.extend(
        cycle_facts((guide or {}).get("cycle"), rules)
        if lang is None
        else cycle_facts((guide or {}).get("cycle"), rules, lang=lang, terms_code=terms_code)
    )
    sections: list[Section] = []

    # la vente de ta soute, une seule table : celle de la synthèse et celle de la fiche (« Vendre ta
    # soute », que `emerit sheet` garde) réunies, la destination et son prix, la demande, ce qui s'y vend
    if lang is not None:
        hold_section = _synthesis_hold_section(
            soute,
            plan,
            (guide or {}).get("market_selection"),
            lang=lang,
            terms_code=lang.code if terms_code is None else terms_code,
        )
    else:
        hold_section = Section("Soute : où vendre", key="hold")
        restriction = sheet.market_selection_words((guide or {}).get("market_selection"))
        if restriction:
            hold_section.strong(restriction["text"])
            hold_section.note(restriction["tip"])
        if hold:
            items = {item["commodity"]: item for item in plan.get("items") or []}
            rows: list[list[str]] = []
            for commodity, tons in sorted(hold.items(), key=lambda kv: (-kv[1], kv[0])):
                item = items.get(commodity) or {}
                best = item.get("best")
                if best:
                    tags = station_tags(
                        best.get("pad"), best.get("station_type"), best.get("dist_ls"), body=best.get("body")
                    )
                    expected = sheet.quote_mark(best)
                    where = f"{best['station']} ({tags}) {expected}{fmt_merits(best['sell_price'])} cr/t"
                    demand = fmt_merits(best.get("demand")) if best.get("demand") is not None else "-"
                    sellable = str(best.get("sellable") if best.get("sellable") is not None else "-")
                    if item.get("leftover"):
                        sellable += f" (reste {item['leftover']})"
                    merits = fmt_merits(best.get("merits")) + ("" if best.get("fresh", True) else " (prix ancien)")
                else:
                    where, demand, sellable, merits = "aucun acheteur accessible ici", "-", "-", "-"
                rows.append([marked_term("commodity", commodity), str(tons), where, demand, sellable, merits])
            hold_section.table(
                Table(
                    ("Marchandise", "t", "Destination", "Demande", "Vendable (t)", "Mérites ≈"),
                    rows,
                    numeric=frozenset({1, 3, 4, 5}),
                    strong=frozenset({2}),
                )
            )
            hold_section.strong(hold_line(soute, plan) if lang is None else hold_line(soute, plan, lang=lang))
            if plan.get("items"):
                # d'où viennent les mérites de la table (la fiche le disait sous la sienne)
                hold_section.note(
                    f"Mérites ≈ : {plan.get('source') or 'loi des mérites'}, bonus et vulnérabilité compris, pénalités"
                    " non comptées."
                )
            foreign = [
                f"{marked_term('commodity', item['commodity'])} {item['foreign']} t"
                for item in plan.get("items") or []
                if item.get("foreign")
            ]
            if foreign:
                hold_section.note("Minerai extrait ailleurs, vendu ici sans mérites : " + ", ".join(foreign))
        else:
            hold_section.p(hold_line(soute, plan) if lang is None else hold_line(soute, plan, lang=lang))
    sections.append(hold_section)
    personal = (guide or {}).get("local_activities") or []
    evaluations = (guide or {}).get("local_activity_evaluations") or []
    doing = activities_section(
        candidate,
        exclusion,
        local=personal,
        evaluations=evaluations,
        observed=observed,
        activity_rule_anchors=activity_rule_anchors,
        **({"lang": lang, "terms_code": terms_code} if lang is not None else {}),
    )
    if doing is not None:  # ce que chaque activité vaut ICI : c'est la première ligne qui donne le verdict
        sections.append(doing)

    sections.append(
        _synthesis_targets_section(candidate, evidence, rules, exclusion, mining_stop, lang=lang, terms_code=terms_code)
    )

    marks = (
        landmarks(guide, candidate, top, rules)
        if lang is None
        else landmarks(guide, candidate, top, rules, lang=lang, terms_code=terms_code)
    )
    if marks is not None:
        sections.append(marks)
    sections.extend(
        local_activity_present.details(
            personal, **({"lang": lang, "terms_code": terms_code} if lang is not None else {})
        )
    )
    sections.extend(
        activity_scenario_present.details(
            evaluations, **({"lang": lang, "terms_code": terms_code} if lang is not None else {})
        )
    )
    return Document(
        name="Synthèse",
        status=state,
        facts=facts,
        sections=sections,
        kind="synthesis",
    )


def _targets_note(candidate: dict[str, Any], rate: float, *, lang: Lang | None = None) -> str:
    """Explain column scope and identify the score's values as assessment references."""
    merit = candidate.get("merit_score") or {}
    key = (merit.get("tons_per_hour") or {}).get("source") or ""
    source = SOURCE_LABELS.get(key, "?") if lang is None else score_source_label(key, lang=lang) or "?"
    translate = lang.tr if lang is not None else lambda text: text
    number = lang.num if lang is not None else lambda value: f"{value:.0f}"
    parts = [
        translate(N_("débit retenu : {0} t/h ({1})")).format(number(rate), source),
        translate(N_("demande prise en compte")),
    ]
    penalty = merit.get("penalty") or {}
    if not penalties_apply(candidate):
        parts.append(
            "pénalités de déstabilisation sans objet ici" if lang is None else lang.tr("pénalités sans objet ici")
        )
    elif penalty.get("value") is not None:
        parts.append(
            "pénalités comptées" if lang is None else lang.tr("facteur de pénalité renseigné dans l’évaluation")
        )
    elif penalty.get("source") == "site":
        parts.append(
            "pénalités comprises dans la mesure"
            if lang is None
            else lang.tr("pénalités signalées comme comprises dans la mesure locale ; facteur séparé inconnu")
        )
    else:
        parts.append(
            "pénalités non comptées"
            if lang is None
            else lang.tr("facteur de pénalité inconnu : aucun ajustement séparé dans Mérites/t")
        )
    loop = merit.get("loop_share")
    if loop and float(loop) < 1.0:
        parts.append(
            f"{float(loop):.0%} du temps en minage"
            if lang is None
            else lang.tr("{0} du temps en minage").format(
                lang.tr("{0} %").format(lang.decimal(float(loop) * 100, digits=0))
            )
        )
    explanation = translate(
        N_(
            "Les mérites/t concernent la vente indiquée. Les mérites/h ne valent pas une mesure du rendement"
            " du seul minerai ou de cet anneau. « Preuve » renseigne la présence du minerai."
        )
    )
    return explanation + " " + translate(N_("Références de l'évaluation : {0}.")).format(", ".join(parts))


def quay_fact(
    quay: Mapping[str, int],
    hold: Mapping[str, int],
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str | None:
    """Describe dockside refinery output still carried, capped by the current known inventory."""
    parts: list[str] = []
    for commodity, tons in sorted(quay.items(), key=lambda kv: (-kv[1], kv[0])):
        held = min(int(tons), int(hold.get(commodity) or 0))
        if held > 0:
            if lang is None:
                parts.append(f"{commodity_name(commodity)} : {held} t sorties de la raffinerie à quai")
            else:
                parts.append(
                    lang.ntr(
                        "{0} : {1} t sortie de la raffinerie à quai",
                        "{0} : {1} t sorties de la raffinerie à quai",
                        held,
                    ).format(
                        marked_term("commodity", commodity, lang.code if terms_code is None else terms_code),
                        str(held),
                    )
                )
    if not parts:
        return None
    if lang is not None:
        return lang.tr(" ; ").join(parts) + lang.tr(
            ", sans mérite. C'est ce qui dépassait la soute : vends-le pour les crédits plutôt que"
            " de lui garder la place de minerai payant."
        )
    return (
        " ; ".join(parts) + ", sans mérite. C'est ce qui dépassait la soute : vends-le pour les crédits plutôt que"
        " de lui garder la place de minerai payant."
    )


def backlog_fact(
    backlog: Mapping[str, int],
    hold: Mapping[str, int],
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str | None:
    """Describe approximate refinery output after a full hold, limited to goods still carried."""
    parts: list[str] = []
    for commodity, tons in sorted(backlog.items(), key=lambda kv: (-kv[1], kv[0])):
        held = min(int(tons), int(hold.get(commodity) or 0))
        if held > 0:
            if lang is None:
                parts.append(f"{commodity_name(commodity)} : ≈ {held} t rendues par la raffinerie après soute pleine")
            else:
                parts.append(
                    lang.ntr(
                        "{0} : ≈ {1} t rendue par la raffinerie après soute pleine",
                        "{0} : ≈ {1} t rendues par la raffinerie après soute pleine",
                        held,
                    ).format(
                        marked_term("commodity", commodity, lang.code if terms_code is None else terms_code),
                        str(held),
                    )
                )
    if not parts:
        return None
    if lang is not None:
        return lang.tr(" ; ").join(parts) + lang.tr(
            ", sans mérite. Fais de la place avant que la soute soit pleine : la raffinerie n'aura"
            " alors rien en retard à rendre."
        )
    return (
        " ; ".join(parts) + ", sans mérite. Fais de la place avant que la soute soit pleine : la raffinerie n'aura"
        " alors rien en retard à rendre."
    )


def activities_section(
    candidate: dict[str, Any],
    exclusion: str | None = None,
    *,
    local: Sequence[Mapping[str, Any]] = (),
    evaluations: Sequence[Mapping[str, Any]] = (),
    observed: bool = False,
    lang: Lang | None = None,
    terms_code: str | None = None,
    activity_rule_anchors: Mapping[str, str] | None = None,
) -> Section | None:
    """Une ligne par activité ici : ce qu'elle rapporte à l'heure, d'où vient le chiffre, et si elle est cochée.

    La synthèse disait ce que vaut le système, jamais ce que vaut CHAQUE façon d'y jouer : avec sept activités
    chiffrées, la comparaison devait descendre dans le guide."""
    translate = lang.tr if lang is not None else tr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    if exclusion and not local and not evaluations:
        return None  # un système exclu n'a rien à promettre, activité par activité non plus
    ticked = candidate.get("chosen_activities")
    scores = sorted(
        candidate.get("activity_scores") or [],
        key=lambda s: (is_chosen(s, ticked), s.get("merits_per_hour") is not None, s.get("merits_per_hour") or 0.0),
        reverse=True,
    )
    if not scores and not local and not evaluations:
        return None
    section = Section(
        translate(N_("Activités ici"))
        if any("automatic" in item for item in evaluations)
        else translate(N_("Activités ici, par mérites/h"))
        if local or evaluations
        else _ui_literal(lang, "Activités ici, par mérites/h"),
        key="activities",
    )
    if local or evaluations:
        section.strong(
            translate(N_("Évaluations locales et repères personnels — hors classement"))
            if evaluations
            else translate(N_("Repères personnels — hors classement"))
        )
        section.table(
            Table(
                (
                    translate(N_("Activité")),
                    translate(N_("Estimation"))
                    if any("automatic" in item for item in evaluations)
                    else translate(N_("Lecture (mérites/h)")),
                    translate(N_("Nature et effort")),
                    translate(N_("Conditions et origine du chiffre")),
                )
                if evaluations
                else (
                    translate(N_("Activité")),
                    translate(N_("Repère (mérites/h)")),
                    translate(N_("Confiance")),
                    translate(N_("Conditions et origine du chiffre")),
                ),
                local_activity_present.rows(local, evaluations=evaluations, lang=lang, terms_code=code),
                numeric=frozenset({1}),
                strong=frozenset({0}),
                key="local_activities",
            )
        )
        section.note(
            translate(N_("Les repères personnels restent locaux : ils ne changent pas le classement ni le bandeau."))
        )
    if exclusion or not scores:
        return section
    if local:
        section.strong(translate(N_("Évaluation des destinations")))
    rows = [
        [
            str(s.get("label") or s.get("key") or "?") + tick_suffix(s, ticked)
            if lang is None
            else sheet.activity_name(s, lang=lang, terms_code=code)
            + tick_suffix(
                s,
                ticked,
                lang=lang,
                terms_code=code,
                part_text=lambda key: sheet.marked_term("activity", key, code, short=True),
            ),
            fmt_merits(s["merits_per_hour"]) if s.get("merits_per_hour") is not None else "-",
            str(s.get("confidence") or "-"),
            " ".join(part for part in (sheet.activity_detail(s), option_role_text(s)) if part)
            if lang is None
            else " ".join(
                part
                for part in (
                    sheet.activity_detail(s, lang=lang, terms_code=code),
                    option_role_text(s, lang=lang),
                )
                if part
            ),
        ]
        for s in scores
    ]
    anchors = activity_rule_anchors or {}
    section.table(
        Table(
            tuple(
                _ui_literal(lang, column_msgid)
                for column_msgid in (N_("Activité"), N_("Mérites/h"), N_("Conf."), N_("D'où vient le chiffre"))
            ),
            rows,
            numeric=frozenset({1}),
            strong=frozenset({0}),
            cell_anchors={
                (i, 3): anchors[score["key"]] for i, score in enumerate(scores) if score.get("key") in anchors
            },
        )
    )
    note = N_(
        "Le verdict du bandeau et le rendement estimé ici sont ceux de la première ligne cochée. Les activités non"
        " cochées sont là pour dire ce qu'elles vaudraient : coche-les dans « Ce que j'évalue » de l'écran"
        " Destinations pour qu'elles comptent."
    )
    if observed:
        section.note(
            translate(N_("Le conseil pour ce système et son rendement estimé suivent la première ligne cochée."))
            + " "
            + translate(
                N_(
                    "Les activités non cochées sont des estimations : coche-les dans « Ce que j’évalue »"
                    " de l’écran Destinations pour qu’elles comptent."
                )
            )
        )
        return section
    section.note(
        translate(N_("Dans le tableau d'évaluation ci-dessus, la première ligne cochée donne le verdict du bandeau."))
        + " "
        + translate(N_("Les autres activités de ce tableau suivent « Ce que j'évalue » de l'écran Destinations."))
        if local
        else _ui_literal(lang, note)
    )
    return section


_SYNTHESIS_SESSION_WORDS = Nn_(" sur {0} session", " sur {0} sessions")


def potential_text(candidate: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """Present this system's estimate, preserving an owned missing-score reason."""
    value = candidate.get("merits_per_hour_est")
    if value is None:
        rate = (candidate.get("merit_score") or {}).get("tons_per_hour") or {}
        missing = rate.get("detail") if rate.get("value") is None else None
        if missing:
            reason = (
                rank_prose.render(
                    missing, rank_prose.RankProseContext(lang, terms_code if terms_code is not None else lang.code)
                )
                if lang is not None and rank_prose.is_owned(missing)
                else str(missing)
            )
        else:
            reason = _ui_literal(lang, N_("prix retenu ou débit manquant"))
        return Gap(_ui_literal(lang, N_("pas de score : {0}")).format(reason), "score")
    text = _ui_literal(lang, N_("≈ {0} mérites/h estimés, confiance {1}")).format(
        fmt_merits(value if type(value) is int else float(value), lang=lang), candidate.get("score_confidence") or "?"
    )
    if candidate.get("system_factor") is not None:
        text += (
            f", taux {rate_text(candidate)}"
            if lang is None
            else lang.tr(", multiplicateur {0}").format(rate_text(candidate, lang=lang))
        )
    return text


def landmarks(
    guide: dict[str, Any] | None,
    candidate: dict[str, Any],
    top: dict[str, Any] | None,
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Section | None:
    """Name the measured reference and the player's leading destination separately."""
    section = Section(_ui_literal(lang, N_("Repères")), key="landmarks")
    record = best_loop_text(guide) if lang is None else best_loop_text(guide, lang=lang)
    if record:
        section.p(_ui_literal(lang, N_("Ton record : {0}")).format(record))
    theirs = (top or {}).get("merits_per_hour_est")
    if top and theirs is not None and top.get("system_address") != candidate.get("system_address"):
        distance = top.get("distance_ly")
        status = (
            status_label(top.get("status") or "?")
            if lang is None
            else status_label(top.get("status") or "?", ui_lang=lang)
        )
        estimate = estimate_text(top) if lang is None else estimate_text(top, lang=lang)
        line = _ui_literal(lang, N_("En tête de tes destinations : {0} ({1}), {2}")).format(
            top.get("system_name"), status, estimate
        )
        if distance is not None:
            number = f"{float(distance):.0f}" if lang is None else fmt_merits(float(distance), lang=lang)
            line += _ui_literal(lang, N_(", {0} AL du départ")).format(number)
        if valid_snapshot_time(top.get("ranking_snapshot_at")) and valid_snapshot_time(
            top.get("evaluation_snapshot_at")
        ):
            line += _ui_literal(lang, N_(" · classement du {0}, évaluation du {1} · actualité non garantie")).format(
                _fmt_moment(top["ranking_snapshot_at"], lang=lang),
                _fmt_moment(top["evaluation_snapshot_at"], lang=lang),
            )
        note = table_note(top, top.get("table")) if lang is None else table_note(top, top.get("table"), lang=lang)
        if note:
            line += f". {note}"
        if better_elsewhere(candidate, top, rules) is not None:
            section.strong(line)
        else:
            section.p(line)
    return section if section.blocks else None


def best_loop_text(guide: dict[str, Any] | None, *, lang: Lang | None = None) -> str | None:
    """Show the received reference loop first, then its mining-only rate and local comparison."""
    loops = (guide or {}).get("best_loops") or []
    if not loops:
        return None
    best = loops[0]
    text = _loop_text(best) if lang is None else _loop_text(best, lang=lang)
    here = ((guide or {}).get("best_loops_here") or [None])[0]
    if here and here.get("session_id") != best.get("session_id"):
        mine = here.get("measured_per_hour") or here.get("mining_per_hour")
        reference = best.get("measured_per_hour") or best.get("mining_per_hour")
        share = float(mine) / float(reference) if reference else None
        text += _ui_literal(lang, N_(" ; ta meilleure boucle ici : {0} en boucle")).format(fmt_merits(mine, lang=lang))
        if share is not None:
            text += _ui_literal(lang, N_(" ({0} du record)")).format(
                f"{share:.0%}" if lang is None else lang.pct(share, digits=0)
            )
    return text


def _loop_text(loop: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Keep the loop, mining-only rate and observation date under their original owners."""
    system = loop.get("star_system") or "?"
    where = body_short(loop.get("body_name"), system) or loop.get("body_name") or system
    if loop.get("measured_per_hour") is not None:
        text = _ui_literal(lang, N_("{0} mérites/h en boucle sur {1} ({2})")).format(
            fmt_merits(loop["measured_per_hour"], lang=lang), where, system
        )
        text += _ui_literal(lang, N_(", {0} pendant le minage seul")).format(
            fmt_merits(loop.get("mining_per_hour"), lang=lang)
        )
        if loop.get("mined_share") is not None:
            share = float(loop["mined_share"])
            text += _ui_literal(lang, N_(" ({0} du temps)")).format(
                f"{share:.0%}" if lang is None else lang.pct(share, digits=0)
            )
    else:
        text = _ui_literal(lang, N_("{0} mérites/h au minage sur {1} ({2})")).format(
            fmt_merits(loop.get("mining_per_hour"), lang=lang), where, system
        )
    if loop.get("started_at"):
        text += _ui_literal(lang, N_(", le {0}")).format(trials.fmt_stamp(loop["started_at"], lang=lang))
    return text


def cycle_facts(
    cycle: dict[str, Any] | None,
    rules: GameRules | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[Fact]:
    """Present received cycle counters and distinguish mining from game-open time."""
    cycle = cycle or {}
    if not (cycle.get("merits") or cycle.get("play_seconds") or cycle.get("mining_seconds")):
        return []
    points = cycle.get("control_points")
    text = _ui_literal(lang, N_("cycle {0} : +{1} mérites depuis le jeudi 07:00 UTC")).format(
        cycle.get("cycle"), fmt_merits(cycle.get("merits"), lang=lang)
    )
    if cycle.get("mined_merits"):
        tons = cycle.get("sold_tons") or 0
        text += _ui_literal(lang, N_(", dont {0} par le minerai ({1} t vendues)")).format(
            fmt_merits(cycle["mined_merits"], lang=lang), tons if lang is None else lang.num(tons)
        )
    tail = []
    if cycle.get("rank") is not None:
        rank = cycle["rank"] if lang is None else lang.num(cycle["rank"])
        tail.append(_ui_literal(lang, N_("rang {0}")).format(rank))
    if cycle.get("total_merits") is not None:
        tail.append(_ui_literal(lang, N_("≈ {0} mérites")).format(fmt_merits(cycle["total_merits"], lang=lang)))
    if tail:
        text += (" ; " if lang is None else lang.tr(SEMICOLON)) + ", ".join(tail)
    if points:
        if lang is None:
            text += f" ; {fmt_merits(points)} points de déstabilisation apportés"
            if cycle.get("undermining_merits"):
                text += f" par {fmt_merits(cycle['undermining_merits'])} mérites de déstabilisation"
        else:
            effect = sheet.marked_term(
                "effect", "undermining", terms_code if terms_code is not None else lang.code, inline=True
            )
            text += lang.tr(" ; {0} points de contrôle apportés en {1}").format(fmt_merits(points, lang=lang), effect)
            if cycle.get("undermining_merits"):
                text += lang.tr(" par {0} mérites de {1}").format(
                    fmt_merits(cycle["undermining_merits"], lang=lang), effect
                )
    facts = [Fact("cycle", _ui_literal(lang, N_("Cycle")), text)]
    parts: list[str] = []
    if cycle.get("mining_seconds"):
        mining = _ui_literal(lang, N_("minage {0}")).format(trials.fmt_duration(int(cycle["mining_seconds"])))
        count = cycle.get("mining_sessions") or 0
        mining += (
            f" sur {count} session(s)"
            if lang is None
            else lang.ntr(*_SYNTHESIS_SESSION_WORDS, count).format(lang.num(count))
        )
        if cycle.get("loop_seconds"):
            mining += _ui_literal(lang, N_(", de la session à la vente {0}")).format(
                trials.fmt_duration(int(cycle["loop_seconds"]))
            )
            if cycle.get("loop_merits_per_hour"):
                mining += _ui_literal(lang, N_(" ({0} mérites/h)")).format(
                    fmt_merits(cycle["loop_merits_per_hour"], lang=lang)
                )
        parts.append(mining)
    if cycle.get("play_seconds"):
        parts.append(
            _ui_literal(lang, N_("jeu ouvert {0} depuis le début du cycle, pauses comprises")).format(
                trials.fmt_duration(int(cycle["play_seconds"]))
            )
        )
    if parts:
        separator = " ; " if lang is None else lang.tr(SEMICOLON)
        facts.append(Fact("time", _ui_literal(lang, N_("Temps")), separator.join(parts)))
    return facts


def _sale_plan_rows(plan: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Une ligne par marchandise de ta soute : où la vendre ici et pour combien de mérites, puis le total."""
    rows: list[tuple[str, str, str]] = []
    items = plan.get("items") or []
    for item in items:
        best = item.get("best")
        name = commodity_name(item["commodity"])
        if not best:
            rows.append(("Vendre", BAD, f"{name} {item['tons']} t : aucun acheteur accessible dans ce système"))
            continue
        text = (
            f"{name} {item['tons']} t → {best['station']}"
            f" ({station_tags(best.get('pad'), best.get('station_type'), best.get('dist_ls'), body=best.get('body'))})"
            f" {sheet.quote_mark(best)}"
            f"{fmt_merits(best['sell_price'])} cr/t,"
            f" demande {fmt_merits(best['demand'])} : ≈ {fmt_merits(best['merits'])} mérites"
        )
        expected = sale_price_adjustment(best)
        if best.get("sibling_price"):
            text += " · " + sheet._price_text(best)
        elif expected:
            text += " ; " + expected_price_text(expected)
        if item.get("leftover"):
            text += f" ; reste {item['leftover']} t au-delà de la demande"
        if item.get("foreign"):
            text += f" ; {item['foreign']} t extraites ailleurs, sans mérites ici"
        if not best.get("fresh"):
            text += " ; prix ancien"
        rows.append(("Vendre", INFO, text))
    if items:
        stations = plan.get("stations") or []
        total = f"total ≈ {fmt_merits(plan.get('total_merits'))} mérites pour {plan.get('total_tons')} t"
        if len(stations) > 1:
            total += f", {len(stations)} stations : {', '.join(stations)}"
        elif plan.get("note"):
            total += f" ; {plan['note']}"
        rows.append(("Vendre", INFO, total + f" ({plan.get('source')})"))
    return rows


# --- écran Ici : en-tête, bandeau de verdict, bilan, relevés (« Ici : le verdict d'abord ») -----------------------

# glyphe de la pastille de statut : le mot suit toujours, jamais la couleur seule
STATUS_GLYPHS = {"recommandable": "✓", "à vérifier": "?", "exclu": "⊘"}
# ce que tu fais dans le système, d'après l'effet que l'évaluation lui a trouvé (`pp_activity`)
DOING_WORDS = {
    "undermining": N_("ici tu déstabilises"),
    "reinforcement": N_("ici tu renforces"),
    "acquisition": N_("ici tu acquiers"),
}
# ton du bandeau (rôle de couleur de `theme`) des états qui n'ont pas de clé de statut
BANNER_TONES = {"activity": "ok", "nothing": "muted", "unevaluated": "muted"}
# activités qui se jouent sur un site d'extraction : la note de RES ne sert qu'à elles
RES_ACTIVITIES = frozenset({MINING_ACTIVITY, "bounty_hunting"})


def _signed_percent(value: float, *, lang: Lang | None = None) -> str:
    """« −35 % », « +25 % » : le signe moins typographique, l'espace insécable du français."""
    sign = "+" if value > 0 else "−" if value < 0 else ""
    suffix = " %" if (i18n.interface() if lang is None else lang).source else "%"
    return f"{sign}{abs(value) * 100:.0f}" + suffix


def here_line(
    c: Mapping[str, Any], power: str | None, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """Describe the system owner, the scored activity and its applied modifier, the controlling faction and the
    population. Infer ownership from the scored Powerplay effect when it is known. Otherwise use the reported
    power.
    """
    translate = tr if lang is None else lang.tr
    code = lang.code if lang is not None and terms_code is None else terms_code
    state = c.get("powerplay_state")
    owner = c.get("controlling_power")
    words = (terms.term("pp_state", state) if lang is None else terms.term("pp_state", state, code)) if state else ""
    parts: list[str] = []
    doing = c.get("pp_activity")
    mine = doing == "reinforcement" or (doing != "undermining" and bool(owner) and owner == power)
    if owner and mine:
        parts.append(
            translate(N_("Système de ta puissance ({0})")).format(words)
            if words
            else translate(N_("Système de ta puissance"))
        )
    elif owner:
        parts.append(
            translate(N_("Système tenu par {0} ({1})")).format(owner, words)
            if words
            else translate(N_("Système tenu par {0}")).format(owner)
        )
    elif state == "Unoccupied":
        parts.append(translate(N_("Système inoccupé")))
    else:
        parts.append(translate(N_("État Powerplay inconnu")))
    if doing in DOING_WORDS:
        effects = [translate(DOING_WORDS[doing])]
        bonus = float(c.get("bonus") or 0.0)
        if bonus:
            percent = _signed_percent(bonus) if lang is None else _signed_percent(bonus, lang=lang)
            effects.append(translate(N_("mérites {0}")).format(percent))
        vulnerability = float(c.get("vulnerability") or 1.0)
        if doing == "undermining" and vulnerability != 1.0:
            multiplier = _times(vulnerability) if lang is None else _times(vulnerability, lang=lang)
            effects.append(translate(N_("vente de minerai {0}")).format(multiplier))
        if doing == "undermining" and c.get("focused"):
            # le bonus de la ligne (« mérites +40 % ») est celui de la cible Powerplay de ta puissance, relevée
            # aujourd'hui : nommée, avec son viseur, jamais confondue avec tes cibles ★ et ☆
            effects.append(translate(N_("{0} aujourd'hui")).format(focus_name(power, translate, mark=True)))
        parts.append(", ".join(effects))
    if c.get("controlling_faction"):
        parts.append(translate(N_("{0} contrôle")).format(c["controlling_faction"]))
    if c.get("population"):
        population = (
            population_text(int(c["population"])) if lang is None else population_text(int(c["population"]), lang=lang)
        )
        parts.append(translate(N_("{0} hab.")).format(population))
    return " · ".join(parts)


HERE_POINT_WORDS = Nn_("{0} point", "{0} points")


def _here_text(value: Any, lang: Lang, terms_code: str) -> str:
    """Project only an explicitly owned leaf; free text keeps its native conversion."""
    return (
        rank_prose.render(value, rank_prose.RankProseContext(lang, terms_code))
        if rank_prose.is_owned(value)
        else str(value)
    )


def here_header(
    guide: Mapping[str, Any] | None,
    live: Mapping[str, Any] | None,
    power: str | None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> dict[str, Any]:
    """Zone A de l'écran Ici : le nom, la pastille de statut (glyphe, mot, points restants à confirmer), la ligne en
    clair et son infobulle (le contexte Powerplay complet), la sorte de cible du système."""
    translate = tr if lang is None else lang.tr
    code = lang.code if lang is not None and terms_code is None else terms_code
    candidate = (guide or {}).get("candidate") or {}
    if guide and candidate:
        status = str(candidate.get("status") or "")
        checklist = []
        if status == "à vérifier":
            if lang is None:
                checklist = checks.points(candidate)
            else:
                with rank_prose.structured():
                    checklist = checks.points(candidate)
        label = status_label(status) if lang is None else status_label(status, ui_lang=lang)
        chip = f"{STATUS_GLYPHS.get(status, '?')} {label}"
        if checklist:
            count = len(checklist)
            ui = i18n.interface() if lang is None else lang
            separator = " : " if lang is None or lang.source else ": "
            number = integer_text(count) if lang is None else integer_text(count, lang=lang)
            chip += separator + ui.ntr(*HERE_POINT_WORDS, count).format(number)
            # les points tels que la zone E les écrit : sans la commande de terminal qu'ils citaient
            tip = (
                translate(N_("À confirmer sur place :"))
                + "\n"
                + "\n".join(
                    f"☐ {item.display if lang is None else _here_text(item.display, lang, code)}" for item in checklist
                )
            )
        elif status == "exclu":
            tip = (
                exclusion_reason(candidate) if lang is None else exclusion_reason(candidate, lang=lang, terms_code=code)
            ) or ""
        else:
            verified = [
                str(item) if lang is None else _here_text(item, lang, code)
                for item in (candidate.get("evidence") or {}).get("verified") or []
            ]
            tip = (
                (translate(N_("Vérifié par toi :")) + "\n" + "\n".join(f"✓ {item}" for item in verified))
                if verified
                else ""
            )
        return {
            "name": str(candidate.get("system_name") or (guide or {}).get("system_name") or "?"),
            "status": status,
            "chip": chip,
            "chip_tip": tip,
            "line": here_line(candidate, power)
            if lang is None
            else here_line(candidate, power, lang=lang, terms_code=code),
            # l'état Powerplay de la ligne dans l'autre client (décision 3), puis le contexte de l'évaluation
            "line_tip": "\n\n".join(
                part
                for part in (
                    (
                        terms.tip("pp_state", candidate.get("powerplay_state"))
                        if lang is None
                        else terms.tip("pp_state", candidate.get("powerplay_state"), code, translate=lang.tr)
                    )
                    if candidate.get("powerplay_state")
                    else "",
                    context_text(candidate) if lang is None else context_text(candidate, code, ui_lang=lang),
                )
                if part
            ),
            "target": (guide or {}).get("target"),
            "known": True,
        }
    if live and live.get("star_system"):
        return {
            "name": str(live["star_system"]),
            "status": None,
            "chip": translate(N_("système non évalué")),
            "chip_tip": "",
            "line": "",  # la raison est dite une fois, dans le bandeau
            "line_tip": "",
            "target": None,
            "known": True,
        }
    # sans système, la phrase d'attente est celle de l'écran vide (`here_empty`), dite une fois, sous l'en-tête
    return {
        "name": translate(N_("Aucun système")),
        "status": None,
        "chip": "",
        "chip_tip": "",
        "line": "",
        "line_tip": "",
        "target": None,
        "known": False,
    }


def unevaluated_banner(reason: str) -> dict[str, Any]:
    """Le bandeau d'un système sans évaluation : « Système non évalué » et la raison."""
    word = tr(UNEVALUATED_WORD)
    return {
        "state": "unevaluated",
        "word": word,
        "phrase": reason,
        "text": f"{word} : {reason}",
        "help": reason,
        "ring": None,
        "detail": "",
        "tone": BANNER_TONES["unevaluated"],
        "merits_per_hour": None,
        "confidence": None,
        "yield_text": "",
        "yield_tip": "",
        "warning": "",
        "sale": None,
        "hold": None,
        "elsewhere": None,
        "past": "",
    }


def sale_summary(plan: Mapping[str, Any] | None) -> dict[str, str] | None:
    """Summarize the sale plan for the current hold. The tooltip reproduces the buyer, mineral and quantity from
    each Sell action.
    """
    items = (plan or {}).get("items") or []
    if not items:
        return None
    goods = ", ".join(f"{commodity_name(item['commodity'])} {integer_text(item['tons'])} t" for item in items)
    stations = (plan or {}).get("stations") or []
    buyers = [item["best"] for item in items if item.get("best")]
    if not buyers:
        text = (
            tr("Vendre : {0}, aucun acheteur parmi les marchés conservés").format(goods)
            if (plan or {}).get("unavailable") == "excluded"
            else tr("Vendre : {0}, aucun acheteur accessible dans ce système").format(goods)
        )
    else:
        if len(stations) == 1:
            best = buyers[0]
            tags = station_tags(best.get("pad"), best.get("station_type"), best.get("dist_ls"), body=best.get("body"))
            where = f"{stations[0]} ({tags})"
        else:
            where = ", ".join(stations) or str(buyers[0].get("station") or "?")
        total = amount_text((plan or {}).get("total_merits"))
        text = tr("Vendre : {0} → {1}, ≈ {2} mérites").format(goods, where, total)
    tip = "\n".join(line for _label, _state, line in _sale_plan_rows(dict(plan or {})))
    restriction = sheet.market_selection_words((plan or {}).get("market_selection"))
    if restriction:
        text = restriction["text"] + " · " + text
        tip = restriction["tip"] + "\n" + tip
    return {"text": text, "tip": tip}


def retained_sale(candidate: Mapping[str, Any]) -> dict[str, str] | None:
    """Sans minerai en soute : la vente que l'évaluation retient ici (marchandise, prix, station, teneur), le site et
    les hotspots en infobulle, comme l'ancien sous-titre de l'écran."""
    commodity = candidate.get("best_commodity")
    if not commodity:
        return None
    evidence = candidate.get("evidence")
    evidence = evidence if isinstance(evidence, Mapping) else {}
    label = (
        N_("Vente indicative : {0} {1} cr/t à {2}")
        if sheet.sale_quote_is_indicative(candidate, evidence)
        else N_("Vente retenue : {0} {1} cr/t à {2}")
    )
    text = tr(label).format(
        commodity_name(str(commodity)),
        amount_text(candidate.get("best_sell_price")),
        candidate.get("best_station") or "?",
    )
    tips = []
    if candidate.get("site_summary"):
        tips.append(tr("Site : {0}").format(candidate["site_summary"]))
    activities = candidate.get("activity_scores")
    safe_activities = [a for a in activities if isinstance(a, Mapping)] if isinstance(activities, (list, tuple)) else []
    safe_candidate = {**candidate, "evidence": evidence, "activity_scores": safe_activities}
    spots = hotspot_summary(safe_candidate)
    if spots:
        tips.append(tr("Hotspots : {0}").format(spots))
    restriction = candidate_market_selection(safe_candidate, include_origins=False)
    if restriction:
        text = restriction["text"] + " · " + text
        tips.insert(0, restriction["tip"])
    return {"text": text, "tip": "\n".join(tips)}


def first_clause(text: str) -> str:
    """Le début d'une phrase d'évaluation, jusqu'à ses premiers deux-points ou point-virgule : « 372 mérites par kill en
    déstabilisation » de « 372 mérites par kill en déstabilisation : unité 59,6 (…) ; par rang : … », la dérivation
    restant en infobulle."""
    cut = len(text)
    for separator in (" : ", " ; "):
        found = text.find(separator)
        if 0 < found < cut:
            cut = found
    return text[:cut]


def valid_snapshot_time(stamp: Any) -> bool:
    """Require an explicitly received, timezone-aware capture time."""
    if type(stamp) is not str:
        return False
    try:
        value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return value.tzinfo is not None and value.utcoffset() is not None
    except (ValueError, OverflowError):
        return False


def _fmt_moment(stamp: Any, *, lang: Lang | None = None) -> str:
    """Present the received ranking time in the same local timezone as before."""
    try:
        local = parse_timestamp(str(stamp)).astimezone()
    except (TypeError, ValueError):
        return "?"
    ui = i18n.interface() if lang is None else lang
    template = tr("{0} à {1}") if lang is None else lang.tr("{0} à {1}")
    return template.format(ui.day_month(local), local.strftime("%H:%M"))


def table_note(fresh: Mapping[str, Any], table: Mapping[str, Any] | None, *, lang: Lang | None = None) -> str:
    """Explain a received ranking disagreement without recomputing either value."""
    if not table:
        return ""
    translate = tr if lang is None else lang.tr
    if table.get("market_selection_pending"):
        return translate(
            N_("Le classement affiché précède le choix de marché enregistré ; son recalcul local est demandé.")
        )
    theirs, mine = table.get("merits_per_hour_est"), fresh.get("merits_per_hour_est")
    same_value = (theirs is None and mine is None) or (
        theirs is not None and mine is not None and round(float(theirs)) == round(float(mine))
    )
    if (
        same_value
        and table.get("score_confidence") == fresh.get("score_confidence")
        and table.get("status") == fresh.get("status")
    ):
        return ""
    value = (
        translate(N_("≈ {0} mérites/h, confiance {1}")).format(
            amount_text(float(theirs))
            if lang is None
            else fmt_merits(theirs if type(theirs) is int else float(theirs), lang=lang),
            table.get("score_confidence") or "?",
        )
        if theirs is not None
        else translate(N_("pas de score"))
    )
    moment = (
        _fmt_moment(table.get("generated_at")) if lang is None else _fmt_moment(table.get("generated_at"), lang=lang)
    )
    status = (
        status_label(str(table.get("status") or "?"))
        if lang is None
        else status_label(str(table.get("status") or "?"), ui_lang=lang)
    )
    return translate(N_("La table des Destinations du {0} disait : {1}, {2} ; elle se recalcule à son rythme.")).format(
        moment, value, status
    )


def _hold_known(live: Mapping[str, Any]) -> bool:
    """Whether a total or usable inventory is known; composition can still be unknown with a known total."""
    return live.get("cargo_count") is not None or (live.get("hold_known") is not False and bool(live.get("hold")))


def hold_summary(guide: Mapping[str, Any] | None, live: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Own the current ship and vehicle inventory, including losses tied to this sortie only."""
    if not live:
        return None
    soute = hold_state(guide, live)
    vehicle = live.get("vehicle") or {}
    if not _hold_known(live):
        text = tr("Soute inconnue (inventaire non lu)")
        tip = tr("Ni l'inventaire ni le nombre de tonnes à bord ne sont encore lus dans tes journaux.")
    elif soute["capacity"] is not None or soute["cargo_count"] is not None or vehicle.get("capacity"):
        if soute["known"] is False:
            text = tr(HOLD_CONTENTS_UNKNOWN).format(soute["cargo_count"])
        elif soute["held"]:
            text = tr("{0} t de minerai").format(soute["held"])
        elif soute["cargo_count"] is not None:
            text = tr("Soute vide ({0} drones)").format(soute["drones"])
        else:
            text = tr("Soute vide de minerai")
        if soute["free"] is not None:
            text += " · " + tr("{0} t libres sur {1}").format(soute["free"], soute["capacity"])
        tip = hold_line(soute, _known_sale_plan(guide, live))
    else:
        return None
    vehicle_ejected = 0
    if vehicle.get("capacity"):
        count = vehicle.get("count")
        current = tr("Rhino {0}/{1} t").format(int(count) if count is not None else "?", vehicle["capacity"])
        vehicle_ejected = sum(int(v) for v in (vehicle.get("ejected") or {}).values())
        if vehicle_ejected:
            current += " · " + tr("{0} t larguées").format(vehicle_ejected)
        text += " · " + current
        tip += "\n" + current
    known = _hold_known(live)
    return {
        "text": text,
        "tip": tip,
        "used": soute["cargo_count"] if known else None,
        "capacity": soute["capacity"] if known else None,
        "full": bool(soute["full"]) if known else False,
        "vehicle_ejected": vehicle_ejected,
        "vehicle_session_started_at": vehicle.get("session_started_at") if vehicle_ejected else None,
    }


ACQUISITION_COPY = N_("Copier le nom")
ACQUISITION_COPY_TIP = N_("Copier le nom du système où miner : {0}")
ACQUISITION_STALE = N_("Conseil calculé le {0} UTC · non actualisé, nouvelle évaluation attendue.")


def acquisition_mining_advice(
    guide: Mapping[str, Any] | None, decided: Mapping[str, Any]
) -> AcquisitionMiningAdvice | None:
    """Attach the selected support to mining advice, never to a live observation or another activity."""
    candidate = (guide or {}).get("candidate") or {}
    if decided.get("state") not in {"EXPLOITER", "NEXT"} or not mining_ticked(candidate):
        return None
    return project_acquisition_advice(candidate, generated_at=(guide or {}).get("generated_at"))


def acquisition_stale_text(advice: AcquisitionMiningAdvice) -> str:
    """Date the advice calculation; the source's observation date is not present in this evidence."""
    return tr(ACQUISITION_STALE).format(utc_stamp_text(advice.generated_at))


def here_banner(
    guide: Mapping[str, Any] | None,
    live: Mapping[str, Any] | None,
    rules: GameRules,
    top: Mapping[str, Any] | None = None,
    row: Mapping[str, Any] | None = None,
    rigs: Any = None,
    *,
    now: datetime | None = None,
    position_age: float | None = None,
    observed: bool = False,
) -> dict[str, Any] | None:
    """Zone B de l'écran Ici, le bandeau de verdict, lu dans ce que l'évaluation a déjà calculé : le verdict
    (`guide_verdict`, le même que la synthèse), le rendement estimé et sa confiance (le score retenu), le plan de vente
    de ta soute (celui de la fiche) ou la vente retenue, la jauge de soute, l'avertissement de juridiction et
    « Mieux ailleurs » (`better_elsewhere`, la règle de la ligne « Ailleurs »). None sans système du tout ; pour un
    système que rien n'évalue, « Système non évalué » et la raison. `live` : l'état en direct si tu es dans le système
    affiché, sinon None. `top` : la première ligne de l'écran Destinations, évaluée à l'instant quand elle a pu l'être
    (`table` : ce que la table en disait) ; `row` : la ligne de la table pour le système affiché, pour dire quand elle
    diffère de l'évaluation d'à l'instant ; `rigs` : dans le Rhino, la portée de tes foreuses (`ground.RigRange`, D229),
    dite sur sa ligne (`rigs`, `rig_range_line`) quand tu es dans le système affiché."""
    rig_line = rig_range_line(rigs, now, position_age=position_age) if live else None
    hold = hold_summary(guide, live)
    if guide is None:
        if live and live.get("star_system"):
            return {
                **unevaluated_banner(tr("ta position n'a pas d'adresse de système dans tes journaux")),
                "rigs": rig_line,
                "hold": hold,
            }
        return None
    candidate = (guide or {}).get("candidate") or {}
    decided = guide_verdict(guide, live, rules)
    if decided is None:
        return {**unevaluated_banner(tr("aucune évaluation connue pour ce système")), "rigs": rig_line, "hold": hold}
    state = str(decided["state"])
    exclusion = exclusion_reason(candidate)
    value = None if exclusion else candidate.get("merits_per_hour_est")
    confidence = candidate.get("score_confidence")
    note = table_note(candidate, row)
    restriction = candidate_market_selection(candidate)
    if value is not None:
        yield_text = tr("≈ {0} mérites/h · confiance {1}").format(amount_text(float(value)), confidence or "?")
        if restriction:
            yield_text = restriction["text"] + " · " + yield_text
        yield_tip = "\n".join(
            t for t in (potential_text(dict(candidate)), CONFIDENCE_HELP.get(confidence or ""), note) if t
        )
        if restriction:
            yield_tip = restriction["tip"] + "\n" + yield_tip
    elif exclusion:
        yield_text, yield_tip = "", ""
    else:
        yield_text, yield_tip = tr("pas de score"), "\n".join(t for t in (potential_text(dict(candidate)), note) if t)
    plan = _known_sale_plan(guide, live)
    sale = sale_summary(plan)
    if sale is None and state != "EXCLU" and mining_ticked(candidate) and not mining_block(candidate):
        sale = retained_sale(candidate)
    warning = ""
    if not exclusion:
        warning = (
            followed_warning(
                candidate.get("evidence") or {},
                candidate.get("pp_activity"),
                candidate.get("controlling_power"),
                rules,
                str(candidate.get("best_activity") or ""),
            )
            or ""
        )
    advice = acquisition_mining_advice(guide, decided)
    fragment = decided.get("acquisition_target_phrase")
    phrase = (
        fragment
        if advice is not None and advice.copy_name is not None and isinstance(fragment, str)
        else str(decided["phrase"])
    )
    activity_display = ((candidate.get("evidence") or {}).get("activity_display") or {}).get(
        candidate.get("best_activity")
    )
    lead = warning.removesuffix(".")
    if not exclusion and state == "activity" and isinstance(activity_display, Mapping):
        warning = str(activity_display.get("warning") or "")
        if isinstance(activity_display.get("body"), str):
            phrase = activity_display["body"]
    elif warning and state == "activity" and phrase.startswith(lead):
        # l'activité retenue porte déjà l'avertissement en tête de son détail : il ne se dit qu'une fois, sur sa ligne
        phrase = phrase[len(lead) :].lstrip(" ;.") or phrase
    detail = ""
    if state == "activity":
        # la réponse d'abord : le nom de l'activité (le mot) et son rendement (à côté), puis le début de « d'où vient
        # le chiffre » ; la dérivation entière passe en infobulle
        short = first_clause(phrase)
        if short != phrase:
            detail = phrase
        phrase = short
    elsewhere = None
    better = better_elsewhere(candidate, top, rules)
    if better is not None:
        parts = [
            str(better["name"] or "?"),
            tr("≈ {0} mérites/h (confiance {1})").format(
                amount_text(better["merits_per_hour"]), better["confidence"] or "?"
            ),
        ]
        if better["distance_ly"] is not None:
            parts.append(tr("{0} AL du départ").format(amount_text(float(better["distance_ly"]))))
        if better["mine"] is not None:
            parts.append(tr("contre ≈ {0} ici").format(amount_text(better["mine"])))
        if valid_snapshot_time((top or {}).get("ranking_snapshot_at")) and valid_snapshot_time(
            (top or {}).get("evaluation_snapshot_at")
        ):
            parts.append(
                tr("classement du {0}, évaluation du {1} · actualité non garantie").format(
                    _fmt_moment(top["ranking_snapshot_at"]), _fmt_moment(top["evaluation_snapshot_at"])
                )
            )
        rule = tr(
            "La première ligne de ton écran Destinations (ton filtre et ton tri), autre que ce système et non écartée,"
            " évaluée lors du calcul local : elle s'annonce quand elle fait au moins {0} de mieux qu'ici"
            " (marge `next_margin`),"
            " ou quand ici n'a pas de rendement. La distance part du départ de l'écran Destinations."
        ).format(f"{rules.verification.next_margin * 100:.0f}" + (" %" if i18n.interface().source else "%"))
        tips = [rule, table_note(top or {}, (top or {}).get("table"))]
        elsewhere = {
            "address": better["address"],
            "name": better["name"],
            "text": tr("Mieux ailleurs : {0}").format(" · ".join(parts)),
            "tip": "\n".join(t for t in tips if t),
            # rien à exploiter ici, ou ici à éviter : c'est la réponse, en avant
            "strong": state in ("nothing", "EXCLU"),
        }
    # le verdict sur l'anneau, quand un autre l'emporte (VENDRE, une autre activité) : en direct, celui de l'anneau où
    # tu es ; sinon celui de la fiche, sur l'anneau de ton dernier drop (G-I-32, G-I-62). La fiche ne le redit plus :
    # le bandeau le garde en infobulle de sa phrase
    past = ""
    decided_text = str(decided["text"])
    live_ring = decided.get("ring") or {}
    sheet_ring = (guide or {}).get("verdict") or {}
    if live_ring.get("text") and str(live_ring["text"]) != decided_text:
        past = tr("Sur l'anneau où tu es : {0}").format(live_ring["text"])
    elif not live_ring and sheet_ring.get("text") and str(sheet_ring["text"]) != decided_text:
        template = (
            tr("Sur l'anneau de ton dernier drop : {0}")
            if live
            else tr("Au dernier passage, sur l'anneau de ton dernier drop : {0}")
        )
        past = template.format(sheet_ring["text"])
    return {
        **decided,
        **({"observed": True} if observed else {}),
        "phrase": phrase,
        "detail": detail,
        "past": past,
        "tone": BANNER_TONES.get(state) or status_tone(state),
        # le rendement estimé ici (le score retenu, None pour un système écarté) et sa confiance
        "merits_per_hour": None if value is None else float(value),
        "confidence": None if value is None else confidence,
        "yield_text": yield_text,
        "yield_tip": yield_tip,
        "warning": warning,
        "sale": sale,
        "hold": hold,
        "elsewhere": elsewhere,
        "rigs": rig_line,
        "acquisition_advice": advice,
    }


OBSERVED_ACTION_LABELS = {
    "MiningRefined": N_("Raffinage"),
    "ProspectedAsteroid": N_("Prospection"),
    "LaunchDrone": N_("Drone lancé"),
    "MarketBuy": N_("Achat"),
    "ColonisationContribution": N_("Livraison au chantier"),
    "MarketSell": N_("Vente"),
    "Bounty": N_("Prime acquise"),
    "ShipTargeted": N_("Scan complet"),
    "DataScanned": N_("Scan de données"),
    "HoloscreenHacked": N_("Piratage"),
    "CommitCrime": N_("Meurtre"),
    "PowerplayDeliver": N_("Livraison"),
    "SellExplorationData": N_("Remise de données"),
    "MultiSellExplorationData": N_("Remise de données"),
    "SellOrganicData": N_("Remise biologique"),
    "SearchAndRescue": N_("Remise de sauvetage"),
    "MissionCompleted": N_("Mission terminée"),
    "RedeemVoucher": N_("Bon encaissé"),
    "FactionKillBond": N_("Récompense de combat"),
    "CapShipBond": N_("Récompense de combat"),
    "CommunityGoalReward": N_("Récompense d’objectif"),
}


def observed_banner(
    received: observed_activity.Snapshot, address: int | None, now: datetime, *, allow_unlocated: bool = False
) -> dict[str, Any]:
    """Compose bounded received facts; never consult a guide, database or mutable business object."""
    ui = i18n.interface()
    actions = observed_activity.matching_actions(received, address, allow_unlocated=allow_unlocated)
    word = tr("Aucune action identifiée")
    phrase = tr("La dernière observation reçue ne permet pas d’identifier une action pour cette fiche.")
    limit = tr("Une consigne ou un réglage ne prouve pas une activité en cours.")
    tone = "muted"
    if len(actions) > 1:
        word = tr("Ordre des actions inconnu")
        phrase = tr("Plusieurs actions à {0} · source : journaux").format(
            f"{ui.date_time(actions[0].at, seconds=True)} UTC"
        )
        phrase += " · " + fmt_ago(now, actions[0].at.isoformat(), lang=ui)
        limit = tr("Impossible de déterminer leur ordre à cette date.")
    elif actions:
        action = actions[0]
        word = tr("Don de crédits") if action.admission == "donations" else tr(OBSERVED_ACTION_LABELS[action.event])
        facts = []
        if action.quantity is not None:
            if action.commodity:
                facts.append(tr("{0} t de {1}").format(amount_text(action.quantity), commodity_name(action.commodity)))
            else:
                facts.append(tr("Quantité : {0}").format(amount_text(action.quantity)))
        elif action.commodity:
            facts.append(commodity_name(action.commodity))
        if action.credits is not None:
            facts.append(tr("Valeur : {0} Cr").format(amount_text(action.credits)))
        facts.append(f"{ui.date_time(action.at, seconds=True)} UTC")
        facts.append(fmt_ago(now, action.at.isoformat(), lang=ui))
        phrase = " · ".join(facts)
        limit = tr("Action ponctuelle · gain en mérites inconnu · source : journaux")
        if not received.current(address):
            limit = tr(
                "Historique · lien avec la situation actuelle inconnu · gain en mérites inconnu · source : journaux"
            )
        else:
            tone = "accent"
        if action.context.address is None:
            limit += " · " + tr("aucun système indiqué pour cette action")
    if not received.complete:
        limit += " · " + tr("informations partielles")
    hold = None
    context, cargo = received.context, received.cargo
    if context.address == address and received.cargo_current:
        used, capacity = cargo.count, context.capacity
        line = tr("Cargaison : {0} t").format(amount_text(used)) if used is not None else tr("Cargaison inconnue")
        if cargo.at is not None:
            line += f" · {ui.date_time(cargo.at)} UTC"
        if capacity is not None:
            line += " · " + tr("capacité : {0} t").format(amount_text(capacity))
        if cargo.contents is None:
            line += " · " + tr("contenu non détaillé")
        if used is not None and capacity is not None and used > capacity:
            line += " · " + tr("relevés incompatibles")
            capacity = None
        hold = {
            "text": line,
            "tip": line,
            "used": used,
            "capacity": capacity,
            "full": used is not None and capacity is not None and capacity > 0 and used >= capacity,
        }
    return {"word": word, "phrase": phrase, "limit": limit, "tone": tone, "hold": hold}


def merits_text(
    merits: Mapping[str, int],
    cp: Mapping[str, float],
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    control_units: bool = False,
) -> str:
    """Render merit kinds with an optional captured interface and client context."""
    ui = i18n.interface() if lang is None else lang
    units = {"control_units": True} if control_units else {}
    if lang is None:
        return share.merits_line(merits, cp, ui, display=True, numbers=ui, **units)
    client = ui.code if terms_code is None else terms_code
    return share.merits_line(merits, cp, ui, display=True, numbers=ui, terms_code=client, **units)


def here_summary(
    data: Mapping[str, Any],
    danger: str | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> dict[str, Any]:
    """Compose the complete local recap while preserving canonical calls without a context."""
    prose = {} if lang is None else {"lang": lang, "terms_code": lang.code if terms_code is None else terms_code}
    formats = {} if lang is None else {"lang": lang}
    translate = tr if lang is None else lang.tr
    tip = here_activity_html(data, danger, **prose)
    blank = {"total": "", "lines": [], "last": "", "tip": tip}
    if data.get("address") is None:
        return {**blank, "empty": translate(N_("en attente d'un système"))}
    system = data.get("system")
    if not system:
        return {**blank, "empty": translate(N_("rien ici sur la période"))}
    total = int(system.get("total_merits") or 0)
    ui = i18n.interface() if lang is None else lang
    lines: list[str] = []
    merits = merits_text(system.get("merits") or {}, system.get("cp") or {}, control_units=True, **prose)
    if merits:
        lines.append(html.escape(merits, quote=False))
    # ta part du compteur du système (`emerit.tracking`), une estimation d'après tes mérites (29/09/2026)
    lines.extend(
        html.escape(line, quote=False) for line in track_view.here_share_lines(system, data.get("period"), **formats)
    )
    faction_parts: list[str] = []
    faction = data.get("faction")
    work = share.work_html(system.get("faction") or {}, str(faction) if faction else None, danger, ui)
    if faction and work:
        faction_parts.append(ui.tr("{0} : {1}").format(f"<b>{html.escape(str(faction), quote=False)}</b>", work))
    if system.get("faction_present") and system.get("influence") is not None:
        influence = translate(N_("influence {0}")).format(_influence_text(float(system["influence"]), **formats))
        delta = system.get("influence_delta")
        if delta is not None and abs(float(delta)) >= 0.0005:
            influence += f" ({ui.pts(float(delta), signed=True)})"
        faction_parts.append(html.escape(influence, quote=False))
    if faction_parts:
        lines.append(" · ".join(faction_parts))
    last = (
        translate(N_("dernière action {0}")).format(_local_moment(system["last_at"], **formats))
        if system.get("last_at")
        else ""
    )
    return {
        "total": _merits_total_words(total, _thousands(total, **formats), **formats),
        "lines": lines,
        "last": last,
        "tip": tip,
        "empty": "",
    }


def readings_state(
    c: Mapping[str, Any],
    *,
    in_system: bool,
    activities: Sequence[str] | frozenset[str],
    now: datetime,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> dict[str, Any]:
    """Present readings under an optional captured UI/client context.

    Without an explicit language, retain the canonical packet and call shape.
    Urgency and form eligibility keep their existing owners.
    """
    offered = penalty_form_offered(c)
    entered = bool(c.get("ssp") or c.get("bfp"))
    if lang is None:
        info = penalties_info_text(dict(c), now)
        penalties = tr("Pénalités de déstabilisation : {0}").format(info) if offered else info
    else:
        client = terms_code if terms_code is not None else lang.code
        info = penalties_info_text(dict(c), now, lang=lang, terms_code=client)
        penalties = (
            lang.tr(N_("Pénalités de {0} : {1}")).format(effect_word("undermining", terms_code=client), info)
            if offered
            else info
        )
    useful = bool(RES_ACTIVITIES & set(activities))
    rings = bool(ring_choices(dict(c)))
    translate = tr if lang is None else lang.tr
    if useful and rings:
        res = res_notes_text(dict(c)) if lang is None else res_notes_text(dict(c), lang=lang, terms_code=terms_code)
    elif useful:
        res = translate(N_("anneaux inconnus : la note sera possible après un scan"))
    else:
        res = translate(N_("sans objet : ni le minage ni la chasse aux primes ne sont cochés"))
    res_label = translate(N_("Site d'extraction : {0}")).format(res)
    result = {
        "penalties_offered": offered,
        "penalties_entered": entered,
        "penalties_stale": offered and not entered and bool(c.get("stale_penalties")),
        "urgent": offered and not entered and in_system,
        "res_offered": useful and rings,
        "res_text": res,
        "summary": " · ".join((penalties, res_label)),
    }
    if lang is not None:
        result["res_label"] = res_label
    return result


def default_target_kind(squadron: Mapping[str, Any] | None) -> str:
    """La sorte de cible qu'un geste simple crée (décision 9) : d'escadron quand un escadron est connu (le nom relevé
    dans tes journaux ou saisi dans les réglages), perso sinon ; la faction seule ne fait pas un escadron."""
    state = squadron or {}
    return "squad" if not state.get("declared_absent_at") and str(state.get("name") or "").strip() else "perso"


def squadron_unknown(squadron: Mapping[str, Any] | None) -> bool:
    """Neither a named squadron nor a declaration of absence has been received."""
    return default_target_kind(squadron) == "perso" and not (squadron or {}).get("declared_absent_at")


# --- écran Ici, zone E : « À faire ici » -----------------------------------------------------------------------------

# les trois groupes, dans l'ordre de lecture : ce que tu fais sur place, ce qu'Emerit obtient seul, ce qui est fait
TASK_GROUPS: tuple[tuple[str, str], ...] = (
    ("todo", N_("À faire par toi, sur place")),
    ("waiting", N_("En attente de données (automatique)")),
    ("done", N_("Fait")),
)
# la colonne d'état dit qui agit
TASK_WHO = {"todo": N_("toi"), "waiting": N_("Emerit"), "done": N_("fait")}
TASK_WHO_HELP = {
    "todo": N_("À faire par toi, sur place."),
    "waiting": N_("Emerit l'obtient seul : à la prochaine collecte, ou pendant que tu restes dans le système."),
    "done": N_("Fait, d'après tes journaux et tes relevés."),
}
TASK_GLYPHS = {DONE: "✓", TODO: "☐", WAIT: "…", BAD: "✗", INFO: "·"}
TASK_TONES = {DONE: "ok", TODO: "text", WAIT: "warn", BAD: "danger", INFO: "muted"}
# les libellés des lignes, traduits à l'affichage ; ceux de la routine de la fiche (`sheet.routine_items`) reprennent
# ceux des lignes en direct qui font la même chose
CARRIER_TASK = "Porte-vaisseaux de forteresse"  # la ligne du porte-vaisseaux, le terme du client français (D222)
TASK_LABELS = {
    "Honk FSS": N_("Honk FSS"),
    "Présence après le honk": N_("Présence après le honk"),
    "Porte-vaisseaux de forteresse": N_("Porte-vaisseaux de forteresse"),
    "Drop sur le RES": N_("Drop sur le RES"),
    "Prospection": N_("Prospection"),
    "Gisements au sol": N_("Gisements au sol"),
    "Session de minage": N_("Session de minage"),
    "Dernière vente": N_("Dernière vente"),
    "Raffinerie": N_("Raffinerie"),
    "Mérites par tonne": N_("Mérites par tonne"),
    "Note de RES": N_("Note de RES"),
}
ROUTINE_TASKS = {
    "honk": ("Honk FSS", "carrier"),
    "drop": ("Drop sur le RES", "drop"),
    "prospect": ("Prospection", "prospect"),
    "ground": ("Gisements au sol", "prospect"),
    "sell": ("Mérites par tonne", "sell"),
    "res_note": ("Note de RES", "res_note"),
}
# Deux lignes qui disent la même chose n'en font qu'une : une mesure en direct l'emporte sur le point de la liste de
# l'évaluation, qui l'emporte sur une ligne en direct encore à faire, puis sur la routine de la fiche ; les autres
# passent dans son infobulle
LIVE_RANK, CHECK_RANK, LIVE_TODO_RANK, ROUTINE_RANK = 0, 1, 2, 3
FOLDED_KINDS = frozenset({"carrier", "prospect"})
# Les points de la liste de l'évaluation qu'Emerit comble seul par la collecte (un dump Spansh du système) : la consigne
# dit le geste sur place qui les apporte tout de suite, jamais une commande de terminal. La collecte n'est promise que
# quand elle est vraiment en route (`here_tasks`, `collect`) : sinon le point est à faire par toi, avec son seul geste.
# Gestures are selected by the producer's key, independently of the point's wording.
CHECK_GESTURES: Mapping[str, tuple[str, str]] = {
    "stations": (
        N_("Emerit les récupère à la prochaine collecte, ou amarre-toi ici"),
        N_("amarre-toi ici"),
    ),
    "orders": (
        N_("Emerit les récupère à la prochaine collecte, ou amarre-toi à une station du système"),
        N_("amarre-toi à une station du système"),
    ),
    "ring_class": (
        N_("Emerit la récupère à la prochaine collecte, ou scanne l'anneau sur place"),
        N_("scanne l'anneau sur place"),
    ),
    "bodies": (
        N_("Emerit les récupère à la prochaine collecte, ou fais un scan FSS sur place"),
        N_("fais un scan FSS sur place"),
    ),
    "powerplay": (
        N_("Emerit le récupère à la prochaine collecte, ou saute dans le système"),
        N_("saute dans le système : ton journal donne son état"),
    ),
}
AUTOMATIC_GESTURE = N_("Emerit le récupère à la prochaine collecte")
MANUAL_GESTURE = N_("à relever sur place")
# pourquoi rien ne viendra seul (`AppEngine.collection_state`), dans l'infobulle d'un point à faire par toi
COLLECT_WHY = {
    "off": N_(
        "Collecte automatique coupée (hors ligne, ou enrichissement désactivé) : rien ne viendra seul pour ce système."
    ),
    "done": N_("Emerit a déjà relu ce système sur Spansh pendant la session : la donnée n'y est pas."),
    "none": N_("Aucune collecte de ce système n'est en route."),
}
COLLECT_QUEUED_HELP = N_("Une collecte de ce système est demandée (Spansh) : elle passe dès que sa tâche le permet.")
NO_TARGET = Gap("aucune option de vente utilisable connue dans ce système", "no_target")
MARKET_GESTURE = N_("marchés : Emerit les récupère à la prochaine collecte, ou amarre-toi à une station du système")
MARKET_ONSITE = N_("marchés : amarre-toi à une station du système")
SCORE_GESTURE = N_(
    "chiffré dès qu'une activité cochée a un rendement connu ici ; pour le minage, un prix retenu (marché d'une station"
    " du système) et un débit (ta première session de minage ici)"
)
# Ce qui manque pour chiffrer le système, tel que la fiche et la synthèse le disent : (phrase du document, sorte, ce que
# l'écran Ici en écrit, le geste quand la collecte vient, le geste sur place). Mêmes phrases, déplacées, sans la
# commande de terminal.
GAP_RULES: Mapping[str, tuple[str, str, str, str]] = {
    "rings": (
        "rings",
        N_("Anneaux : inconnus"),
        N_("Emerit les récupère à la prochaine collecte, ou scanne le système sur place (FSS)"),
        N_("scanne le système sur place (FSS)"),
    ),
    "stations": (
        "stations",
        N_("Aucune station connue"),
        N_("stations et pads : Emerit les récupère à la prochaine collecte, ou amarre-toi ici"),
        N_("stations et pads : amarre-toi ici"),
    ),
    "no_order": (
        "orders",
        N_("Aucun ordre exploitable connu : rien à retenir pour l'évaluation."),
        MARKET_GESTURE,
        MARKET_ONSITE,
    ),
    "no_buy_order": (
        "orders",
        N_("Aucun ordre d'achat connu ici pour ce qui est présent dans le système"),
        MARKET_GESTURE,
        MARKET_ONSITE,
    ),
    "no_target": (
        "orders",
        N_("aucune option de vente utilisable connue dans ce système"),
        MARKET_GESTURE,
        MARKET_ONSITE,
    ),
    "score": (
        "score",
        N_("pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit"),
        SCORE_GESTURE,
        SCORE_GESTURE,
    ),
}
# ce que les zones de l'écran Ici portent déjà, retiré des documents avant rendu (un propriétaire par information) :
# le statut (pastille de A et rendement de B), la liste à confirmer (E), le verdict (B), l'avertissement de
# juridiction (B), la routine sur place (E)
SHEET_OWNED_FACTS = frozenset({"status", "checklist", "verdict"})
SYNTHESIS_OWNED_FACTS = frozenset({"verdict", "followed"})
SHEET_OWNED_SECTIONS = frozenset({"todo"})
POTENTIAL_FACT = "potential"


@dataclass(frozen=True, slots=True)
class GroundTaskAction:
    """A captured local-reading destination, independent of translated task prose."""

    system_address: int | None
    system_name: str
    body_name: str | None
    external: bool = False

    def describe(self) -> dict[str, Any]:
        """Compose one visible link and its adjacent destination or unavailability."""
        context = self.body_name or ""
        if self.external:
            support = tr("Système d'appui : {0}").format(self.system_name or "–")
            context = " · ".join(part for part in (context, support) if part)
        if self.system_address is None:
            context = " · ".join(
                part for part in (context, tr("L'adresse du système d'appui n'est pas connue.")) if part
            )
        return {
            "action": "open_ground",
            "system_address": self.system_address,
            "system_name": self.system_name,
            "body_name": self.body_name,
            "text": tr("Au sol") + " ›",
            "context": context,
            "tip": tr("Ouvrir la facette Au sol : {0}").format(self.body_name or self.system_name or "–"),
        }


@dataclass(frozen=True, slots=True)
class GroundAccess:
    """A local-reading action, or the visible reason its observed identity is incomplete or inconsistent."""

    action: GroundTaskAction | None
    reason: str = ""


def _ground_access_address(value: Any) -> int | None:
    """Accept a positive system address without truncating floats or accepting booleans."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        address = int(value)
    except (ValueError, OverflowError):
        return None
    return address if address > 0 else None


def _ground_access_name(value: Any) -> str:
    """Keep complete observed names, without inventing them from other fields."""
    return value.strip() if isinstance(value, str) else ""


def session_ground_access(
    live: Mapping[str, Any] | None, rules: GameRules, *, lang: Lang | None = None
) -> GroundAccess | None:
    """Read the displayed Rhino session's own body, including a closed historical session."""
    session = (live or {}).get("session")
    if not isinstance(session, Mapping) or not rules.rhino.mines(session.get("vehicle")):
        return None
    address = _ground_access_address((live or {}).get("system_address"))
    translate = tr if lang is None else lang.tr
    if address is None:
        return GroundAccess(None, translate(N_("Au sol indisponible : système inconnu")))
    body = _ground_access_name(session.get("body_name"))
    if not body:
        return GroundAccess(None, translate(N_("Au sol indisponible : corps incertain")))
    name = _ground_access_name((live or {}).get("star_system"))
    return GroundAccess(GroundTaskAction(address, name, body))


def rig_ground_access(
    snapshot: Mapping[str, Any] | None,
    sortie: Mapping[str, Any] | None,
    status: SurfaceStatus | None,
    shown_address: int | None,
    system_name: str | None,
    rules: GameRules,
) -> GroundAccess | None:
    """Capture the visible range's body only when its visit, sortie and position agree.

    Range calculation and visibility stay with the caller. Age and geometry do not prevent reading
    existing observations, including after recovery; the in-game target never supplies an identity.
    """
    if not sortie or not rules.rhino.mines(sortie.get("vehicle")):
        return None
    address = _ground_access_address(sortie.get("system_address"))
    observed_address = _ground_access_address((snapshot or {}).get("system_address"))
    if address is None or observed_address != address or _ground_access_address(shown_address) != address:
        return GroundAccess(None, tr("Au sol indisponible : système inconnu"))
    body = _ground_access_name(status.body) if status is not None else ""
    sortie_body = _ground_access_name(sortie.get("body"))
    if status is None or status.vehicle != "srv" or not body or (sortie_body and sortie_body != body):
        return GroundAccess(None, tr("Au sol indisponible : corps incertain"))
    return GroundAccess(GroundTaskAction(address, _ground_access_name(system_name), body))


def ground_task_actions(candidate: Mapping[str, Any], shown_address: Any = None) -> tuple[GroundTaskAction, ...]:
    """Capture the same planetary option and its acquisition source without a target fallback."""
    if not ground_task(candidate):
        return ()
    evidence = candidate.get("evidence") or {}
    source = evidence.get("acquisition_source")
    origin = source if isinstance(source, Mapping) else {} if source is not None else candidate
    raw_address = origin.get("address") if source is not None else origin.get("system_address")
    name = origin.get("name") if source is not None else origin.get("system_name")
    try:
        address = (
            int(raw_address) if isinstance(raw_address, (int, str)) and not isinstance(raw_address, bool) else None
        )
    except (TypeError, ValueError, OverflowError):
        address = None
    if address is not None and address <= 0:
        address = None
    body = ground_task_body(candidate).get("name")
    shown = shown_address if shown_address is not None else candidate.get("system_address")
    external = source is not None and address != shown
    return (GroundTaskAction(address, str(name or ""), str(body) if body else None, external),)


@dataclass(frozen=True, slots=True)
class HereTask:
    """Une ligne de « À faire ici » : ce qu'elle dit (`label`, `detail`), son état (`DONE`, `TODO`, `WAIT`, `BAD`,
    `INFO`), son groupe (« todo », « waiting », « done »), ce qu'elle couvre (`kind`, pour qu'aucune autre ligne ne le
    redise), sa priorité dans ce cas (`rank`) et ce que dit son infobulle en plus."""

    label: str
    state: str
    detail: str
    group: str
    kind: str = ""
    rank: int = 0
    tip: str = ""
    actions: tuple[GroundTaskAction, ...] = ()
    notice: str = ""


def _live_group(kind: str, state: str) -> str:
    """Le groupe d'une ligne en direct, d'après ce qu'elle couvre (jamais son libellé) : faite, ou constatée (un carrier
    vu, une vente payée ou démentie, une session) ; en attente quand Emerit obtient seul la suite (la présence après le
    honk se compte, les mérites d'une vente arrivent) ; à faire par toi sinon (une prospection entamée se poursuit)."""
    if state in (DONE, INFO) or (state == BAD and kind in ("carrier", "sale")):
        return "done"
    if state == WAIT and kind in ("presence", "carrier", "sale"):
        return "waiting"
    return "todo"


def _live_task(label: str, state: str, detail: str, kind: str) -> HereTask:
    rank = LIVE_TODO_RANK if state == TODO else LIVE_RANK
    return HereTask(label, state, detail, _live_group(kind, state), kind, rank)


def task_label(task: HereTask, *, lang: Lang | None = None) -> str:
    """Translate known source labels in captured UI language; keep evaluation labels opaque."""
    translate = tr if lang is None else lang.tr
    return translate(TASK_LABELS[task.label]) if task.label in TASK_LABELS else task.label


def _capitalized(text: str) -> str:
    return text[:1].upper() + text[1:]


def automatic_points(candidate: Mapping[str, Any]) -> list[str]:
    """Return checks explicitly marked as collectable by the candidate evaluator."""
    return [point.text for point in checks.points(candidate) if point.automatic]


def collect_way(collect: Mapping[str, Any] | None) -> str:
    """Ce que la collecte fera pour le système affiché (`AppEngine.collection_state`) : « queued » (demandée ou en
    cours : la donnée viendra seule), « off » (hors ligne ou coupée), « done » (déjà relu pendant la session, sans la
    donnée), « none » (rien de prévu). Sans état donné (calcul hors de la fenêtre), la collecte est supposée
    en route."""
    way = str((collect or {}).get("enrich") or "queued")
    return way if way in ("queued", "off", "done", "none") else "none"


def _check_task(item: checks.Point, collect: Mapping[str, Any] | None = None, *, lang: Lang | None = None) -> HereTask:
    """Un point qui tient le statut « à confirmer sur place ». Ce qu'Emerit obtient seul (stations, prix, classe d'un
    anneau, corps posables, état Powerplay) attend la collecte quand elle est en route (`collect_way` « queued »), avec
    le geste sur place qui l'apporte tout de suite ; sinon il est à faire par toi, avec ce seul geste et, en infobulle,
    pourquoi rien ne viendra seul. Jamais la commande de terminal que le point citait."""
    translate = tr if lang is None else lang.tr
    check_key = "à vérifier"
    blocking = (
        tr("À confirmer sur place : ce point tient le statut « {0} ».").format(status_label(check_key))
        if lang is None
        else lang.tr(N_("À confirmer sur place : ce point tient le statut « {0} ».")).format(
            status_label(check_key, ui_lang=lang)
        )
    )
    title = _capitalized(item.label)
    if item.automatic:
        kind = item.kind or "data"
        waiting, onsite = CHECK_GESTURES.get(kind, (AUTOMATIC_GESTURE, MANUAL_GESTURE))
        way = collect_way(collect)
        if way == "queued":
            tip = "\n".join((blocking, translate(COLLECT_QUEUED_HELP)))
            return HereTask(title, WAIT, translate(waiting), "waiting", kind, CHECK_RANK, tip)
        tip = "\n".join((blocking, translate(COLLECT_WHY[way])))
        return HereTask(title, TODO, translate(onsite), "todo", kind, CHECK_RANK, tip)
    return HereTask(title, TODO, item.detail, "todo", item.kind, CHECK_RANK, blocking)


def _fold(tasks: list[HereTask], *, lang: Lang | None = None) -> list[HereTask]:
    """Une ligne par chose à faire : de deux lignes de même sorte (`FOLDED_KINDS`), celle de meilleur rang reste à sa
    place, l'autre passe dans son infobulle. Captured UI language owns only the added shells.
    """
    translate = tr if lang is None else lang.tr
    keepers: dict[str, HereTask] = {}
    for task in tasks:
        if task.kind in FOLDED_KINDS:
            best = keepers.get(task.kind)
            if best is None or task.rank < best.rank:
                keepers[task.kind] = task
    out: list[HereTask] = []
    for task in tasks:
        keeper = keepers.get(task.kind) if task.kind in FOLDED_KINDS else None
        if keeper is None:
            out.append(task)
        elif task is keeper:
            others = [t for t in tasks if t.kind == task.kind and t is not task]
            extra = [
                translate(N_("Aussi : {0}")).format(
                    f"{task_label(t, lang=lang)} : {t.detail}" if t.detail else task_label(t, lang=lang)
                )
                for t in others
            ]
            destinations: dict[tuple[int | None, str | None], GroundTaskAction] = {}
            for member in (task, *others):
                for action in member.actions:
                    destinations.setdefault((action.system_address, action.body_name), action)
            actions = tuple(destinations.values())
            notices = dict.fromkeys(member.notice for member in (task, *others) if member.notice)
            out.append(
                replace(
                    task,
                    tip="\n".join(part for part in (task.tip, *extra) if part),
                    actions=actions,
                    notice="\n".join(notices),
                )
            )
    return out


def here_tasks(
    guide: Mapping[str, Any] | None,
    live: Mapping[str, Any] | None,
    rules: GameRules,
    *,
    activities: Sequence[str] | frozenset[str] | None = None,
    collect: Mapping[str, Any] | None = None,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[HereTask]:
    """Zone E de l'écran Ici, « À faire ici » : la liste de vérification, ligne par ligne, chacune dans son groupe.

    En direct (tu es dans le système affiché) : les lignes de la visite (`_live_tasks`), qui remplacent la routine de
    la fiche qu'elles suivent (honk, drop, prospection). Puis ce que la raffinerie doit ignorer, la routine qu'il reste
    (mérites par tonne, note de RES facultative ; toute la routine hors du système), les points qui tiennent le statut
    et ce que tu as vérifié. Les lignes du minage ne viennent que si une activité qui se joue sur le site est cochée et
    qu'un site est connu. Le verdict, « Ailleurs » et le plan de vente n'y sont plus : le bandeau B les porte seul ; la
    routine de la vente ne dit donc plus où vendre quand le bandeau a un plan de vente, seulement ce qu'elle mesure.
    `collect` : ce que la collecte fera pour ce système (`collect_way`).

    Captured UI/client context owns routine shells, the shared planetary task,
    live details, refinery and check shells, verified tips and fold shells.
    Other source details remain opaque.
    """
    candidate = (guide or {}).get("candidate") or {}
    ticked = _ticked(candidate, activities)
    everything = not ticked
    res_site = (everything or bool(RES_ACTIVITIES & ticked)) and rings_known(candidate)
    mining_site = (everything or MINING_ACTIVITY in ticked) and site_known(candidate)
    tasks: list[HereTask] = []
    in_system = bool(live and live.get("system_address") is not None)
    if live and in_system:
        # le système affiché : celui de la fiche, sinon celui où tu es
        shown = (guide or {}).get("system_address") or candidate.get("system_address") or live.get("system_address")
        tasks.extend(
            _live_tasks(
                live,
                rules,
                candidate,
                ticked,
                shown,
                hold_visible=guide is not None or bool(live.get("star_system")),
                **({"lang": lang, "terms_code": terms_code} if lang is not None else {}),
            )
        )
    plan = _known_sale_plan(guide, live)
    if guide and plan:
        ignore = (
            low_value_cargo(dict(candidate), (live or {}).get("hold") or {}, dict(plan), rules)
            if lang is None
            else low_value_cargo(
                dict(candidate), (live or {}).get("hold") or {}, dict(plan), rules, lang=lang, terms_code=terms_code
            )
        )
        if ignore:
            detail = "à ignorer : " + ignore if lang is None else lang.tr(N_("à ignorer : {0}")).format(plain(ignore))
            tasks.append(HereTask("Raffinerie", BAD, detail, "todo", "refinery"))
    if guide:
        followed = {"honk", "drop", "prospect", "ground"} if in_system else set()
        planned = bool(plan.get("items"))
        routine = (
            routine_items(guide, rules)
            if lang is None
            else routine_items(guide, rules, lang=lang, terms_code=terms_code)
        )
        for key, text in routine:
            if key in followed or (key == "drop" and not res_site):
                continue
            if key in ("prospect", "ground", "sell", "res_note") and not mining_site:
                continue
            if key == "sell" and planned:
                # le bandeau dit où vendre ta soute : la ligne ne dit que ce que la vente mesure
                translate = tr if lang is None else lang.tr
                text = translate(N_("ta prochaine vente ici les mesure : les mérites lus après la vente"))
            label, kind = ROUTINE_TASKS[key]
            # la routine vient de la fiche, qui marque ses termes pour son rendu HTML (`sheet.marked_term`) : une ligne
            # de la zone E est un libellé, elle n'en garde que le mot (« la teneur en Platine », jamais les marques)
            actions = ground_task_actions(candidate, (guide or {}).get("system_address")) if key == "ground" else ()
            tasks.append(HereTask(label, TODO, plain(text), "todo", kind, ROUTINE_RANK, actions=actions))
        tasks.extend(
            _check_task(item, collect) if lang is None else _check_task(item, collect, lang=lang)
            for item in checks.points(candidate)
        )
        for item in checks.points(candidate, verified=True):
            tasks.append(
                HereTask(
                    _capitalized(item.label),
                    DONE,
                    item.detail,
                    "done",
                    "",
                    LIVE_RANK,
                    tr("Vérifié par toi") if lang is None else lang.tr(N_("Vérifié par toi")),
                )
            )
    return _fold(tasks, lang=lang)


def here_todo(
    tasks: Sequence[HereTask],
    gaps: Sequence[Mapping[str, Any]],
    candidate: Mapping[str, Any] | None = None,
    *,
    lang: Lang | None = None,
) -> dict[str, Any]:
    """Ce que la zone E affiche : les trois groupes comptés, chaque ligne avec son glyphe, son libellé traduit, son
    détail, qui agit et son infobulle ; la phrase du groupe « À faire par toi » quand il est vide ; le bloc « Ce qui
    manque pour chiffrer ce système », sans ce qu'une ligne dit déjà (sa phrase passe alors dans l'infobulle de la
    ligne). Un système écarté garde les phrases des manques, sans geste : rien à combler pour tes mérites.

    Captured UI language owns group, state and label shells; source detail strings stay opaque.
    """
    translate = tr if lang is None else lang.tr
    covered = {task.kind for task in tasks if task.kind}
    excluded = bool(candidate) and bool(exclusion_reason(candidate or {}))
    folded: dict[str, list[str]] = {}
    shown_gaps: list[dict[str, Any]] = []
    for gap in gaps:
        if gap["kind"] in covered:
            folded.setdefault(str(gap["kind"]), []).extend(gap["phrases"])
        elif excluded:
            why = translate(N_("Système écarté : rien à combler ici pour tes mérites."))
            shown_gaps.append({**gap, "gesture": "", "tip": "\n".join(t for t in (gap.get("tip"), why) if t)})
        else:
            shown_gaps.append(dict(gap))
    groups: list[dict[str, Any]] = []
    for key, title in TASK_GROUPS:
        views = []
        for task in tasks:
            if task.group != key:
                continue
            state_help = GUIDE_STATE_HELP.get(task.state)
            help_lines = [translate(state_help) if state_help else "", translate(TASK_WHO_HELP[key]), task.tip]
            help_lines.extend(
                translate(N_("Dans la fiche : {0}")).format(phrase) for phrase in folded.get(task.kind, [])
            )
            views.append(
                {
                    "glyph": TASK_GLYPHS.get(task.state, task.state),
                    "tone": TASK_TONES.get(task.state, "text"),
                    "label": task_label(task, lang=lang),
                    "detail": task.detail,
                    "kind": task.kind,  # ce que la ligne couvre : « session » porte le lien du guidage (D220)
                    "who": translate(TASK_WHO[key]),
                    "tip": "\n".join(line for line in help_lines if line),
                }
            )
            if task.actions:
                views[-1]["links"] = [action.describe() for action in task.actions]
            if task.notice:
                views[-1]["notice"] = task.notice
        groups.append({"key": key, "title": translate(title), "count": len(views), "tasks": views})
    empty = ""
    if not groups[0]["tasks"]:
        if not candidate:
            empty = translate(N_("rien à lister tant que ce système n'est pas évalué"))
        elif excluded:
            empty = translate(N_("rien à faire ici pour tes mérites : système écarté"))
        elif groups[1]["tasks"]:
            empty = translate(N_("rien à faire par toi pour l'instant"))
        else:
            empty = translate(N_("rien : tout est vérifié"))
    return {"groups": groups, "empty": empty, "gaps": shown_gaps}


def _gap_rule(key: str, automatic: bool = True, *, lang: Lang | None = None) -> tuple[str, str, str] | None:
    """Select a gap's keyed wording and gesture in the optional captured UI language."""
    rule = GAP_RULES.get(key)
    if rule is None:
        return None
    kind, shown, waiting, onsite = rule
    translate = tr if lang is None else lang.tr
    return kind, translate(shown), translate(waiting if automatic else onsite)


def _merge_gaps(found: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
    """Un manque par sorte : la première phrase et son geste, les autres phrases de la même sorte en infobulle."""
    merged: dict[str, dict[str, Any]] = {}
    for kind, phrase, gesture in found:
        entry = merged.setdefault(kind, {"kind": kind, "phrase": phrase, "gesture": gesture, "phrases": []})
        if phrase not in entry["phrases"]:
            entry["phrases"].append(phrase)
    for entry in merged.values():
        entry["tip"] = "\n".join(entry["phrases"])
    return list(merged.values())


def here_documents(
    sheet_doc: Document | None,
    synthesis_doc: Document | None,
    candidate: Mapping[str, Any] | None,
    collect: Mapping[str, Any] | None = None,
    *,
    observed: bool = False,
    lang: Lang | None = None,
) -> dict[str, Any]:
    """Les documents de l'écran Ici, filtrés avant rendu de ce que ses zones portent (un propriétaire par information) :
    dans la fiche, les faits Statut, À confirmer sur place et Verdict et la section « À faire sur place » ; dans la
    synthèse, le verdict et l'avertissement de juridiction. Leur titre garde le nom, plus le mot du statut ni du
    verdict. Les phrases qui disent ce qui manque pour chiffrer le système en sortent aussi : `gaps` les rassemble, une
    par sorte, avec le geste qui la comble (la collecte seulement quand elle est en route, `collect`). Le « pas de
    score » du minage n'en sort que si le système n'a vraiment aucun score. Les documents reçus ne changent pas :
    `emerit sheet` écrit toujours la fiche entière."""
    candidate = candidate or {}
    unscored = candidate.get("merits_per_hour_est") is None and not exclusion_reason(candidate)
    automatic = collect_way(collect) == "queued"
    found: list[tuple[str, str, str]] = []

    def sections(doc: Document, dropped: frozenset[str]) -> list[Section]:
        kept: list[Section] = []
        for section in doc.sections:
            if section.key in dropped:
                continue
            blocks: list[tuple[str, Any]] = []
            for kind, payload in section.blocks:
                rule = None
                if isinstance(payload, Gap):
                    rule = (
                        _gap_rule(payload.key, automatic)
                        if lang is None
                        else _gap_rule(payload.key, automatic, lang=lang)
                    )
                if rule is not None and (rule[0] != "score" or unscored):
                    found.append(rule)
                    continue
                blocks.append((kind, payload))
            if blocks:
                kept.append(Section(section.title, blocks, key=section.key))
        return kept

    sheet_view = None
    if sheet_doc is not None:
        sheet_view = replace(
            sheet_doc,
            status="",
            facts=[fact for fact in sheet_doc.facts if fact.key not in SHEET_OWNED_FACTS],
            sections=sections(sheet_doc, SHEET_OWNED_SECTIONS),
        )
    synthesis_view = None
    if synthesis_doc is not None:
        facts: list[Fact] = []
        for fact in synthesis_doc.facts:
            if fact.key in SYNTHESIS_OWNED_FACTS and not observed:
                continue
            if fact.key == POTENTIAL_FACT and fact.gap_key == "score":
                gesture = tr(SCORE_GESTURE) if lang is None else lang.tr(SCORE_GESTURE)
                found.append(("score", fact.value, gesture))
                continue
            facts.append(fact)
        synthesis_view = replace(synthesis_doc, status="", facts=facts, sections=sections(synthesis_doc, frozenset()))
    return {"sheet": sheet_view, "synthesis": synthesis_view, "gaps": _merge_gaps(found)}


# --- la fiche à facettes --------------------------------

# Document facets in their reading order on the system sheet.
FACET_ORDER: tuple[str, ...] = ("todo", "mining", "powerplay", "rules", "measures")
# les facettes de la fiche, dans l'ordre de leur barre : celles des documents, puis « Au sol » (D215) et « Marchés »
# (D234), des panneaux
SHEET_FACETS: tuple[str, ...] = (*FACET_ORDER, "ground", "markets")
FACET_LABELS: Mapping[str, str] = {
    "todo": N_("Quoi faire"),
    "mining": N_("Mérites et minage"),
    "powerplay": N_("Powerplay et BGS"),
    "rules": N_("Règles ici"),
    "measures": N_("Mes mesures"),
    "ground": N_("Au sol"),
    "markets": N_("Marchés"),
}
FACET_TIPS: Mapping[str, str] = {
    "markets": N_(
        "Les marchés de ce système : ce qui s'y vend et s'y achète, au meilleur prix et où, ta soute marquée ; le"
        " meilleur prix ailleurs, autour du système, selon le pad choisi ; relevés frais d'abord,"
        " porte-vaisseaux à part"
    ),
    "ground": N_(
        "Les emplacements d'extraction au sol des corps de ce système : leurs numéros, leurs minerais et leurs"
        " gisements, leurs coordonnées, tes récoltes au Rhino ; la distance et le cap depuis toi quand tu y es"
    ),
    "todo": N_(
        "Ce que tu peux faire ici : tes activités par mérites/h, où vendre ta soute, ce qui est à ignorer, tes repères"
        " (ton record, la tête de tes destinations, ton cycle, ton temps de minage)"
    ),
    "mining": N_(
        "Le minage ici : effet et taux, où miner, où vendre, les cibles du système par mérites, son potentiel, le score"
        " et ses facteurs"
    ),
    "rules": N_("Choisir une activité pour voir son estimation, ses conditions de paiement et l’origine du chiffre."),
    "powerplay": N_(
        "Où en est ce système : compteurs du cycle, position, projection au tick, la jauge du jeu, les courbes de"
        " renforcement, de déstabilisation et d'influence, la cible Powerplay de ta puissance jour par jour, sa"
        " faction, ses soutiens et ses conflits ; calculé quand la facette est montrée"
    ),
    "measures": N_("Tes sessions ici : mesures, sessions, ventes, prédictions contre réalité, passages"),
}
# ce que montre chaque facette, dans l'ordre : (documents, identifiant). Le premier des documents qui a ce fait ou cette
# section le porte, les suivants le laissent : l'état Powerplay de Stratégie avant celui de la fiche, la distance de la
# fiche avant celle de Stratégie (un propriétaire par information)
FACET_FACTS: Mapping[str, tuple[tuple[tuple[str, ...], str], ...]] = {
    "todo": (
        (("synthesis",), "verdict"),
        (("synthesis",), "followed"),
        (("synthesis",), "backlog"),
        (("synthesis",), "quay"),
        (("synthesis",), "ignore"),
    ),
    "mining": (
        (("sheet",), "effect"),
        (("sheet",), "rate"),
        (("sheet", "strategy"), "distance"),
        (("sheet",), "fortress"),
        (("sheet",), "notes"),
        (("synthesis",), "potential"),
    ),
    "powerplay": (
        (("strategy", "sheet"), "powerplay"),
        (("strategy",), "margin"),
        (("strategy",), "at_tick"),
        (("strategy",), "counters"),
        (("strategy",), "reading"),
        (("strategy",), "decoding"),
        (("strategy",), "faction"),
        (("strategy",), "population"),
        (("economy", "sheet"), "system"),
        (("strategy",), "bgs_tick"),
    ),
    "rules": (),
    "measures": (),
}
FACET_SECTIONS: Mapping[str, tuple[tuple[tuple[str, ...], str], ...]] = {
    "todo": (
        (("cards",), "card"),
        (("synthesis",), "activities"),
        (("activity_history",), "activity_history"),
        (("sheet",), "cargo_fleet"),
        (("synthesis",), "hold"),
        (("synthesis",), "landmarks"),
    ),
    "mining": (
        (("sheet",), "mining"),
        (("sheet",), "selling"),
        (("synthesis",), "targets_here"),
        (("sheet",), "score"),
    ),
    "rules": ((("sheet",), "applied"),),
    "powerplay": (
        (("strategy",), "metrics"),
        (("strategy",), "recent"),
        (("strategy",), "past_cycles"),
        (("strategy",), "supports"),
        (("strategy",), "race"),
        (("strategy",), "factions"),
        (("strategy",), "conflicts"),
    ),
    "measures": ((("sheet",), "trials"),),
}
# en fin de « Repères » de « Quoi faire » : tes mérites du cycle et ton temps de minage
FACET_LANDMARK_FACTS: tuple[tuple[tuple[str, ...], str], ...] = ((("synthesis",), "cycle"), (("synthesis",), "time"))
LANDMARKS_TITLE = "Repères"
# ce que la fiche à facettes laisse de côté, et pourquoi : rien d'autre ne se perd (`tests/test_facets.py`)
FACET_LEFT_OUT: Mapping[tuple[str, str], str] = {
    ("sheet", "hold"): "la vente de ta soute est la table de la synthèse, qui réunit les deux",
    # les consignes de « Quoi faire » se lisent au dernier tableau de bord (`consignes_document`), sans calculer la
    # fiche Stratégie : les sections de cartes de celle-ci feraient doublon
    ("strategy", "card"): "« Quoi faire » porte les consignes, lues aux cartes du dernier tableau de bord",
}
# le sommaire en tête d'une facette en document : (section, mot) ; montré à partir de deux sections présentes
FACET_SUMMARY: Mapping[str, tuple[tuple[str, str], ...]] = {
    "todo": (
        ("card", N_("Consignes")),
        ("activities", N_("Activités")),
        ("hold", N_("Soute")),
        ("landmarks", N_("Repères")),
        (local_activity_present.DETAIL_KEY, N_("Détail des repères personnels")),
        (activity_scenario_present.DETAIL_KEY, N_("Détail des évaluations locales")),
    ),
    "mining": (
        ("mining", N_("Miner")),
        ("selling", N_("Vendre")),
        ("targets_here", N_("Cibles")),
        ("score", N_("Score")),
        ("other_ground_routes", N_("Autres trajets de surface")),
    ),
    "powerplay": (
        ("metrics", N_("Chiffres")),
        ("recent", N_("Déstabilisation et renforcement")),
        ("past_cycles", N_("Cycles précédents")),
        ("supports", N_("Soutiens")),
        ("race", N_("Course")),
        ("factions", N_("Factions")),
        ("conflicts", N_("Conflits")),
    ),
    "rules": (),
    "measures": (),
}
# « Mes mesures » sans mesure ici : la phrase du document (en français, comme lui)
NO_MEASURES = N_(
    "Aucune mesure de minage ou de vente ici. "
    "Une session apparaît dès que tes journaux indiquent une tonne de minerai raffinée."
)
NO_MINING = N_("Le minage n'est pas dans tes activités.")
CHANGE_ACTIVITIES = N_("Modifier mes activités")
# une facette sans rien à montrer
FACET_EMPTY: Mapping[str, str] = {
    "todo": N_("Rien de plus à faire ici : le bandeau et « À faire ici » disent l'essentiel."),
    "mining": N_("Aucune donnée de minage pour ce système."),
    "rules": N_("Aucune règle de paiement documentée pour ce système."),
    "powerplay": N_("Aucun suivi Powerplay pour ce système : il n'est pas dans la base d'Emerit."),
    "measures": NO_MEASURES,
}


def economy_document(
    candidate: Mapping[str, Any] | None, *, lang: Lang | None = None, terms_code: str | None = None
) -> Document | None:
    """Le fait « Système » réduit à l'économie et à la sécurité (« économie Haute Technologie ; Basse sécurité »), pour
    « Powerplay et BGS » quand la fiche Stratégie dit déjà la faction, ses états (table des factions) et la population
    (spécification 7.3, fusions) ; None sans l'une ni l'autre."""
    candidate = candidate or {}
    translate = lang.tr if lang is not None else lambda value: value
    code = (terms_code or lang.code) if lang is not None else None
    parts = []
    if candidate.get("economy"):
        economy = str(candidate["economy"])
        word = marked_term(economy_family(economy), economy, code)
        parts.append(translate(N_("économie {0}")).format(word))
    if candidate.get("security"):
        parts.append(security_text(str(candidate["security"]), code, mark=True, ui_lang=lang))
    if not parts:
        return None
    separator = lang.tr(SEMICOLON) if lang is not None else " ; "
    return Document("", "", [Fact("system", translate(N_("Système")), separator.join(parts))], [], kind="economy")


def _facet_fact(documents: Mapping[str, Document | None], kinds: tuple[str, ...], key: str) -> Any:
    """Return the first fact with this key from the preferred document kinds."""
    for kind in kinds:
        doc = documents.get(kind)
        if doc is None:
            continue
        for fact in doc.facts:
            if fact.key == key:
                return fact
    return None


def _facet_sections(documents: Mapping[str, Document | None], kinds: tuple[str, ...], key: str) -> list[Section]:
    """Les sections `key` (ou `key:…`, les cartes) du premier des documents `kinds` qui en a."""
    for kind in kinds:
        doc = documents.get(kind)
        if doc is None:
            continue
        found = [s for s in doc.sections if s.key == key or s.key.startswith(key + ":")]
        if found:
            return found
    return []


SELLING_MARKETS_LINK = N_("Consulter les cotes dans Marchés")
SELLING_PRICE_NOTE = N_("Le prix retenu par l'évaluation peut différer des cotes relevées dans Marchés.")


@dataclass(frozen=True, slots=True)
class StationDetails:
    """The canonical station block, distinguished from an explicit gap and unavailable data."""

    state: Literal["present", "absent", "unavailable"]
    block: BlockText | None = None


def station_details(document: Document | None) -> StationDetails:
    """Extract before Here removes missing-data paragraphs; never infer identity from prose."""
    for section in document.sections if document is not None else ():
        if section.key != "selling":
            continue
        for _kind, payload in section.blocks:
            if isinstance(payload, BlockText) and payload.key == "stations":
                copied = deepcopy(payload)
                return StationDetails("absent" if isinstance(payload, Gap) else "present", copied)
    return StationDetails("unavailable")


def _selling_projection(
    section: Section, reference: sheet.FacetReference, *, lang: Lang | None = None
) -> list[tuple[str, Any]]:
    """Keep the evaluated sale and reasons, and move only identified station and buyer detail."""
    leading: list[tuple[str, Any]] = []
    restrictions: list[tuple[str, Any]] = []
    reasons: list[tuple[str, Any]] = []
    remaining: list[tuple[str, Any]] = []
    for kind, payload in section.blocks:
        block_key = payload.key if isinstance(payload, BlockText) else ""
        if block_key == "stations":
            reasons.extend(("note", annotation) for annotation in payload.annotations)
            continue
        if block_key in ("selling_retained", "no_order"):
            leading.append((kind, payload))
        elif block_key in ("selling_restriction", "selling_restriction_detail"):
            restrictions.append((kind, payload))
        elif kind == "table" and isinstance(payload, Table) and payload.key == "selling_commodities":
            reasons.extend(("note", annotation) for annotation in payload.annotations)
            remaining.append(
                (
                    kind,
                    replace(
                        payload,
                        columns=payload.columns[:4],
                        rows=[row[:4] for row in payload.rows],
                        numeric=frozenset(index for index in payload.numeric if index < 4),
                        strong=frozenset(index for index in payload.strong if index < 4),
                    ),
                )
            )
        else:
            remaining.append((kind, payload))
    price_note = tr(SELLING_PRICE_NOTE) if lang is None else lang.tr(SELLING_PRICE_NOTE)
    return leading + restrictions + reasons + [("note", price_note), ("facet", reference)] + remaining


def _facet_section(
    key: str,
    section: Section,
    selling_reference: sheet.FacetReference | None = None,
    *,
    lang: Lang | None = None,
) -> Section | None:
    """Une section telle que sa facette la montre, copiée : le score sans sa table d'activités (« Quoi faire » la
    porte), la vente de ta soute seulement avec une soute, « Mes mesures » qui invite à mesurer quand il n'y a rien."""
    blocks = list(section.blocks)
    if key == "selling" and selling_reference is not None:
        blocks = (
            _selling_projection(section, selling_reference)
            if lang is None
            else _selling_projection(section, selling_reference, lang=lang)
        )
    elif key == "score":
        blocks = [
            (kind, payload)
            for kind, payload in blocks
            if not (kind == "table" and getattr(payload, "key", "") == ACTIVITIES_TABLE)
            and not (kind == "note" and isinstance(payload, BlockText) and payload.key == "first_row")
        ]
    elif key == "hold" and not any(kind == "table" for kind, _payload in blocks):
        return None  # « avec une soute seulement » : le bandeau dit une soute vide
    elif key == "trials":
        blocks = [
            ("p", NO_MEASURES if lang is None else lang.tr(NO_MEASURES))
            if kind == "p" and isinstance(payload, BlockText) and payload.key == "no_trials"
            else (kind, payload)
            for kind, payload in blocks
        ]
    return Section(section.title, blocks, key=section.key) if blocks else None


def _mining_facet_estimate(
    candidate: Mapping[str, Any], lang: Lang, terms_code: str | None = None
) -> list[tuple[str, Any]]:
    """Restore received mining figures without changing the selected activity."""
    if exclusion_reason(candidate):
        return []
    mining = [item for item in candidate.get("activity_scores") or [] if item.get("key") == MINING_ACTIVITY]
    if len(mining) != 1 or mining[0].get("blocked"):
        return []
    activity = mining[0]
    if not mining_decision_available(activity) or not _mining_candidate_available(candidate):
        return []
    top = candidate.get("merit_score")
    evidence = candidate.get("evidence") or {}
    owned = evidence.get("merit_score")
    if top is not None and not isinstance(top, Mapping) or owned is not None and not isinstance(owned, Mapping):
        return []
    if top is not None and owned is not None and top != owned:
        return []
    merit = owned if owned is not None else top or {}
    if merit.get("merits_per_hour") is not None:
        return []
    unchecked = not is_chosen(activity, candidate.get("chosen_activities"))
    loop, mining_only = activity.get("merits_per_hour"), merit.get("merits_per_hour_mining")
    blocks: list[tuple[str, Any]] = []
    if activity.get("avoided"):
        if mining_only is None:
            return []
        blocks.append(
            ("note", lang.tr("≈ {0} mérites/h au minage seul, hors trajet et vente").format(lang.num(mining_only)))
        )
        reason = sheet.activity_detail(activity, lang=lang, terms_code=terms_code)
        blocks.append(("note", lang.tr("Activité écartée du classement : {0}").format(reason)))
        if loop is None:
            blocks.append(("note", lang.tr("aucun score de boucle retenu")))
        return blocks
    if unchecked and loop is not None:
        blocks.append(
            (
                "strong",
                lang.tr(N_("Estimation du minage : ≈ {0} mérites/h · confiance {1}")).format(
                    lang.num(loop), activity.get("confidence") or "?"
                ),
            )
        )
        if mining_only is not None and abs(float(mining_only) - float(loop)) > 1.0:
            blocks.append(
                (
                    "note",
                    lang.tr(N_("Minage seul : ≈ {0} mérites/h (hors trajet et vente).")).format(lang.num(mining_only)),
                )
            )
    elif loop is None and mining_only is not None:
        blocks.append(
            (
                "strong",
                lang.tr(N_("Minage seul : ≈ {0} mérites/h · confiance {1} (hors trajet et vente).")).format(
                    lang.num(mining_only), merit.get("confidence") or "?"
                ),
            )
        )
        blocks.append(("note", lang.tr(N_("aucun score de boucle retenu"))))
    if blocks and unchecked:
        placement = sheet.ground_placement_text(merit.get("ground_placement"), loop, lang)
        if placement:
            blocks.append(("note", placement))
        blocks.append(
            (
                "note",
                lang.tr(N_("Activité non cochée : cette estimation ne participe pas au classement.")),
            )
        )
    return blocks


def _local_activity_table(document: Document) -> tuple[Section, int, Table] | None:
    section = sheet.section_by_key(document, "activities")
    if section is not None:
        for index, (kind, value) in enumerate(section.blocks):
            if kind == "table" and value.key == "local_activities":
                return section, index, value
    return None


def _rare_activity_detail_span(document: Document) -> tuple[Section, int, int] | None:
    detail = sheet.section_by_key(document, activity_scenario_present.DETAIL_KEY)
    if detail is None:
        return None
    start = None
    for index, (kind, value) in enumerate(detail.blocks):
        if kind != "strong" or not isinstance(value, BlockText) or not value.key.startswith("activity:"):
            continue
        if start is not None:
            return detail, start, index
        if value.key == "activity:sell_rare_goods":
            start = index
    return (detail, start, len(detail.blocks)) if start is not None else None


def rare_activity_display(document: Document, index: int):
    """Copy the admitted text of the rare offer and the local evaluation table."""
    found = _local_activity_table(document)
    if found is None or not 0 <= index < len(found[2].rows):
        return None
    rows = found[2].rows
    span = _rare_activity_detail_span(document)
    detail = full_detail = ()
    if span is not None:
        section, start, end = span
        detail = tuple((kind, str(value)) for kind, value in section.blocks[start + 1 : end] if isinstance(value, str))
        full_detail = tuple((kind, str(value)) for kind, value in section.blocks if isinstance(value, str))
    return tuple(rows[index]), detail, tuple(tuple(row) for row in rows), full_detail


def replace_rare_activity_display(
    document: Document,
    index: int,
    date: str,
    state: str,
    *,
    cells: tuple[str, ...] = (),
    detail: tuple[tuple[str, str], ...] = (),
    rows: tuple[tuple[str, ...], ...] = (),
    full_detail: tuple[tuple[str, str], ...] = (),
) -> None:
    """Overlay only this render; leave the admitted document and cache intact."""
    found = _local_activity_table(document)
    if found is None or not 0 <= index < len(found[2].rows):
        return
    section, block, table = found
    table_rows = [list(row) for row in rows] if rows else list(table.rows)
    if cells and not rows:
        table_rows[index] = list(cells)
    notice = [("note", date), ("note", state)]
    blocks = list(section.blocks)
    blocks[block : block + 1] = [*notice, ("table", replace(table, rows=table_rows))]
    document.sections[document.sections.index(section)] = replace(section, blocks=blocks)
    span = _rare_activity_detail_span(document)
    if span is not None and (full_detail or (cells and not rows)):
        section, start, end = span
        blocks = list(full_detail) if full_detail else [*section.blocks[: start + 1], *detail, *section.blocks[end:]]
        document.sections[document.sections.index(section)] = replace(section, blocks=blocks)


def qualify_local_advice_verdict(
    document: Document, evaluations: Sequence[Mapping[str, Any]], *, lang: Lang | None = None
) -> Document:
    """Scope the ranking verdict without changing it or recomputing local advice."""
    useful = False
    for item in evaluations:
        if item.get("activity_key") not in {"sell_rare_goods", "powerplay_cz", "power_kills"}:
            continue
        automatic = item.get("automatic") or {}
        if (
            activity_scenario_present.admitted_remote(item) is not None
            or activity_scenario_present.admitted_remote_first(item) is not None
        ):
            useful = True
            break
        if automatic.get("stale") or (item.get("conditions") or {}).get("status") == "blocked":
            continue
        forecast = automatic.get("forecast") or {}
        duration = forecast.get("duration_seconds")
        rate = automatic.get("merits_per_hour")
        if (
            forecast.get("status") == "conditional"
            and type(duration) in (int, float)
            and math.isfinite(duration)
            and duration > 0
        ) or (type(rate) in (int, float) and math.isfinite(rate) and rate >= 0):
            useful = True
            break
    if not useful:
        return document
    translate = lang.tr if lang is not None else tr
    return replace(
        document,
        facts=[
            replace(fact, label=translate(N_("Conseil du classement (hors estimations locales)")), strong=False)
            if fact.key == "verdict"
            else fact
            for fact in document.facts
        ],
    )


def here_facets(
    documents: Mapping[str, Document | None],
    only: str | None = None,
    *,
    selling_reference: sheet.FacetReference | None = None,
    mining_candidate: Mapping[str, Any] | None = None,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> dict[str, Document]:
    """Les facettes de la zone F en documents : `documents` par genre (« sheet », « synthesis »,
    « strategy »), ceux qu'Ici a filtrés de ce que ses zones portent (`here_documents`). Chaque fait et chaque section
    va dans une seule facette, dans l'ordre de `FACET_FACTS` et `FACET_SECTIONS` ; tes mérites du cycle et ton temps
    de minage ferment « Repères ». `only` : la seule facette à composer (« Powerplay et BGS », quand sa fiche
    arrive)."""
    out: dict[str, Document] = {}
    for facet in FACET_ORDER:
        if only is not None and facet != only:
            continue
        facts: list[Fact] = []
        for kinds, key in FACET_FACTS[facet]:
            found = _facet_fact(documents, kinds, key)
            if found is None:
                continue
            facts.append(found)
        sections: list[Section] = []
        for kinds, key in FACET_SECTIONS[facet]:
            for section in _facet_sections(documents, kinds, key):
                shown = (
                    _facet_section(key, section, selling_reference)
                    if lang is None
                    else _facet_section(key, section, selling_reference, lang=lang)
                )
                if shown is not None:
                    sections.append(shown)
        if facet == "mining" and mining_candidate is not None and lang is not None:
            estimate = _mining_facet_estimate(mining_candidate, lang, terms_code)
            score = next((section for section in sections if section.key == "score"), None)
            if estimate and score is not None:
                score.blocks = estimate + [
                    (kind, payload)
                    for kind, payload in score.blocks
                    if not (isinstance(payload, Gap) and payload.key == "score")
                    and not (isinstance(payload, BlockText) and payload.key == "score_mining_only")
                    and not (isinstance(payload, BlockText) and payload.key == "score_mining_avoidance")
                ]
        if facet == "todo":
            closing = [found for kinds, key in FACET_LANDMARK_FACTS if (found := _facet_fact(documents, kinds, key))]
            if closing:
                marks = next((s for s in sections if s.key == "landmarks"), None)
                if marks is None:
                    marks = Section(LANDMARKS_TITLE if lang is None else lang.tr(N_("Repères")), key="landmarks")
                    sections.append(marks)
                for fact in closing:
                    marks.p(
                        f"{fact.label} : {fact.value}"
                        if lang is None
                        else lang.tr("{0} : {1}").format(fact.label, fact.value)
                    )
        out[facet] = Document(
            name=facet,
            status="",
            facts=facts,
            sections=sections,
            kind="facet",
        )
    return out


def facet_summary(document: Document, facet: str, *, lang: Lang | None = None) -> list[tuple[str, str]]:
    """Le sommaire d'une facette : (ancre, mot) de ses sections présentes, dans leur ordre ; rien sous deux. Les
    consignes et les chiffres des cartes (« card:… », « metrics:… ») mènent à la première."""
    entries: list[tuple[str, str]] = []
    translate = lang.tr if lang is not None else tr
    for key, label in FACET_SUMMARY.get(facet, ()):
        first = next((s.key for s in document.sections if s.key == key or s.key.startswith(key + ":")), None)
        if first is not None:
            title = (
                next(s.title for s in document.sections if s.key == first)
                if key
                in {local_activity_present.DETAIL_KEY, activity_scenario_present.DETAIL_KEY, "other_ground_routes"}
                else translate(label)
            )
            if lang is not None and key == "targets_here":
                title = lang.tr("Quoi miner ici")
            entries.append((first, title))
    return entries if len(entries) >= 2 else []


# « Quoi faire » ouvre sur les consignes de Stratégie pour ce système (spécification 7.3 et 7.5)
CONSIGNES_TITLE = N_("Consignes de Stratégie")
NO_CONSIGNE_WORDS = N_("Aucune consigne de Stratégie pour ce système : rien à y défendre ni à y attaquer ce cycle.")
NO_CONSIGNE_RADIUS_WORDS = N_(
    "Aucune consigne de Stratégie pour ce système : rien à y défendre ni à y attaquer ce cycle, ou il est hors du rayon"
    " de l'écran Stratégie ({0} AL)."
)
NO_DASHBOARD_WORDS = N_("Le tableau de bord de Stratégie se calcule : ses consignes pour ce système arrivent.")
CONSIGNES_AGE_WORDS = N_("Consignes du tableau de bord de Stratégie, calculé {0}.")


def activity_history_notice(language: Lang, *, failed: bool = False) -> Document:
    section = Section(language.tr("Mes mesures"), key="activity_history")
    section.note(
        language.tr(N_("Les observations de combat et de marchandises rares n’ont pas pu être chargées."))
        if failed
        else language.tr(N_("Chargement des observations de combat et de marchandises rares…"))
    )
    return Document("", "", [], [section], kind="activity_history")


def dashboard_cards(view: Mapping[str, Any] | None, address: int | None) -> list[dict[str, Any]]:
    """Les cartes d'un système dans un tableau de bord, une fois chacune, dans l'ordre des sections."""
    seen: set[str] = set()
    found: list[dict[str, Any]] = []
    for section in (view or {}).get("sections") or []:
        for card in section.get("cards") or []:
            key = str(card.get("key"))
            if address is not None and card.get("address") == address and key not in seen:
                seen.add(key)
                found.append(card)
    return found


def consignes_document(
    view: Mapping[str, Any] | None,
    address: int | None,
    now: datetime,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Document:
    """Les consignes de Stratégie pour un système, en document (« cards ») : une section par carte du dernier tableau
    de bord, quel que soit son âge, qu'une note dit, dans la langue de l'interface comme les cartes de l'écran
    Stratégie ; sans carte, pourquoi ; sans tableau de bord, qu'il se calcule."""
    translate = lang.tr if lang is not None else tr
    language = lang if lang is not None else i18n.interface()
    code = (terms_code or language.code) if lang is not None else terms.language()
    title = translate(CONSIGNES_TITLE)
    if view is None:
        return Document(
            "", "", [], [Section(title, [("note", translate(NO_DASHBOARD_WORDS))], key="card:none")], kind="cards"
        )
    cards = dashboard_cards(view, address)
    sections = strategy.card_sections(cards, units.control_units(language), code)
    if not sections:
        radius = view.get("radius_ly")
        text = (
            translate(NO_CONSIGNE_RADIUS_WORDS).format(f"{float(radius):.0f}")
            if radius
            else translate(NO_CONSIGNE_WORDS)
        )
        sections = [Section(title, [("p", text)], key="card:none")]
    stamp = view.get("generated_at")
    if isinstance(stamp, str) and stamp:
        hours = max(0.0, (now - parse_timestamp(stamp)).total_seconds() / 3600)
        age = say(Ago(hours), language, code) if lang is not None else track_view.age(hours)
        sections[-1].note(translate(CONSIGNES_AGE_WORDS).format(age))
    return Document("", "", [], sections, kind="cards")


def bgs_goal_summary(context: bgs_goals.GoalContext, rules: Any, *, lang: Any, terms_code: str) -> tuple[str, ...]:
    """The private compact summary; no public card or ranking is changed."""
    return bgs_goal_present.summary(context, rules, lang=lang, terms_code=terms_code)


def bgs_goal_state_limits(state: Any, *, lang: Any, terms_code: str) -> tuple[str, ...]:
    """Share the catalogue's qualified limits with the local detail renderer."""
    return bgs_goal_present.state_limits(state, lang=lang, terms_code=terms_code)


def local_bgs_document(context: bgs_goals.GoalContext, rules: Any, *, lang: Any, terms_code: str) -> Document:
    """Compose only the player's local goal projection."""
    return bgs_goal_present.document(context, rules, lang=lang, terms_code=terms_code)


def bgs_goal_editor_context(
    context: bgs_goals.GoalContext, goal: bgs_goals.Goal, rules: Any, *, lang: Any, terms_code: str
) -> tuple[str, ...]:
    """Explain received conflict facts beside an unconfirmed editor draft."""
    return bgs_goal_present.editor_context(context, goal, rules, lang=lang, terms_code=terms_code)


def local_consignes_document(
    view: Mapping[str, Any] | None,
    address: int | None,
    now: datetime,
    context: bgs_goals.GoalContext | None,
    rules: Any,
    *,
    lang: Any,
    terms_code: str,
    error: str | None = None,
) -> Document:
    """Overlay private BGS advice in both sheet paths, retaining other activities."""
    language = lang if isinstance(lang, i18n.Lang) else i18n.lang(lang)
    base = consignes_document(view, address, now, lang=language, terms_code=terms_code)
    if context is not None and context.system_address != address:
        context = None
        error = "context_changed"
    selected = context.document.selected_faction if context is not None else None
    entry = context.document.entry(selected) if context is not None and selected is not None else None
    if error is None and (entry is None or entry.goal is None):
        return base
    followed = view.get("faction") if view is not None else None
    bgs_keys = {f"card:{card['key']}" for card in dashboard_cards(view, address) if card.get("kind") == "bgs"}
    sections: list[Section] = []
    for section in base.sections:
        if section.key in bgs_keys:
            if error is not None or followed is None or followed == selected:
                continue
            qualification = language.tr(N_("Conseil général pour la faction suivie : {faction}.")).format(
                faction=followed
            )
            section = replace(section, blocks=[("note", qualification), *section.blocks])
        sections.append(section)
    if error is not None:
        local = Section(language.tr(N_("Objectif BGS")), key="card:bgs_goal:error")
        local.note(
            language.tr(
                N_(
                    "Les données de l’objectif sont illisibles. Le conseil BGS reste indisponible tant "
                    "qu’elles ne peuvent pas être lues."
                )
            )
        )
        return Document("", "", [], [local, *sections], kind="cards")
    local_document = local_bgs_document(context, rules, lang=language, terms_code=terms_code)
    return Document("", "", [], [*local_document.sections, *sections], kind="cards")


def _preview_ground_routes(document: Document, lang: Lang) -> Document:
    """Keep four distinct targets above the score, with one local jump to all remaining trips."""
    section = sheet.section_by_key(document, "targets_here")
    if section is None:
        return document
    for index, (kind, table) in enumerate(section.blocks):
        if kind != "table" or table.key != "ground_routes" or len(table.rows) <= 4:
            continue
        preview, remaining = [], []
        targets = set()
        for row in table.rows:
            site_mineral = tuple(row[:2])
            if len(preview) < 4 and site_mineral not in targets:
                preview.append(row)
                targets.add(site_mineral)
            else:
                remaining.append(row)
        title = lang.tr(N_("Autres trajets de surface ({0})")).format(lang.num(len(remaining)))
        extra = Section(title, key="other_ground_routes")
        extra.table(replace(table, rows=remaining))
        blocks = section.blocks.copy()
        blocks[index : index + 1] = [("table", replace(table, rows=preview)), ("section_link", extra)]
        sections = [replace(section, blocks=blocks) if item is section else item for item in document.sections]
        return replace(document, sections=[*sections, extra])
    return document


def facet_html(
    document: Document,
    facet: str,
    colors: Mapping[str, str] | None = None,
    *,
    lang: Lang | None = None,
    interactive_quotes: bool = False,
) -> str:
    """Une facette en HTML : son sommaire (des liens vers les ancres des titres), puis son document ; rien à montrer,
    la phrase qui le dit."""
    translate = lang.tr if lang is not None else tr
    if not document.facts and not document.sections:
        return "<p>" + html.escape(translate(FACET_EMPTY[facet])) + "</p>"
    if facet == "mining":
        document = _preview_ground_routes(document, lang or i18n.interface())
    entries = facet_summary(document, facet, lang=lang)
    body = render_html_doc(document, header=False, colors=colors, lang=lang, interactive_quotes=interactive_quotes)
    if not entries:
        return body
    # les liens à la couleur des titres où ils mènent : le bleu des liens de Qt ne se lit pas sur un fond sombre
    ink = {**HTML_COLORS, **(colors or {})}["heading"]
    links = " · ".join(
        f'<a href="#{html.escape(key)}" style="color:{ink}">{html.escape(label)}</a>' for key, label in entries
    )
    return f'<p style="margin:0 0 6px 0">{links}</p>' + chr(10) + body


# Aucun système à montrer : ce que l'écran Ici dit à la place de ses zones
WAITING_POSITION = N_("En attente de ta position : lance Elite Dangerous ou charge ta partie")
JOURNALS_OFF = {
    "other": N_(
        "Un autre Emerit collecte déjà : cette fenêtre n'écoute ni les journaux ni EDDN, ta position n'y arrive pas."
    ),
    "missing": N_("Dossier des journaux introuvable ({0}) : Emerit ne peut pas lire ta position."),
    "off": N_("Lecture des journaux coupée pour cette session : Emerit ne suit pas ta position."),
}
ORIENTATION = (
    N_("Où je suis : l'écran Ici suit le système où tu es, ce qu'on y fait et ce qui reste à vérifier."),
    N_("Où aller : l'écran Destinations classe les systèmes où gagner des mérites, par rendement estimé."),
    N_("Quoi défendre : l'écran Stratégie dit ce qu'il faut défendre ou attaquer avant le tick."),
)


def here_unevaluated_empty() -> dict[str, Any]:
    """Un système que rien n'évalue (position sans adresse, aucune évaluation) : le bandeau dit pourquoi ; à la place
    des zones C à F, qui n'auraient rien à montrer, l'invitation et les deux boutons de l'écran vide."""
    return {"title": tr("En attendant : cherche un système connu, ou vois où aller gagner des mérites."), "lines": []}


def here_empty(journal: Mapping[str, Any] | None, *, first: bool) -> dict[str, Any]:
    """L'écran Ici sans système : la phrase d'attente, ou pourquoi ta position n'arrive pas quand les journaux ne sont
    pas lus (`AppEngine.journal_status`), sans renvoi à une commande ; au premier lancement, tant qu'aucun système n'a
    été suivi, trois lignes d'orientation (où je suis, où aller, quoi défendre)."""
    journal = journal or {}
    why = str(journal.get("why") or "")
    if journal and not journal.get("reading") and why in JOURNALS_OFF:
        title = tr(JOURNALS_OFF[why]).format(journal.get("path") or "?")
    else:
        title = tr(WAITING_POSITION)
    return {"title": title, "lines": [tr(line) for line in ORIENTATION] if first else []}


# Le nom de chaque tâche du moteur dans la langue de l'interface : le même dans la table des tâches de l'écran
# Collecte, dans l'infobulle de la santé permanente et dans les messages passagers de la barre d'état
JOB_NAMES = {
    "rescan": N_("relecture des journaux"),
    "derive": N_("tables dérivées des journaux"),
    "role_context": N_("paramètres des vaisseaux"),
    "candidates": N_("classement des destinations"),
    "markets": N_("marchés (Ardent)"),
    "powerplay": N_("états Powerplay (Spansh)"),
    "sites": N_("listes communautaires"),
    "enrich": N_("enrichissement des meilleures destinations (Spansh)"),
    "history": N_("historique des factions (archives EDDN)"),
    "prune": N_("élagage de la base"),
    "discord": N_("partage Discord automatique"),
    "factions": N_("factions des stations (dump Spansh local)"),
    "update": N_("mise à jour d'Emerit"),
}
JOB_RUNNING = N_("en cours")
JOB_DISABLED = N_("désactivée")
JOB_REQUESTED = N_("demandée ({0})")
JOB_REQUEST_REASONS = {
    **{reason: reason for reason in archive_zones.ZONE_DELAYS},
    "fiche": N_("fiche ouverte"),
    "intervalle": N_("vérification périodique"),
    "startup validation": N_("vérification au démarrage"),
    "vaisseaux": N_("paramètres des vaisseaux"),
    "profil": N_("profil"),
    "journaux": N_("journaux"),
    "market selection": N_("choix de marché modifié"),
    "market selection local repair": N_("vérification du choix de marché"),
    "market selection changed during calculation": N_("choix de marché modifié pendant le calcul"),
}
JOB_NEVER = N_("jamais exécutée")
JOB_STATUSES = {"ok": N_("ok"), "erreur": N_("erreur"), "roles_pending": N_("en attente"), "deferred": N_("reporté")}
JOB_NOW = N_("maintenant")
JOB_IN = N_("dans {0}")


def job_name(job: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Le nom d'une tâche dans la langue de l'interface ; à défaut, celui du moteur."""
    name = str(job.get("name") or "")
    translate = tr if lang is None else lang.tr
    return translate(JOB_NAMES[name]) if name in JOB_NAMES else str(job.get("label") or name)


def job_wait(seconds: float, *, lang: Lang | None = None) -> str:
    """L'attente avant le prochain passage d'une tâche (« 45 min », « 4 j 2 h »), jamais sous la minute : « dans
    0 min » ne dit rien. La même dans la table de l'écran Collecte et dans l'infobulle de la santé."""
    hours = max(float(seconds), 60.0) / 3600.0
    return track_view.duration(hours) if lang is None else track_view.duration(hours, lang=lang)


def job_row(job: dict[str, Any], now: datetime, *, lang: Lang | None = None) -> list[str]:
    translate = tr if lang is None else lang.tr
    formats = {} if lang is None else {"lang": lang}
    if job.get("running"):
        state = translate(JOB_RUNNING)
    elif not job.get("enabled"):
        state = translate(JOB_DISABLED)
    elif job.get("requested"):
        reason = job["requested"]
        if isinstance(reason, str) and reason in JOB_REQUEST_REASONS:
            reason = translate(JOB_REQUEST_REASONS[reason])
        state = translate(JOB_REQUESTED).format(reason)
    else:
        status = job.get("last_status")
        if status in JOB_STATUSES:
            state = translate(JOB_STATUSES[status])
        elif status:
            state = str(status)
        else:
            state = "?" if job.get("last_finished_at") else translate(JOB_NEVER)
    # les mêmes mots que l'infobulle de la santé, où mène le clic : « il y a 2 h », « dans 4 j 2 h »
    hours = age_hours(now, job.get("last_finished_at")) if job.get("last_finished_at") else None
    last = ago_text(hours, **formats) if hours is not None else ("?" if job.get("last_finished_at") else "-")
    due = job.get("due_in_seconds")
    if due is None:
        upcoming = "-"
    elif due <= 0:
        upcoming = translate(JOB_NOW)
    else:
        upcoming = translate(JOB_IN).format(job_wait(due, **formats))
    return [job_name(job, **formats), state, last, upcoming, job_summary(job, **formats)]


CANDIDATE_COLUMN_HELP = (
    N_(
        "Rang dans le dernier classement calculé : statut, puis score (mérites par heure théoriques) quand il existe,"
        " puis prix retenu, niveau de RES, distance. Clic sur un en-tête : tri sur la colonne, re-clic : sens inverse ;"
        " Maj+clic : ajoute un niveau de tri (trie dans les groupes du niveau précédent) ; Ctrl+clic :"
        " retire la colonne."
    ),
    N_(
        "Mérites par heure estimés pour la meilleure activité choisie dans ce système. Pour le minage, le calcul"
        " combine le débit, les mérites par tonne et la part du temps passée à miner. La confiance A repose sur un"
        " débit et un rendement mesurés ici. B utilise tes mesures ici ou ailleurs. C signale une donnée manquante,"
        " ancienne ou estimée. Survole le score pour voir les facteurs."
    ),
    N_(
        "Activité : celle qui paie le mieux ici parmi celles que tu pratiques, et dont vient le score. Les primes"
        " ne paient qu'en {0} et en {1} (jamais en {2}, sauf chez Archon Delaine) et demandent un terrain connu :"
        " RES, balise de navigation d'un système habité ou chasse déjà mesurée ici. Le minage suit sa chaîne complète."
        " Survol : ce que vaut chaque activité pratiquée ici."
    ),
    N_(
        "Mérites par tonne pour la vente au prix retenu, avec les bonus et les pénalités applicables. Le détail"
        " du minage indique comment la cargaison est évaluée à partir du panier, du ratio des ventes passées ou du"
        " seul prix retenu. Une station fixe qui cote le minerai peut acheter toute ta soute."
    ),
    N_(
        "Système. Clic : son détail sous la table ; double-clic ou Entrée : ouvrir la fiche ; clic droit : le menu du"
        " système."
    ),
    N_("Copier le nom du système dans le presse-papiers, à coller dans la carte de la galaxie."),
    N_("Vaisseau utilisé pour le taux de l’activité en tête. La fiche du système compare les montages de minage."),
    N_(
        "Distance en années-lumière au lieu de départ (« Départ des distances », dans « Ce que j'évalue » : ta"
        " dernière position connue, ou le système que tu choisis), recalculée à chaque affichage."
    ),
    N_(
        "Front : distance en années-lumière à ta ligne de front, le système {0} ou {1} de ta puissance le plus"
        " proche (un système {2} ne fait pas front) (base du BFP, la pénalité au-delà de la ligne de front)."
        " Survol : le système et son état."
    ),
    N_("Puissance contrôlante observée (EDDN, Spansh ou tes journaux)."),
    N_("État Powerplay observé : {0}, {1}, {2} (cibles en {4}) ; {3} écarté."),
    N_(
        "Dernier état BGS observé de la faction propriétaire de la station retenue, ou état du système à défaut."
        " L’estimation de vente peut tenir compte d’un changement observé chez la faction après le relevé de prix."
        " Elle dépend alors du maintien de cet état. Survole la cellule pour lire la faction, ses états et la date."
    ),
    N_(
        "Effet Powerplay de ton action dans ce système ({0}, {1} ou {2}) et bonus de mérites associé ({0} +15 % pour"
        " Arissa ; le bonus de la ⌖ cible Powerplay de ta puissance n'est pas dans les journaux : tu la relèves, jour"
        " par jour)."
    ),
    N_(
        "Taux du système pour la vente de minerai, rapporté à la loi de base (puissance non vulnérable, SSP et BFP"
        " {0}) : vulnérabilité de la puissance visée (Zemina Torval ×1,5, seule puissance vulnérable à la"
        " vente de minerai) × pénalités SSP et BFP (mesurées ici par tes ventes ou tes dons, sinon apprises sur tes"
        " mesures, sinon tirées du fichier de règles). « ~ » : estimé, pénalités non mesurées ici. Survol : le détail."
        " Filtre « vulnérable au minage »."
    ),
    N_(
        "Niveau de RES connu, du plus dangereux au plus pauvre : {0} ({1}). Plus la menace est haute, plus les"
        " astéroïdes donnent de matière à moins de 20 km du site (25 à 100 % de plus)."
    ),
    N_(
        "Site de minage. Astéroïdes : classe de l'anneau qui porte le RES ({0}), « ? » si l'anneau du RES n'est pas"
        " identifié (classes de tout le système). Minage planétaire (Rhino) : corps posable retenu et sa classe ({1})."
    ),
    N_(
        "Hotspots du système, les mieux payés en premier. « Aucun (relevé) » indique que les relevés complets de"
        " tous les anneaux connus sont vides. « À vérifier » indique une couverture incomplète. Survole un hotspot"
        " pour voir le prix et savoir si le relevé identifie son anneau."
    ),
    N_(
        "Recoupement certain d'un hotspot et d'un RES : le RES est dans la zone du hotspot, pas seulement sur le même"
        " anneau. Deux sources : noté (relevé par toi dans la carte du système, barre de l'écran Ici) ou listé"
        " (une liste communautaire nomme la marchandise et le niveau). Les prospections seules ne confirment pas"
        " ce recoupement. « - » : rien ne le prouve,"
        " même quand un RES et un hotspot sont connus sur le même anneau. Survol : chaque recoupement, sa preuve et le"
        " bonus de fragments. Filtre « hotspot + RES »."
    ),
    N_("Meilleure station de vente accessible au pad du profil."),
    N_("Pad maximal de la station retenue (S, M, L)."),
    N_(
        "Marchandise retenue pour le site et les méthodes choisies. L’estimation au laser utilise les relevés de"
        " prospection de cette classe d’anneau. ◉ indique un hotspot documenté du minerai. Le détail précise les"
        " méthodes attestées, les outils à confirmer et les corps accessibles au Rhino."
    ),
    N_(
        "Meilleur prix de vente connu (crédits par tonne). Un astérisque : prix soutenu par un objectif"
        " communautaire en cours, voir les notes."
    ),
    N_(
        "« ~ » indique une estimation fondée sur les relevés de prospection au laser de cette classe d’anneau."
        " Plusieurs relevés peuvent concerner le même astéroïde."
    ),
    N_(
        "Quantité demandée lors du relevé. Une station fixe qui cote le minerai peut acheter toute ta soute."
        " Vérifie le prix proposé à quai pour ta cargaison."
    ),
    N_(
        "Âge du dernier relevé direct du prix. Vert si le relevé est récent, ambre s’il est à vérifier, rouge s’il"
        " est ancien et gris si sa date est inconnue. Un ancien prix d’achat de minerai reste évalué. Le survol donne"
        " les dates et les sources du prix retenu."
    ),
    N_(
        "Pénalités de déstabilisation affichées par le jeu, relevées par toi dans l'écran Ici : SSP / BFP, S {0}, M"
        " {1}, H {2}, VH {3} ; « ~ » déduites de tes relevés ; « - » non relevées ; « – » sans objet"
        " (système de ta puissance ou inoccupé : elles ne pèsent qu'en {4}, et les filtres SSP et BFP ignorent ces"
        " lignes). En {4}, elles entrent dans le score : multiplicateurs mesurés sur tes ventes et tes dons, sinon"
        " ceux du fichier de règles."
    ),
    N_("Population du système (base de la résistance propre, SSP) : k milliers, M millions, G milliards."),
    N_(
        "Porte-vaisseaux de forteresse (Stronghold Carrier) : ne se déploie qu'en système {0}. « - » sans objet hors"
        " {0} ;"
        " absent = vérifié par ton honk ce cycle ; présent = connu (station ou signal) ; « ? » à confirmer sur"
        " place."
    ),
    N_(
        "Vérifications faites par toi : C Stronghold Carrier absent, R RES confirmé par un drop, T teneur mesurée,"
        " E emplacements d'extraction planétaire vus, V vente appariée à des mérites."
    ),
    N_(
        "Statut : vérifié (rien ne reste à confirmer sur place), à confirmer sur place (liste dans la dernière"
        " colonne), écarté (raison dans la dernière colonne)."
    ),
    N_("Ce qu'il reste à confirmer sur place, puis les notes et raisons de l'évaluation."),
)
assert len(CANDIDATE_COLUMN_HELP) == len(CANDIDATE_COLUMNS)


def _short_forms(family: str, keys: Sequence[str], *, terms_code: str | None = None) -> str:
    """« métal = métallique, riche = riche en métaux… » : les formes courtes d'une famille et le terme entier, dans les
    termes affichés, pour les infobulles des colonnes étroites."""
    pairs = []
    for key in keys:
        short, word = terms.term(family, key, terms_code, short=True), terms.term(family, key, terms_code)
        pairs.append(word if short == word else f"{short} = {word}")
    return ", ".join(pairs)


def _terms_tip(
    family: str, keys: Sequence[str], *, short: bool = False, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """L'infobulle des termes d'une cellule qui en montre plusieurs (« métal,glace ») : celle de chaque terme
    (`terms.tip` : son nom entier, son statut, l'autre client), l'une après l'autre."""
    return "\n".join(
        tip
        for key in keys
        if (
            tip := terms.tip(family, key, lang=terms_code, translate=lang.tr if lang is not None else None, short=short)
        )
    )


def signal_name_text(level: str = "res_hazardous", *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Le nom entier du signal d'un RES : « le nom du signal en jeu : … » seulement pour un terme relevé ; un libellé
    d'Emerit (le site du client anglais, à confirmer) n'est jamais présenté comme celui du jeu."""
    name = terms.term("site", level, terms_code)
    translate = tr if lang is None else lang.tr
    if terms.status("site", level, terms_code) in terms.PROVEN:
        return translate(N_("le nom du signal en jeu : {0}")).format(name)
    return translate(N_("libellé d'Emerit, nom du signal en jeu à confirmer : {0}")).format(name)


def historical_candidate_column_help(*, terms_code: str | None = None) -> tuple[str, ...]:
    """Explain recorded state vocabulary without applying current ranking rules."""
    warning = tr("Valeur conservée du calcul précédent ; réglages actuels non vérifiés.")
    helps = [warning] * len(COLUMN_KEYS)
    states = (terms.term("pp_state", key, terms_code) for key in ("Exploited", "Fortified", "Stronghold", "Unoccupied"))
    helps[COLUMN_INDEX["state"]] = (
        tr(
            "État Powerplay enregistré dans ce résultat. Noms avec le réglage actuel des termes du jeu :"
            " {0}, {1}, {2}, {3}. Les noms d’état du tableau utilisent la langue des termes du calcul précédent"
            " si elle est connue, sinon le réglage actuel."
        ).format(*states)
        + "\n"
        + warning
    )
    return tuple(helps)


def candidate_column_help(
    rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None
) -> tuple[str, ...]:
    """Les infobulles des colonnes, traduites ; celle des pénalités cite ses multiplicateurs depuis le fichier de
    règles, jamais depuis une phrase écrite à la main. Les termes du jeu qu'elles nomment (états, niveaux) sont ceux de
    l'affichage, remplis ici (`terms`), jamais écrits dans la phrase."""
    translate = tr if lang is None else lang.tr
    helps = [translate(text) for text in CANDIDATE_COLUMN_HELP]
    state = {
        key: terms.term("pp_state", key, terms_code) for key in ("Unoccupied", "Exploited", "Fortified", "Stronghold")
    }
    effect = {key: terms.term("effect", key, terms_code) for key in ("undermining", "reinforcement", "acquisition")}
    filled = {
        "front": (state["Fortified"], state["Stronghold"], state["Exploited"]),
        "state": (
            state["Exploited"],
            state["Fortified"],
            state["Stronghold"],
            state["Unoccupied"],
            effect["undermining"],
        ),
        "doing": (effect["acquisition"], effect["reinforcement"], effect["undermining"]),
        "rate": (penalty_level("standard", terms_code=terms_code),),
        "penalties": (
            *(penalty_level(level, terms_code=terms_code) for level in PENALTY_LEVELS),
            effect["undermining"],
        ),
        "carrier": (state["Stronghold"],),
        "activity": (effect["undermining"], effect["reinforcement"], effect["acquisition"]),
        "res": (
            ", ".join(terms.term("site", level, terms_code, short=True) for level in RES_ORDER),
            signal_name_text(lang=lang, terms_code=terms_code),
        ),
        "site": (
            _short_forms("ring_class", RING_CLASSES, terms_code=terms_code),
            _short_forms("body_class", terms.keys("body_class"), terms_code=terms_code),
        ),
    }
    for key, words in filled.items():
        helps[COLUMN_INDEX[key]] = helps[COLUMN_INDEX[key]].format(*words)
    index = COLUMN_INDEX["penalties"]
    helps[index] += "\n" + ssp_definition(rules, lang=lang, terms_code=terms_code)
    helps[index] += "\n" + bfp_definition(rules, lang=lang, terms_code=terms_code)
    return tuple(helps)


FLAG_HELP = {
    "C": N_("C : absence de Porte-vaisseaux de forteresse vérifiée par ton honk, ce cycle"),
    "R": N_("R : RES de l'anneau visé confirmé par ton drop de supercroisière ou ta note"),
    "T": N_("T : teneur mesurée par tes prospections sur l'anneau du site"),
    "E": N_("E : emplacements d'extraction planétaire vus par toi (signaux FSS) sur le corps retenu"),
    "V": N_("V : vente de minerai appariée à des mérites dans tes journaux"),
}
GUIDE_STATE_HELP = {
    DONE: N_("✓ fait, d'après tes journaux"),
    TODO: N_("☐ à faire sur place"),
    WAIT: N_("… en cours : pas encore établi"),
    BAD: N_("✗ problème constaté"),
    INFO: N_("· information"),
}
VERDICT_HELP = N_(
    "Verdict sur l'anneau où tu es (dernier drop ou session en cours) : CHANGER D'ANNEAU quand une autre option du"
    " système promet au moins {0} de mérites par tonne de plus (marge `next_margin` de la section [verification]"
    " des règles), CONTINUER sinon. Les relevés ne confirment pas le nombre d'astéroïdes distincts ; les parts"
    " issues des classements restent à confirmer. VENDRE quand la soute est (presque) pleine : ce que la raffinerie"
    " traite soute pleine ressort sans mérite dès qu'une place se libère. Fais de la place (drones en trop) ou va"
    " vendre. À ÉVITER indique pourquoi le système est écarté."
)


def verdict_help(rules: GameRules, *, lang: Lang | None = None) -> str:
    """Show the configured margin in the captured interface language."""
    ui = lang or i18n.interface()
    translate = ui.tr
    text = translate(VERDICT_HELP).format(ui.pct(rules.verification.next_margin, digits=0))
    if rules.state_prices.demand_limits_sale:
        text += " " + translate(N_("VENDRE s’applique aussi quand ta cargaison atteint la limite de vente du marché."))
    return text


TERM_FAMILY_LABELS = {
    "pp_state": N_("États Powerplay"),
    "bgs_state": N_("États des factions"),
    "war_type": N_("Types de conflit"),
    "allegiance": N_("Allégeances"),
    "government": N_("Gouvernements"),
    "economy": N_("Économies"),
    "station_economy": N_("Économies des stations"),
    "station_service": N_("Services des stations"),
    "security": N_("Sécurité"),
    "penalty_level": N_("Niveaux de pénalité"),
    "penalty_name": N_("Pénalités"),
    "combat_rank": N_("Rangs de combat"),
    "commodity": N_("Marchandises"),
    "ring_class": N_("Classes d'anneau"),
    "reserve": N_("Réserves"),
    "body_class": N_("Classes de corps"),
    "volcanism": N_("Volcanisme"),
    "volcanism_intensity": N_("Intensité du volcanisme"),
    "site": N_("Sites"),
    "mining_tool": N_("Outils de minage"),
    "effect": N_("Effets Powerplay"),
    "activity": N_("Activités"),
    "squadron_advantage": N_("Avantages d'escadron"),
    "item": N_("Objets"),
    "material": N_("Matériaux"),
    "limpet": N_("Drones"),
}


LEGEND_SQUAD = N_("★ cible d'escadron")
LEGEND_PERSO = N_("☆ cible perso")
LEGEND_SQUAD_TIP = N_("Cible d'escadron : un système que ton escadron choisit, partagé dans ses messages Discord")
LEGEND_PERSO_TIP = N_("Cible perso : un système que tu choisis pour toi, jamais partagé")
LEGEND_FOCUS_TIP = N_(
    "La {0} : le système que ta puissance désigne chaque jour dans le jeu (trois par jour, le viseur de la carte"
    " Powerplay) ; tes mérites de déstabilisation y gagnent +{1}. Tu ne la choisis pas : tu la relèves, jour par jour,"
    " dans la fiche du système ou la ligne « Relevés » de l'écran Ici."
)


def focus_percent(value: float, *, lang: Lang | None = None) -> str:
    """Format the target bonus in its captured interface language."""
    return f"{value:.0%}".replace("%", " %" if (i18n.interface() if lang is None else lang).source else "%")


def rules_glossary(rules: GameRules, *, lang: Lang, terms_code: str | None = None, power: str | None = None) -> Section:
    """Reuse visible help in the Rules document without reading data or changing its language."""
    translate = lang.tr
    section = Section(translate(N_("Lexique et légende des signes")), key="rules-glossary")
    detail = (
        translate(LEGEND_FOCUS_TIP).format(
            focus_name(power, translate), focus_percent(rules.focus_bonus(power, True), lang=lang)
        )
        if power
        else translate(N_("Ta puissance désigne cette cible dans le jeu. Tu peux la relever dans la fiche du système."))
    )
    section.p(translate(N_("Signes des cibles")))
    section.table(
        Table(
            (translate(N_("Signe")), translate(N_("Signification"))),
            [
                [translate(LEGEND_SQUAD), translate(LEGEND_SQUAD_TIP)],
                [translate(LEGEND_PERSO), translate(LEGEND_PERSO_TIP)],
                [focus_name(power, translate, mark=True), detail],
            ],
        )
    )
    section.p(translate(N_("Colonnes de l'écran Destinations")))
    help_texts = candidate_column_help(rules, lang=lang, terms_code=terms_code)
    section.table(
        Table(
            (translate(N_("Colonne")), translate(N_("Signification"))),
            [[translate(title), help_texts[index]] for index, title in enumerate(CANDIDATE_COLUMNS) if title],
        )
    )
    section.p(translate(N_("Signes et verdict")))
    signs = [[flag, translate(text)] for flag, text in FLAG_HELP.items()]
    signs.extend([["", translate(text)] for text in GUIDE_STATE_HELP.values()])
    signs.append([translate(N_("Verdict")), verdict_help(rules, lang=lang)])
    section.table(Table((translate(N_("Signe")), translate(N_("Signification"))), signs))
    section.p(translate(N_("Tâches de l'écran Collecte")))
    section.table(
        Table(
            (translate(N_("Tâche")), translate(N_("Signification"))),
            [[translate(JOB_NAMES[key]), translate(text)] for key, text in JOB_HELP.items() if key in JOB_NAMES],
        )
    )
    code = terms.language(terms_code)
    for family in terms.families():
        section.p(translate(TERM_FAMILY_LABELS[family]))
        rows = []
        for key in terms.keys(family):
            word = terms.term(family, key, code)
            description = terms.tip(family, key, code, translate=translate).replace("\n", " · ")
            if not description:
                description = translate(terms.SHOWN_WORDS[(code, terms.status(family, key, code))])
            rows.append([word, description])
        rows.sort(key=lambda row: terms.fold(row[0]))
        section.table(Table((translate(N_("Terme du jeu")), translate(N_("Ce qu'Emerit en sait"))), rows))
    return section


JOB_COLUMN_HELP = (
    N_("Tâche automatique du moteur."),
    N_("État : ok, erreur (message dans le résumé), en cours, demandée, désactivée."),
    N_("Fin de la dernière exécution."),
    N_("Prochaine exécution prévue ; « maintenant » si elle est due."),
    N_("Résumé de la dernière exécution."),
)


def commodity_help(
    symbol: str | None, rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    """Le nom du client et ce que vaut ce terme (`terms.tip` : la colonne montre la forme courte, l'autre client),
    puis, sur une ligne, méthodes et anneaux (table communautaire), corps posables au Rhino, hotspots."""
    if not symbol:
        return None
    tip = terms.tip("commodity", symbol, lang=terms_code, translate=lang.tr if lang is not None else None, short=True)
    name = commodity_name(symbol, terms_code=terms_code)
    head = (tip if tip.startswith(name) else f"{name}\n{tip}") if tip else name
    parts: list[str] = []
    rings = rules.asteroid.get(symbol) or {}
    grouped = {}
    for ring in RING_CLASSES:
        if ring in rings:
            confirmed = rules.confirmed_methods(symbol, ring)
            key = tuple((m, m in confirmed) for m in rings[ring])
            grouped.setdefault(key, []).append(ring)
    for methods, ring_list in grouped.items():
        names = ", ".join(
            _ui_literal(lang, METHOD_LABELS[m])
            if certain
            else _ui_literal(lang, N_("{0} (à confirmer)")).format(_ui_literal(lang, METHOD_LABELS[m]))
            for m, certain in methods
        )
        parts.append(
            _ui_literal(lang, N_("{0} : anneaux {1}")).format(
                names, ", ".join(ring_class_text(r, terms_code, ui_lang=lang) for r in ring_list)
            )
        )
    bodies = rules.planetary.get(symbol)
    if bodies:
        parts.append(
            _ui_literal(lang, N_("Rhino : corps {0}")).format(
                ", ".join(terms.term("body_class", b, terms_code) for b in bodies)
            )
        )
    if symbol in rules.hotspots:
        parts.append(_ui_literal(lang, N_("hotspots possibles")))
    if not parts:
        return head
    # le nom seul quand les deux clients l'écrivent de même (« Bertrandite ; laser… », comme avant), sinon le nom et
    # son terme sur leurs lignes, puis le reste
    return f"{head}\n{' ; '.join(parts)}" if "\n" in head else f"{head} ; {' ; '.join(parts)}"


def verification_help(row: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    flags = verification_flags(row).replace(" ", "")

    def help_text(flag: str) -> str:
        if lang is not None and flag == "C":
            return lang.tr(N_("C : absence de {0} vérifiée par ton honk, ce cycle")).format(carrier_word(terms_code))
        return _ui_literal(lang, FLAG_HELP[flag])

    lines = [help_text(f) for f in "CRTEV" if f in flags]
    missing = [f for f in "CRTEV" if f not in flags]
    if missing:
        lines.append(_ui_literal(lang, N_("Non vérifié : {0}")).format(", ".join(help_text(f) for f in missing)))
    return "\n".join(lines)


def _demand_tooltip(c: dict[str, Any], now: datetime, rules: GameRules, *, lang: Lang | None = None) -> str | None:
    """Explain the station demand and the share of the selected mining hold the current rules let it buy."""
    demand = c.get("best_demand")
    if demand is None:
        return None
    evidence = c.get("evidence") or {}
    capacity = c.get("mining_capacity") or evidence.get("mining_capacity") or evidence.get("cargo_capacity")
    source = c.get("capacity_source") or evidence.get("capacity_source")
    text = _ui_literal(lang, N_("{0} t demandés par {1}")).format(
        _observed_count(demand, lang), c.get("best_station") or "?"
    )
    if c.get("best_price_observed_at"):
        text += _ui_literal(lang, N_(", relevé {0}")).format(fmt_ago(now, c["best_price_observed_at"], lang=lang))
    if capacity:
        whose = _ui_literal(
            lang,
            {
                "réglage": N_("ta soute de minage (réglage)"),
                "minage": N_("la soute de ton dernier vaisseau de minage"),
            }.get(str(source), N_("ta soute (vaisseau actuel)")),
        )
        if not rules.state_prices.demand_limits_sale:
            text += _ui_literal(
                lang,
                N_(". Les {1} t de {0} peuvent être vendues. Vérifie le prix proposé à quai pour ta cargaison."),
            ).format(whose, _observed_count(capacity, lang))
        else:
            share = min(1.0, float(demand) / float(capacity))
            text += _ui_literal(
                lang, N_(" ; {0} : {1} t, {2:.0%} vendable au prix affiché (au-delà, le prix chute)")
            ).format(whose, _observed_count(capacity, lang), share)
    return text


def _commodity_tooltip(
    c: dict[str, Any], rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    text = commodity_help(c.get("best_commodity"), rules, lang=lang, terms_code=terms_code) or ""
    quote = (c.get("evidence") or {}).get("mining_quote") or {}
    if quote.get("laser_hotspot_status") == "unknown" and quote.get("site"):
        label = (
            _ui_literal(lang, N_("Présence d’un hotspot à vérifier sur {0}.")).format(quote["site"])
            if quote.get("any_hotspot")
            else _ui_literal(lang, N_("{0} · hotspot à vérifier sur {1}.")).format(
                commodity_name(c.get("best_commodity"), terms_code=terms_code), quote["site"]
            )
        )
        text = (label + "\n" + text).rstrip()
    elif c.get("best_hotspot") and quote.get("laser_hotspot_status") == "confirmed" and quote.get("site"):
        text = (_ui_literal(lang, N_("◉ Hotspot confirmé sur {0}.")).format(quote["site"]) + "\n" + text).rstrip()
    elif c.get("best_hotspot"):
        options = (c.get("evidence") or {}).get("alternatives") or []
        best = next((o for o in options if o.get("commodity") == c.get("best_commodity")), None)
        where = _ui_literal(lang, N_(" sur {0}")).format(best["site"]) if best and best.get("site") else ""
        text = (
            _ui_literal(lang, N_("◉ hotspot relevé{0} (DSS : tes journaux, EDDN ou Spansh).\n{1}"))
            .format(where, text)
            .rstrip()
        )
    return text or None


# les gestes de la table, dans l'infobulle du système (un clic remplit le panneau de détail)
SYSTEM_GESTURES = N_(
    "clic : son détail sous la table ; double-clic ou Entrée : la fiche ; clic droit : le menu du système"
)


def system_facts(c: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> list[str]:
    """Ce que l'infobulle du système dit de lui : sa distance au départ, sa sécurité (« sécurité Low », jamais « Low »
    nu). Le panneau de détail les reprend, sans les gestes de la table."""
    facts = []
    if c.get("distance_ly") is not None:
        distance = amount_text(c["distance_ly"], lang=lang) if lang is not None else f"{c['distance_ly']:.0f}"
        facts.append(_ui_literal(lang, N_("{0} AL de la référence")).format(distance))
    if c.get("security"):
        facts.append(security_text(str(c["security"]), terms_code, ui_lang=lang))
    return facts


def _destination_score_explanation(c: Mapping[str, Any], *, lang: Lang | None = None) -> Any:
    """Project score details for the UI without changing the stored ranking."""
    score = c.get("merit_score")
    if not isinstance(score, Mapping):
        return score
    unavailable = not _mining_candidate_available(c)
    evidence = c.get("evidence")
    legacy = not isinstance(evidence, Mapping) or "mining_basket_receipt" not in evidence
    factor = score.get("merits_per_ton")
    projected = dict(score)
    projected["notes"], projected["loop_note_unavailable"] = project_mining_notes(score, evidence)
    if isinstance(factor, Mapping) and (unavailable or legacy):
        factor = dict(factor)
        if unavailable:
            factor.update(value=None, source=None, detail="")
        else:
            factor["detail"] = ""
        projected["merits_per_ton"] = factor
    if unavailable:
        projected.update(merits_per_hour=None, merits_per_hour_mining=None, confidence=None)
    return projected


def _ranked_activity(c: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the activity that supplied the published rate, including a genuine zero."""
    key, value = c.get("best_activity"), c.get("merits_per_hour_est")
    if not key or not sheet._finite_number(value) or exclusion_reason(c):
        return None
    return next(
        (
            item
            for item in c.get("activity_scores") or ()
            if isinstance(item, Mapping)
            and item.get("key") == key
            and item.get("merits_per_hour") == value
            and not item.get("blocked")
            and not item.get("avoided")
            and is_chosen(item, c.get("chosen_activities"))
            and mining_decision_available(item)
            and (key != MINING_ACTIVITY or _mining_candidate_available(c))
        ),
        None,
    )


def destination_score_summary(c: Mapping[str, Any], *, lang: Lang, terms_code: str) -> tuple[str, ...]:
    """Explain the winning activity using only its recorded ship, inputs and rate."""
    winner = _ranked_activity(c)
    if winner is None:
        return ()
    value = lang.tr("≈ {0} mérites/h, confiance {1}").format(
        lang.num(winner["merits_per_hour"]), c.get("score_confidence") or "?"
    )
    lines = [f"{activity_label(winner, lang=terms_code)} · {value}"]
    if ship := sheet.ranked_ship_label(c, lang=lang, detail=True):
        lines.append(ship)
    lines.extend(sheet.plain(line) for line in _activity_rate_inputs(c, winner, lang, terms_code))
    return tuple(lines)


def _ground_rate_basis(merit: Mapping[str, Any], lang: Lang) -> list[str]:
    """Describe the placement used in this estimate separately from its calibration sortie."""
    work = merit.get("rhino")
    rigs = work.get("rigs") if isinstance(work, Mapping) else None
    if "ground_placement" in merit:
        placement = merit["ground_placement"]
        text = sheet.ground_placement_text(placement, merit.get("merits_per_hour"), lang)
        if not text:
            return []
        rigs = placement["rank_rigs"]
    elif type(rigs) is int and sheet._finite_number(rigs) and rigs > 0:
        text = lang.ntr("{0} foreuse", "{0} foreuses", rigs).format(lang.num(rigs))
    else:
        return []

    lines = [text]
    unit = work.get("per_rig") if isinstance(work, Mapping) else None
    total = merit.get("tons_per_hour")
    if (
        sheet._finite_number(unit)
        and unit > 0
        and sheet._finite_number(rigs)
        and isinstance(total, Mapping)
        and sheet._finite_number(total.get("value"))
        and total["value"] == rounded_rig_rate(unit * rigs)
    ):
        lines.append(lang.tr(N_("{0} t/h par foreuse")).format(lang.decimal(unit)))
    return lines


def _mining_reference_lines(c: Mapping[str, Any], receipt: Mapping[str, Any], lang: Lang, code: str) -> list[str]:
    """Locate the proposed extraction and the target quote in the admitted mining estimate."""
    sale = receipt.get("selected")
    if receipt.get("state") not in ("complete", "partial", "not_historical") or not isinstance(sale, Mapping):
        return []
    if not _mining_sale_matches(c, sale) or not sheet._finite_number(sale.get("sell_price")) or sale["sell_price"] <= 0:
        return []
    lines = []
    site, method = sale.get("site"), sale.get("method")
    if isinstance(site, str) and site.strip():
        route = [lang.tr(N_("Site d’extraction proposé · {0}")).format(site)]
        if isinstance(method, str) and method in METHOD_LABELS:
            route.append(lang.tr(METHOD_LABELS[method]))
        quote = (c.get("evidence") or {}).get("mining_quote")
        if isinstance(quote, Mapping) and quote.get("site") == site and quote.get("laser_hotspot_status") == "unknown":
            route.append(lang.tr("hotspot à vérifier"))
        lines.append(" · ".join(route))
    corrections = [sale[key] for key in ("sibling_price", "state_price", "price_decay") if sale.get(key)]
    price = None
    if all(isinstance(part, Mapping) and part.get("price") in (None, sale["sell_price"]) for part in corrections):
        try:
            price = sheet._price_text(sale, lang=lang, terms_code=code)
        except (KeyError, TypeError, ValueError, OverflowError):
            pass  # An incomplete historical correction can still carry the price used by the score.
    if price is None:
        price = lang.tr(N_("≈ {0} cr/t (détail de l’estimation indisponible)")).format(lang.num(sale["sell_price"]))
        dates = {key: sale.get(key) for key in ("observed_at", "confirmed_at", "source")}
    else:
        dates = sale
    lines.append(
        lang.tr(N_("{0} à {1} · {2}")).format(marked_term("commodity", sale["commodity"], code), sale["station"], price)
    )
    lines.append(" · ".join(sheet.mining_quote_dates(dates, lang)))
    return lines


def _activity_rate_inputs(c: Mapping[str, Any], score: Mapping[str, Any], lang: Lang, terms_code: str) -> list[str]:
    """Explain only the selected row's cargo rotation, mining loop or measurement."""
    lines: list[str] = []
    key = score["key"]
    plan = score.get("plan")
    if key == MINING_ACTIVITY:
        evidence = c.get("evidence") or {}
        merit = c.get("merit_score") or evidence.get("merit_score") or {}
        if "mining_basket_receipt" in evidence and merit.get("merits_per_hour") == score.get("merits_per_hour"):
            receipt = evidence["mining_basket_receipt"]
            reference = _mining_reference_lines(c, receipt, lang, terms_code)
            lines.extend(reference)
            factors = []
            if (merit.get("rhino") or "ground_placement" in merit) and _ground_sale_matches(c):
                lines.extend(_ground_rate_basis(merit, lang))
            for field, unit in (("tons_per_hour", N_("{0} t/h")), ("merits_per_ton", N_("{0} mérites/t"))):
                factor = merit.get(field)
                if isinstance(factor, Mapping) and sheet._finite_number(factor.get("value")):
                    value = lang.tr(unit).format(lang.decimal(factor["value"]))
                    if field == "tons_per_hour" and reference:
                        gear = _mining_throughput_evidence(evidence, receipt, factor["value"], lang, terms_code)
                        if gear:
                            lines.append(" · ".join((value, *gear)))
                            continue
                    if field == "merits_per_ton" and reference:
                        if receipt["branch"] == "historical":
                            value = lang.tr(N_("{0} sur le panier historique")).format(value)
                        elif receipt["branch"] == "ratio":
                            value = lang.tr(N_("{0} avec un ratio de ventes de {1}")).format(
                                value, lang.pct(receipt["ratio_proof"]["value"])
                            )
                    factors.append(value)
            if sheet._finite_number(merit.get("loop_share")):
                factors.append(lang.tr(N_("{0} de la boucle passée à miner")).format(lang.pct(merit["loop_share"])))
            sold = merit.get("demand_share")
            if sheet._finite_number(sold) and 0 <= sold < 1:
                factors.append(lang.tr(N_("{0} de la soute vendue")).format(lang.pct(sold)))
            if factors:
                lines.append(" · ".join(factors))
    elif (
        key in (TRANSPORT, FLOOD, COMBINED)
        and isinstance(plan, Mapping)
        and all(sheet._finite_number(plan.get(field)) for field in ("cargo_tons", "duration_seconds"))
        and plan["cargo_tons"] >= 0
        and plan["duration_seconds"] > 0
    ):
        trip = [
            lang.tr(N_("Rotation prévue · {0} → {1} · {2} t en {3} min")).format(
                plan.get("origin_system") or "?",
                plan.get("destination_system") or "?",
                lang.num(plan["cargo_tons"]),
                lang.decimal(plan["duration_seconds"] / 60),
            )
        ]
        if "buy_stock" in plan and plan["buy_stock"] is None:
            trip.append(lang.tr("stock à confirmer"))
        if plan.get("origin_pad_status") == "unknown":
            trip.append(lang.tr("pad à confirmer à {0}").format(plan.get("origin_system") or "?"))
        lines.append(" · ".join(trip))
    else:
        detail = sheet.activity_detail(score, lang=lang, terms_code=terms_code).splitlines()
        if detail:
            lines.append(detail[0])
    return lines


def _mining_throughput_evidence(
    evidence: Mapping[str, Any], receipt: Mapping[str, Any], throughput: float, lang: Lang, code: str
) -> list[str]:
    """Attach measured or proposed tools only to their own scored asteroid trip."""
    ships = evidence.get("activity_ships")
    option = ships.get(MINING_ACTIVITY) if isinstance(ships, Mapping) else None
    sale = receipt["selected"]
    if (
        not isinstance(option, Mapping)
        or sale.get("method") not in ASTEROID_METHODS
        or option.get("merits_per_hour") != receipt.get("score_merits_per_hour")
        or option.get("throughput") != throughput
        or any(option.get(key) != sale.get(key) for key in ("method", "commodity", "station", "sell_price"))
    ):
        return []
    quote = option.get("quote")
    if isinstance(quote, Mapping) and any(
        quote.get(key) is not None and quote[key] != sale.get(key)
        for key in ("market_id", "site", "commodity", "station", "sell_price")
    ):
        return []
    gear = sheet.mining_outfit_tools(option, lang, code)
    if basis := sheet.mining_rate_basis(option, lang):
        gear.append(basis)
    return gear


@dataclass(frozen=True)
class ActivityReading:
    label: str
    html: str
    selected: bool


def _selected_rule_factors(document: Document, key: str, lang: Lang, *, priced: bool) -> list[tuple[str, Any]]:
    """Project the winner's recorded factors without repeating the other activity rows."""
    applied = sheet.section_by_key(document, "applied")
    if not applied:
        return []
    for kind, table in applied.blocks:
        if kind != "table" or not any(
            row and getattr(row[0], "key", None) == "applied_best:" + key for row in table.rows
        ):
            continue
        rows = [row for row in table.rows if row and not getattr(row[0], "key", "").startswith("applied_")]
        columns = table.columns if priced else (table.columns[0], lang.tr(N_("Valeur de la règle")), table.columns[2])
        return [
            (kind, replace(block, rows=rows, columns=columns)) if block is table else (kind, block)
            for kind, block in applied.blocks
            if (block is not table or rows) and (priced or kind != "note")
        ]
    return []


def _mining_sale_example(sale: Mapping[str, Any], lang: Lang, terms_code: str) -> list[str]:
    """Keep the observed gain attached to the whole sale, including mixed refinery lots."""
    station = sale.get("station_name") or lang.tr("station inconnue")
    moment = sheet.quote_stamp(sale.get("sold_at"), lang)
    commodity = sale.get("commodity")
    lot = [lang.tr("{0} t").format(lang.num(sale["tons"]))]
    if commodity:
        lot.append(marked_term("commodity", commodity, terms_code))
    lot.extend(_refinery_parts([sale], lang))
    if sale.get("from_carrier"):
        lot.append(lang.tr(N_("Lot avec reprise du porte-vaisseaux")))
    elif (sale.get("quay_tons") or 0) + (sale.get("backlog_tons") or 0) < sale["tons"]:
        lot.append(lang.tr(_sale_origin(sale)))
    merits = sale.get("merits")
    if merits is not None:
        gain = _merits_total_words(merits, lang.num(merits), lang=lang)
    elif sale.get("payment_pending"):
        gain = lang.tr(sheet.SALE_PAYMENT_PENDING)
    elif sale.get("donation_overlap"):
        gain = lang.tr(sheet.SALE_DONATION_OVERLAP)
    else:
        gain = lang.tr(N_("Gain non identifié"))
    expected = sale.get("expected_merits")
    if sale.get("rule_expects") == 0:
        forecast = lang.tr("aucun mérite attendu")
    elif sheet._finite_number(expected) and expected > 0:
        forecast = lang.tr("≈ {0} mérites").format(lang.num(expected))
    elif sale.get("rule_expects") == 1:
        forecast = lang.tr(N_("Mérites attendus"))
    else:
        forecast = "—"
    return [" · ".join(filter(None, (moment, station))), " · ".join(lot), gain, forecast]


def _local_mining_payment(
    candidate: Mapping[str, Any], guide: Mapping[str, Any], rules: GameRules, lang: Lang, terms_code: str
) -> Section:
    section = Section(lang.tr(N_("Ce qui annule une tonne")), key="mining_payment")
    effect = candidate.get("pp_activity")
    mining = rules.mining_rules
    if effect in ("reinforcement", "undermining"):
        same_system = mining.reinforcement_same_system if effect == "reinforcement" else mining.undermining_same_system
        section.p(sheet.mining_origin_rule(effect, same_system, lang, terms_code))
    elif effect == "acquisition":
        section.p(lang.tr(N_("En acquisition, le minerai doit provenir d’un système d’appui admissible.")))
        advice = project_acquisition_advice(candidate)
        if advice is not None:
            section.p(
                lang.tr(N_("Système d’extraction retenu · {0}")).format(advice.copy_name)
                if advice.copy_name
                else sheet.acquisition_advice_text(advice, lang=lang)
            )

    address = candidate.get("system_address")
    local = guide if type(address) is int and guide.get("system_address") == address else {}
    summary = local.get("trials") or {}
    sale_count = summary.get("sales")
    observations = type(sale_count) is int and sale_count > 0
    rows = []
    for key, (origin, expectation) in sheet.mining_tonne_rules(rules, lang).items():
        row = [origin, expectation]
        if observations:
            tons = summary.get(key)
            amount = "—"
            if type(tons) is int and tons >= 0:
                if key == "carrier_tons" and tons:
                    amount = lang.tr(N_("{0} t dans les lots concernés")).format(lang.num(tons))
                elif key == "backlog_tons" and tons:
                    amount = lang.tr("≈ {0} t").format(lang.num(tons))
                else:
                    amount = lang.tr("{0} t").format(lang.num(tons))
            row.append(amount)
        rows.append(row)
    columns = [lang.tr("Provenance du minerai"), lang.tr("Ce que prévoit la règle")]
    if observations:
        columns.append(lang.tr(N_("Dans les ventes de ce système")))
    section.table(Table(tuple(columns), rows))
    recent = [
        _mining_sale_example(sale, lang, terms_code)
        for sale in local.get("sales") or ()
        if isinstance(sale, Mapping)
        and sale.get("system_address") == address
        and sale.get("station_type") != "FleetCarrier"
        and type(sale.get("tons")) is int
        and sale["tons"] > 0
        and sale.get("mined")
    ]
    if recent:
        section.strong(lang.tr(N_("Ventes récentes dans ce système")))
        section.table(
            Table(
                (
                    lang.tr("Vente (UTC)"),
                    lang.tr(N_("Lot vendu")),
                    lang.tr(N_("Gain du lot")),
                    lang.tr(N_("Prévision à la vente")),
                ),
                recent,
            )
        )
    elif type(sale_count) is int and sale_count == 0:
        section.note(lang.tr(N_("Aucune vente de minerai en station relevée dans ce système.")))
    return section


def activity_readings(
    candidate: Mapping[str, Any],
    document: Document,
    targets: Mapping[str, Sequence[ActivityTargetRule]],
    colors: Mapping[str, str],
    *,
    lang: Lang,
    terms_code: str,
    guide: Mapping[str, Any] | None = None,
    rules: GameRules | None = None,
) -> dict[str, ActivityReading]:
    """Build local readings from the same admitted row, target and document as the displayed system."""
    if candidate.get("status") == "exclu":
        return {}
    pages = {}
    ticked = candidate.get("chosen_activities")
    winner = _ranked_activity(candidate)
    for score in candidate.get("activity_scores") or ():
        key = score.get("key")
        if not isinstance(key, str) or not key:
            continue
        label = activity_label(score, lang=terms_code) + tick_suffix(score, ticked, lang=lang, terms_code=terms_code)
        section = Section(lang.tr("Règles retenues ici"), key="applied")
        admitted = mining_decision_available(score) and (
            key != MINING_ACTIVITY or _mining_candidate_available(candidate)
        )
        rate = score.get("merits_per_hour")
        detail = sheet.activity_detail(score, lang=lang, terms_code=terms_code)
        if score.get("blocked"):
            section.strong(lang.tr(N_("Activité annulée ici")))
        elif not admitted:
            section.strong(lang.tr("estimation du minage indisponible"))
        else:
            estimate = (
                lang.tr("≈ {0} mérites/h, confiance {1}").format(lang.num(rate), score.get("confidence") or "?")
                if sheet._finite_number(rate)
                else lang.tr("non chiffrée")
            )
            if score.get("avoided"):
                estimate = lang.tr(N_("Activité écartée du classement")) + " · " + estimate
            section.strong(estimate)
        if admitted or score.get("blocked"):
            if detail:
                section.p(detail)
        if admitted and not score.get("blocked"):
            ships = (candidate.get("evidence") or {}).get("activity_ships")
            option = ships.get(key) if isinstance(ships, Mapping) else None
            ship = (
                sheet.activity_ship_label(option, lang, detail=True)
                if isinstance(option, Mapping)
                else option_role_text(score, lang=lang)
            )
            if ship:
                section.p(ship)
            if sheet._finite_number(rate) and key in (MINING_ACTIVITY, TRANSPORT, FLOOD, COMBINED):
                for line in _activity_rate_inputs(candidate, score, lang, terms_code):
                    if line not in detail.splitlines():
                        section.p(line)
        for receipt in targets.get(key, ()):
            if not isinstance(receipt, ActivityTargetRule):
                continue
            facts = [
                marked_term("activity", receipt.activity, terms_code, short=True),
                receipt.system_name,
                marked_term("effect", receipt.effect, terms_code),
            ]
            if receipt.target_power:
                facts.append(lang.tr("Puissance cible : {0}").format(receipt.target_power))
            facts.append(
                lang.tr("Condition de cible remplie") if receipt.eligible else lang.tr("Condition de cible non remplie")
            )
            section.p(" · ".join(facts))
        unpriced_selection = (
            key == candidate.get("best_activity")
            and rate is None
            and candidate.get("merits_per_hour_est") is None
            and admitted
            and is_chosen(score, ticked)
            and not score.get("blocked")
            and not score.get("avoided")
        )
        selected = score is winner or unpriced_selection
        if selected:
            section.blocks.extend(_selected_rule_factors(document, key, lang, priced=score is winner))
        sections = [section]
        if key == MINING_ACTIVITY and rules is not None:
            sections.append(_local_mining_payment(candidate, guide or {}, rules, lang, terms_code))
        pages[key] = ActivityReading(
            label, facet_html(replace(document, facts=[], sections=sections), "rules", colors, lang=lang), selected
        )
    return pages


def destination_score_help(c: dict[str, Any], *, lang: Lang, terms_code: str) -> str:
    """Compose the score explanation once from an admitted row, without reading or recalculating."""
    lines = list(destination_score_summary(c, lang=lang, terms_code=terms_code))
    reason = exclusion_reason(c, lang=lang, terms_code=terms_code)
    unranked = not c.get("best_activity") or c.get("merits_per_hour_est") is None
    if unranked and c.get("activity_scores") and not reason:
        lines.append(doing_tooltip(c, lang=lang, terms_code=terms_code))
    mining = c.get("best_activity") == MINING_ACTIVITY and (
        bool(lines) or not c.get("activity_scores") or c.get("merits_per_hour_est") is None
    )
    show_mining = mining or (unranked and not reason and bool(c.get("merit_score")))
    if show_mining:
        projection = _destination_score_explanation(c, lang=lang)
        description = describe_score(projection, lang=lang, terms_code=terms_code)
        if description:
            if unranked:
                lines.append(activity_label({"key": MINING_ACTIVITY}, lang=terms_code))
            lines.append(description)
        if isinstance(projection, Mapping) and projection.get("loop_note_unavailable"):
            lines.append(lang.tr("Certains détails du calcul sont indisponibles."))
        evidence = c.get("evidence")
        if (not isinstance(evidence, Mapping) or "mining_basket_receipt" not in evidence) and (
            c.get("merit_score") or {}
        ).get("merits_per_ton"):
            lines.append(lang.tr("Détail de ce calcul antérieur indisponible."))
    if not lines and not reason:
        lines.append(
            lang.tr("Détail de ce calcul antérieur indisponible.")
            if c.get("merits_per_hour_est") is not None
            else lang.tr(N_("Aucune estimation retenue pour le classement."))
        )
    text = "\n".join(lines)
    if show_mining:
        confidence = score_confidence_help(c.get("score_confidence"), lang=lang, terms_code=terms_code)
        if confidence and confidence not in text:
            text += "\n" + confidence
    elif winner := _ranked_activity(c):
        if winner.get("key") in (TRANSPORT, FLOOD, COMBINED):
            detail = sheet.activity_detail(winner, lang=lang, terms_code=terms_code)
            if detail and detail not in lines:
                text += "\n" + detail
        else:
            source = {"measured": N_("tes mesures"), "rules": N_("fichier de règles")}.get(winner.get("source"))
            if source:
                text += "\n" + lang.tr(N_("Origine du taux · {0}")).format(lang.tr(source))
    placement = _ranked_ground_placement(c, lang)
    if placement and placement not in lines:
        text += "\n" + placement
    if reason:
        status = lang.tr(STATUS_LABELS["exclu"])
        ignored = c.get("merits_per_hour_est")
        head = (
            lang.tr("{0} : {1} ; ≈ {2} mérites/h calculés, ignorés").format(
                status, reason, fmt_merits(ignored if type(ignored) is int else float(ignored), lang=lang)
            )
            if ignored is not None
            else lang.tr("{0} : {1}").format(status, reason)
        )
        text = "\n\n".join(filter(None, (head, text)))
    restriction = candidate_market_selection(c, lang=lang)
    if c.get("market_selection_pending"):
        text = lang.tr("Chiffres calculés avant le choix de marché enregistré.") + "\n" + text
    elif restriction:
        text = restriction["tip"] + "\n" + text
    return text


INFERRED_PENALTIES_WORDS = Nn_(
    "\n« ~ » : {0} ({1} système relevé) : SSP d'après tes relevés au même état"
    " Powerplay, au plus proche en population ; BFP d'après la distance à ta ligne de front, un relevé plus"
    " proche borne celui-ci. À confirmer sur place.",
    "\n« ~ » : {0} ({1} systèmes relevés) : SSP d'après tes relevés au même état"
    " Powerplay, au plus proche en population ; BFP d'après la distance à ta ligne de front, un relevé plus"
    " proche borne celui-ci. À confirmer sur place.",
)


def candidate_tooltips(
    c: dict[str, Any],
    rules: GameRules,
    now: datetime | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[str | None]:
    """Render owned explanations with explicit UI and game-term contexts; keep ordinary prose opaque."""
    moment = now or datetime.now(UTC)
    code = terms_code if lang is not None else None
    translate = lang.tr if lang is not None else tr
    evidence = c.get("evidence") or {}
    quote = _sale_quote(c)
    best_option = next((o for o in c.get("alternatives") or [] if o.get("commodity") == c.get("best_commodity")), None)
    site_key = ring_key(best_option.get("site"), c.get("system_name")) if best_option else None
    spot = (evidence.get("hotspots_by_ring") or {}).get(site_key or "") or {}
    observed_help = None
    if c.get("best_price_observed_at"):
        observed_help = _ui_literal(lang, N_("prix et demande relevés le {0} UTC, {1}")).format(
            trials.fmt_stamp(c["best_price_observed_at"], lang=lang),
            fmt_ago(moment, c["best_price_observed_at"], lang=lang),
        )
        if quote.get("source"):
            observed_help += f" ({_source_name(quote['source'], lang=lang)})"
        elif best_option and best_option.get("source") and not c.get("best_station"):
            observed_help += f" ({_source_name(best_option['source'], lang=lang)})"
    checklist = c.get("checklist") or []
    reasons = c.get("reasons") or []
    status = c.get("status")
    if status == "exclu":
        status_help = _ui_literal(lang, N_("{0} : {1}")).format(
            status_title(status, ui_lang=lang), " ; ".join(reasons) or _ui_literal(lang, N_("raison non précisée"))
        )
    elif status == "à vérifier":
        status_help = _ui_literal(lang, N_("{0} : {1}")).format(
            status_title(status, ui_lang=lang), " ; ".join(checklist) or _ui_literal(lang, N_("voir les notes"))
        )
    else:
        status_help = _ui_literal(lang, N_("{0} : rien ne reste à confirmer sur place.")).format(
            status_title("recommandable", ui_lang=lang)
        )
    goal = c.get("community_goal") or {}
    price_help = None
    if c.get("best_sell_price") is not None:
        price_help = _ui_literal(lang, N_("{0} cr/t à {1}")).format(
            _observed_count(c["best_sell_price"], lang), c.get("best_station") or "?"
        )
        if c.get("best_price_observed_at"):
            price_help += _ui_literal(lang, N_(", relevé {0}")).format(
                fmt_ago(moment, c["best_price_observed_at"], lang=lang)
            )
        adjusted = best_state_price(c)
        if adjusted:
            price_help = _ui_literal(lang, N_("~{0} cr/t attendus à {1} : {2}")).format(
                _observed_count(c["best_sell_price"], lang),
                c.get("best_station") or "?",
                expected_price_text(adjusted, ui_lang=lang, terms_code=code),
            )
        if quote.get("sibling_price"):
            price_help = sheet._price_text(quote, moment, lang=lang or i18n.interface(), terms_code=code)
        age_band, _ = candidate_quote_age(c, moment, lang=lang)
        if age_band:
            ui = lang or i18n.interface()
            limits = evidence["quote_age_limits"]
            stamp = sheet.quote_stamp(c.get("best_price_observed_at"), ui)
            direct = quote.get("direct_price", c.get("best_sell_price"))
            observed_help = ui.tr(N_("Dernier prix directement relevé à {0} · {1} cr/t · {2}")).format(
                c.get("best_station") or "?",
                ui.quantity(direct),
                stamp if stamp and age_band != "unknown" else ui.tr("date inconnue"),
            )
            if quote.get("source"):
                observed_help += f" ({_source_name(quote['source'], lang=ui)})"
            sibling = quote.get("sibling_price") or {}
            if sibling:
                donor = ui.tr(N_("Relevé de comparaison à {0} · {1} cr/t · {2}")).format(
                    sibling.get("station") or "?",
                    ui.quantity(sibling.get("direct_price", sibling.get("price"))),
                    sheet.quote_stamp(sibling.get("seen_at"), ui) or ui.tr("date inconnue"),
                )
                if sibling.get("source"):
                    donor += f" ({_source_name(sibling['source'], lang=ui)})"
                observed_help += "\n" + donor
                if sibling.get("price_decay"):
                    observed_help += "\n" + ui.tr(N_("Estimation après correction pour l’âge · {0} cr/t")).format(
                        ui.quantity(sibling.get("price"))
                    )
            observed_help += "\n" + ui.tr(N_("Récent jusqu’à {0} h. Ancien au-delà de {1} h.")).format(
                ui.num(limits["fresh_hours"]), ui.num(limits["old_hours"])
            )
            price_help += "\n" + observed_help
        if goal:
            price_help += _ui_literal(
                lang, N_(" ; objectif communautaire « {0} » jusqu'au {1} UTC : prix probablement dopé")
            ).format(goal.get("title") or "?", trials.fmt_stamp(goal.get("expiry"), lang=lang))
    unconfirmed_share = c.get("best_share") is not None
    share_help = None
    if c.get("best_hotspot") and c.get("best_method") == "core":
        share_help = _ui_literal(lang, N_("Hotspot documenté. La fréquence des cœurs reste inconnue."))
    elif c.get("best_prior") is not None:
        label = (
            N_("Présence estimée au laser sur cette classe d’anneau · {0}.")
            if quote.get("prior_measured_at")
            else N_("Estimation de présence enregistrée · {0}.")
        )
        share_help = _ui_literal(lang, label).format(_precise_share(float(c["best_prior"]), lang=lang))
        if quote.get("prior_measured_at"):
            share_help += " " + _ui_literal(lang, N_("Référence de prospection du {0}.")).format(
                _observed_date(quote["prior_measured_at"], lang)
            )
    if unconfirmed_share:
        notice = _ui_literal(lang, N_("Part mesurée indisponible : les relevés restent à confirmer."))
        share_help = f"{notice} {share_help}" if share_help else notice
    if share_help and c.get("best_hotspot") and spot.get("observed_at"):
        share_help += " " + _ui_literal(lang, N_("Hotspot relevé le {0} ({1}).")).format(
            fmt_day(spot.get("observed_at"), lang=lang), _source_name(spot.get("source"), lang=lang)
        )
    rings = c.get("ring_classes") or []
    if c.get("site_kind") == "body":
        site_help = _ui_literal(lang, N_("Site planétaire (Rhino) : {0}")).format(c.get("site_label") or "?")
        if c.get("planetary_summary"):
            site_help += _ui_literal(lang, N_(" ; corps posables : {0}")).format(str(c["planetary_summary"]))
        # le terme de la classe du corps retenu (sa forme courte dans la cellule), son statut et l'autre client
        site_tip = _terms_tip(
            "body_class",
            [c["site_body_class"]] if c.get("site_body_class") else [],
            short=True,
            lang=lang,
            terms_code=code,
        )
    elif (support := _support_site(c)) is not None and support.get("site_class"):
        source = (evidence.get("acquisition_source") or {}).get("name") or "?"
        site_help = _ui_literal(lang, N_("{0} : {1}, l'anneau de l'appui ({2}) où miner")).format(
            ring_class_text(support["site_class"], code, ui_lang=lang), support["site"], source
        )
        site_tip = _terms_tip("ring_class", [support["site_class"]], short=True, lang=lang, terms_code=code)
    else:
        site_help = ", ".join(ring_class_text(r, code, ui_lang=lang) for r in rings) or _ui_literal(
            lang, N_("anneaux inconnus")
        )
        if c.get("site_summary"):
            site_help += _ui_literal(lang, N_(" ; site : {0}")).format(str(c["site_summary"]))
        elif rings:
            site_help += _ui_literal(lang, N_(" ; anneau du RES non identifié : classes de tout le système"))
        site_tip = _terms_tip("ring_class", rings, short=True, lang=lang, terms_code=code)
    if site_tip:
        site_help = site_tip + "\n" + site_help
    res_help = None
    if c.get("res_level"):
        # la cellule montre la forme courte : l'infobulle commence par le nom entier, son statut et l'autre client
        tip = terms.tip(
            "site", c["res_level"], code, short=True, translate=lang.tr if lang is not None else None
        ) or terms.term("site", c["res_level"], code)
        res_help = _ui_literal(lang, N_("{0}\nsource {1}")).format(tip, c.get("res_source") or "?")
        if c.get("res_seen_at"):
            res_help += f", {_observed_date(c['res_seen_at'], lang)}"
        if _support_site(c) is not None:
            source = (evidence.get("acquisition_source") or {}).get("name") or "?"
            res_help += _ui_literal(
                lang,
                N_(
                    "\nRES d'ici, celui de la chasse aux primes : le minage se fait à l'appui ({0}), son anneau est"
                    " dans la colonne Site."
                ),
            ).format(source)
        else:
            res_help += _ui_literal(
                lang,
                N_(
                    "\nNiveau de l'anneau visé quand il est connu (drop, note, liste), sinon le meilleur du système"
                    " (signaux). Le RES n'est qu'un bonus de fragments : il ne tient jamais le statut."
                ),
            )
    carrier_help = {
        "absent": _ui_literal(lang, N_("Absence vérifiée par ton honk et ta présence sur place, valable ce cycle.")),
        "présent": _ui_literal(lang, N_("{0} connu ici : {1}.")).format(
            _capitalized(carrier_word(code)), carrier_effect(c, evidence, rules, ui_lang=lang, terms_code=code)
        ),
        "sans objet": (lambda text: text[:1].upper() + text[1:] + ".")(
            carrier_moot_text(c, rules, lang=lang, terms_code=code)
        ),
    }.get(
        str(c.get("carrier_status")), _ui_literal(lang, N_("Inconnu : honk à l'arrivée puis au moins 5 min sur place."))
    )
    system_help = " ; ".join(
        [str(c.get("system_name")), _ui_literal(lang, SYSTEM_GESTURES), *system_facts(c, lang=lang, terms_code=code)]
    )
    powerplay_help = _ui_literal(lang, N_("observé {0}")).format(
        _observed_date(c["pp_observed_at"], lang, with_time=True)
        if c.get("pp_observed_at")
        else _ui_literal(lang, N_("à une date inconnue"))
    )
    bgs_parts = []
    if c.get("station_state") or c.get("station_economy"):
        who = f" ({c['station_faction']})" if c.get("station_faction") else ""
        states = bgs_states(c.get("station_states")) if c.get("station_states") is not None else []
        when = (
            _ui_literal(lang, N_(", relevé le {0}")).format(fmt_day(c["station_state_at"], lang=lang))
            if c.get("station_state_at")
            else ""
        )
        bgs_parts.append(
            _ui_literal(lang, N_("station retenue{0} : {1}")).format(
                who,
                states_label(states, code, ui_lang=lang)
                if states
                else state_label(c.get("station_state"), code, ui_lang=lang),
            )
            + when
            + (
                _ui_literal(lang, N_(", économie {0}")).format(economy_term(c["station_economy"], code))
                if c.get("station_economy")
                else ""
            )
        )
    if c.get("faction_state"):
        states = bgs_states(c.get("faction_states"))
        bgs_parts.append(
            _ui_literal(lang, N_("système : {0}")).format(state_label(c["faction_state"], code, ui_lang=lang))
            + (
                _ui_literal(lang, N_(" (états actifs : {0})")).format(states_label(states, code, ui_lang=lang))
                if len(states) > 1
                else ""
            )
            + (
                _ui_literal(lang, N_(", faction {0}")).format(c["controlling_faction"])
                if c.get("controlling_faction")
                else ""
            )
            + (
                _ui_literal(lang, N_(", économie {0}")).format(economy_term(c["economy"], code))
                if c.get("economy")
                else ""
            )
        )
    pending = bgs_states(c.get("faction_pending_states"))
    if pending:
        bgs_parts.append(_ui_literal(lang, N_("en attente : {0}")).format(states_label(pending, code, ui_lang=lang)))
    bgs_effects = _ui_literal(
        lang,
        N_(
            "\nChaque station suit l'état de SA faction : en Boom, platine et osmium ~3,8 fois le prix"
            " moyen galactique ;"
            " en Infrastructure Failure, tous les minerais ~0,10."
        ),
    )
    if lang is not None:
        bgs_effects = lang.tr(
            N_(
                "\nChaque station suit l'état de SA faction : en {0}, {1} et {2} ~3,8 fois le prix moyen galactique ;"
                " en {3}, tous les minerais ~0,10."
            )
        ).format(
            terms.term("bgs_state", "Boom", code),
            terms.term("commodity", "platinum", code),
            terms.term("commodity", "osmium", code),
            terms.term("bgs_state", "InfrastructureFailure", code),
        )
    bgs_help = (
        " ; ".join(bgs_parts)
        or _ui_literal(lang, N_("État BGS inconnu : arrive avec tes sauts, EDDN ou le dump Spansh."))
    ) + bgs_effects
    # l'autre client en tête de l'infobulle des cellules d'état (décision 3) : la colonne montre le terme affiché
    shown_bgs = c.get("station_state") or c.get("faction_state")
    bgs_tip = (
        terms.tip("bgs_state", shown_bgs, code, translate=lang.tr if lang is not None else None)
        if shown_bgs and shown_bgs != "None"
        else ""
    )
    if bgs_tip:
        bgs_help = bgs_tip + "\n" + bgs_help
    state_tip = (
        terms.tip("pp_state", c.get("powerplay_state"), code, translate=lang.tr if lang is not None else None)
        if c.get("powerplay_state")
        else ""
    )
    state_help = f"{state_tip}\n{powerplay_help}" if state_tip else powerplay_help
    station_help = None
    if c.get("best_station"):
        dist = next(
            (o.get("dist_ls") for o in c.get("alternatives") or [] if o.get("station") == c["best_station"]), None
        )
        station_help = c["best_station"]
        if dist is not None:
            distance = amount_text(dist, lang=lang) if lang is not None else f"{dist:.0f}"
            station_help += _ui_literal(lang, N_(" : {0} sl de l'étoile")).format(distance)
        if c.get("station_status"):
            station_help += _ui_literal(lang, N_(" ; état : {0}")).format(c["station_status"])
    pad_help = _ui_literal(lang, N_("Pad maximal de la station retenue")) if c.get("best_station") else None
    score_help = destination_score_help(c, lang=lang or i18n.interface(), terms_code=code or terms.current())
    context_help = context_text(c, code, ui_lang=lang)
    # la colonne Effet montre la forme courte du terme s'il en a une : son nom entier, son statut, l'autre client
    effect_tip = (
        terms.tip("effect", c["pp_activity"], code, short=True, translate=lang.tr if lang is not None else None)
        if c.get("pp_activity")
        else ""
    )
    if effect_tip:
        context_help = effect_tip + "\n" + context_help
    doing_help = doing_tooltip(c, lang=lang, terms_code=code)
    doing_tip = (
        terms.tip("activity", c["best_activity"], code, short=True, translate=lang.tr if lang is not None else None)
        if c.get("best_activity")
        else ""
    )
    if doing_tip:
        doing_help = doing_tip + "\n\n" + doing_help
    if c.get("frontline_distance_ly") is not None:
        distance = float(c["frontline_distance_ly"])
        front_help = _ui_literal(lang, N_("{0} AL de {1} ({2}), système de ta puissance le plus proche")).format(
            lang.grouped_decimal(distance, 1) if lang is not None else f"{distance:.1f}",
            c.get("frontline_system") or "?",
            terms.term("pp_state", c["frontline_state"], code)
            if c.get("frontline_state")
            else _ui_literal(lang, N_("état inconnu")),
        )
    else:
        front_help = _ui_literal(
            lang, N_("Distance au front inconnue : coordonnées ou territoire de ta puissance manquants.")
        )
    front_help += "\n" + bfp_definition(rules, lang=lang, terms_code=code)
    if not penalties_apply(c):
        penalties_help = penalties_out_of_scope_text(c, moment, lang=lang, terms_code=code) + translate(
            N_(" : SSP et BFP ne pèsent qu'en {0}, rien n'est demandé ni deviné ici.")
        ).format(terms.term("effect", "undermining", code))
    elif c.get("ssp") or c.get("bfp"):
        penalties_help = (
            f"SSP {penalty_level(c.get('ssp'), terms_code=code)} / BFP {penalty_level(c.get('bfp'), terms_code=code)}"
            + (
                _ui_literal(lang, N_(", relevées le {0}")).format(_observed_date(str(c["penalties_observed_at"]), lang))
                if c.get("penalties_observed_at")
                else ""
            )
        )
    elif c.get("stale_penalties"):
        penalties_help = _ui_literal(
            lang,
            N_(
                "Pénalités : {0}. La SSP suit l'état Powerplay : ce relevé n'étiquette plus le"
                " système, et le score compte l'estimation en attendant ; relis le panneau Powerplay en jeu"
                " et saisis-les"
                " dans la ligne « Relevés » de l'écran Ici."
            ),
        ).format(stale_reading_text(c, lang=lang, terms_code=code))
    else:
        penalties_help = _ui_literal(
            lang,
            N_("Pénalités non relevées : lis le panneau Powerplay en jeu et saisis-les dans la barre de l'écran Ici."),
        )
    guessed = [
        _ui_literal(lang, N_("{0} {1} déduit de tes relevés")).format(name, penalty_level(value, terms_code=code))
        for name, value in (("SSP", c.get("ssp_estimated")), ("BFP", c.get("bfp_estimated")))
        if value
    ]
    if guessed:
        count = c.get("penalty_readings")
        inferred = _ui_literal(
            lang,
            N_(
                "\n« ~ » : {0} ({1} système(s) relevé(s)) : SSP d'après tes relevés au même état"
                " Powerplay, au plus proche en population ; BFP d'après la distance à ta ligne de front, un relevé plus"
                " proche borne celui-ci. À confirmer sur place."
            ),
        )
        if lang is not None and type(count) is int:
            inferred = lang.ntr(*INFERRED_PENALTIES_WORDS, count)
        penalties_help += inferred.format(" ; ".join(guessed), _observed_count(count or 0, lang))
    penalties_help += (
        "\n"
        + ssp_definition(rules, lang=lang, terms_code=code)
        + "\n"
        + bfp_definition(rules, lang=lang, terms_code=code)
        + "\n"
        + penalty_note(lang=lang, terms_code=code)
    )
    population_help = (
        _ui_literal(lang, N_("{0} habitants")).format(integer_text(c["population"], lang=lang or i18n.lang("fr")))
        if c.get("population") is not None
        else None
    )
    notes = " ; ".join([*checklist, *reasons]) or None
    if observed_help and evidence.get("quote_age_limits"):
        station_help = "\n".join(filter(None, (station_help, observed_help)))
    verified = evidence.get("verified") or []
    restriction = candidate_market_selection(c, lang=lang)
    if restriction and not c.get("market_selection_pending"):
        station_help = restriction["tip"] + ("\n" + station_help if station_help else "")
        price_help = restriction["tip"] + ("\n" + price_help if price_help else "")
    return [
        None,
        score_help,
        doing_help,
        _per_ton_tooltip(c, lang=lang, terms_code=code),
        system_help,
        _ui_literal(lang, N_("Copier le nom du système")),
        sheet.ranked_ship_label(c, lang=lang, detail=True),
        None,
        front_help,
        powerplay_help,
        state_help,
        bgs_help,
        context_help,
        _rate_tooltip(c, lang=lang, terms_code=code),
        res_help,
        site_help,
        _hotspots_tooltip(c, lang=lang, terms_code=code),
        _overlap_tooltip(c, rules, lang=lang, terms_code=code),
        station_help,
        pad_help,
        _commodity_tooltip(c, rules, lang=lang, terms_code=code),
        price_help,
        share_help,
        _demand_tooltip(c, moment, rules, lang=lang),
        observed_help,
        penalties_help,
        population_help,
        carrier_help,
        verification_help(c, lang=lang, terms_code=code) + ("\n" + " ; ".join(verified) if verified else ""),
        status_help,
        notes,
    ]


def job_tooltip(job: dict[str, Any], *, lang: Lang | None = None) -> str:
    translate = tr if lang is None else lang.tr
    interval = job.get("interval_seconds")
    label = job.get("label") if lang is None else job_name(job, lang=lang)
    text = f"{label} ({job.get('name')})"
    if interval:
        if lang is None:
            text += f" ; intervalle {interval // 3600} h" if interval >= 3600 else f" ; intervalle {interval // 60} min"
        else:
            text += (
                translate(N_(" ; intervalle {0} h")).format(interval // 3600)
                if interval >= 3600
                else translate(N_(" ; intervalle {0} min")).format(interval // 60)
            )
    if job.get("network"):
        text += (
            " ; tâche réseau, ignorée hors ligne"
            if lang is None
            else translate(N_(" ; tâche réseau, ignorée hors ligne"))
        )
    help_text = JOB_HELP.get(str(job.get("name")))
    if help_text:
        text += "\n" + translate(help_text)
    if job.get("last_summary"):
        text += "\n" + str(job["last_summary"])
    return text


SQUADRON_HELP = N_(
    "Avantages de ton escadron (mise à jour Vanguards) : le principal vaut partout et pour tous les"
    " membres, celui de faction seulement dans les systèmes tenus par la faction de l'escadron. Le jeu"
    " interdit de prendre le même dans les deux emplacements et impose un jour entre deux changements."
)
SQUADRON_FACTION_HELP = N_(
    "Faction mineure soutenue par l'escadron : l'avantage de faction ne vaut que dans les systèmes"
    " qu'elle contrôle. Emerit compare ce nom à la faction contrôlante de chaque système."
)
SQUADRON_NAME_HELP = N_(
    "Nom relevé dans tes journaux (`JoinedSquadron`, `SquadronStartup`) : il se remplit tout seul. Le jeu"
    " n'y écrit ni la faction mineure de l'escadron ni ses avantages, qui restent à saisir."
)
# la date se saisit en UTC, comme la ligne de résumé et toutes les tables d'Emerit : avant le 4 octobre 2026 elle était
# en heure locale sans le dire, et taper l'heure UTC d'un changement (15:30) enregistrait 13:30 UTC
SQUADRON_DATE_HELP = N_(
    "Depuis quand ces avantages valent, en heure UTC comme les tables d'Emerit : le jeu ne l'écrit nulle part (les"
    " journaux ne portent que le nom de ton escadron, pas ses avantages), à toi de le dire. Un changement s'applique à"
    " partir de cette date (maintenant quand tu changes un avantage, jamais avant ton entrée) : tes gains, tes sessions"
    " et tes ventes d'avant gardent les avantages de leur période, et Emerit les en retire là et quand ils valaient. Un"
    " gain payé avec l'ancien avantage doit tomber avant cette heure : la colonne Contrôle des ventes le dit, et Emerit"
    " te prévient à l'enregistrement."
)
SQUADRON_EFFECT_WORDS = N_(
    "Avantage compté par le score : les fragments multiplient ton débit ({0}, mesuré au laser par la communauté, pas"
    " encore à la salve), là où l'on extrait le minerai ; les mérites multiplient ce que paie un gain ({1} ; les points"
    " d'un système, eux, ne bougent pas), là où on le gagne. Emerit les retire de tes mesures là et quand ils valaient,"
    " puis les rend là où ils valent : jamais comptés deux fois."
)
SQUADRON_NONE_WORDS = N_("Aucun escadron déclaré : les avantages n'entrent pas dans le score.")
SQUADRON_EMPTY_WORDS = N_("Avantages non renseignés.")
SQUADRON_EVERYWHERE_WORDS = N_("{0} partout")
SQUADRON_FACTION_WORDS = N_("{0} dans les systèmes de {1}")
SQUADRON_COUNTED_WORDS = N_(" (compté dans le score)")
SQUADRON_SINCE_WORDS = N_("actifs depuis le {0} UTC")
SQUADRON_BEFORE_WORDS = N_("avant : {0}")
SQUADRON_NO_ADVANTAGE_WORDS = N_("aucun avantage")
SQUADRON_JOINED_WORDS = N_("dans l'escadron depuis le {0} UTC (tes journaux)")


def squadron_sale_warning(facts: tuple[str, str]) -> str:
    """Render the sale that still received the previous squadron advantage."""
    stamp, station = facts
    ui = i18n.interface()
    return ui.tr(
        N_(
            "escadron enregistré, mais ta vente du {0} UTC à {1} porte encore l'avantage d'avant (payée au mérite près"
            " avec lui) : le changement est venu après elle, saisis une heure plus tardive"
        )
    ).format(ui.date_time(parse_timestamp(stamp), seconds=True), station or "?")


def squadron_effect_help(rules: GameRules) -> str:
    """L'infobulle d'un avantage compté par le score, avec les valeurs du fichier de règles (+20 % de fragments, +10 %
    de mérites) : aucune valeur de jeu écrite dans le texte."""
    values = {advantage.effect: advantage.value for advantage in rules.squadron.values() if advantage.effect}
    return tr(SQUADRON_EFFECT_WORDS).format(
        f"{values.get('fragments', 0.0):+.0%}".replace("%", " %"),
        f"{values.get('merits', 0.0):+.0%}".replace("%", " %"),
    )


def advantage_detail(advantage: Any) -> str:
    """Le détail d'un avantage d'escadron dans la langue de l'interface (`detail_en` du fichier de règles en anglais,
    le détail français sinon)."""
    english = str(getattr(advantage, "detail_en", "") or "")
    return english if i18n_current() == "en" and english else str(getattr(advantage, "detail", "") or "")


def squadron_text(state: Mapping[str, str] | None, rules: GameRules) -> str:
    """Résumé de l'escadron déclaré, pour la ligne d'information des réglages : les avantages d'aujourd'hui, depuis
    quand (le début de la période en cours, celui que le calcul prend), les périodes d'avant et ton entrée, en UTC."""
    state = state or {}
    if not any(state.values()):
        return tr(SQUADRON_NONE_WORDS)
    ui = i18n.interface()
    parts: list[str] = []
    absent = state.get("declared_absent_at")
    if absent:
        try:
            moment = parse_timestamp(absent)
            stamp = f"{ui.date_time(moment, year=True)} UTC"
        except (AttributeError, ValueError, OverflowError):
            stamp = "?"
        parts.append(tr(N_("Sans escadron depuis le {0}.")).format(stamp))
    for slot, key in (("principal", state.get("principal")), ("faction", state.get("faction_advantage"))):
        advantage = rules.squadron.get(str(key or ""))
        if advantage is None or absent:
            continue
        name = terms.term("squadron_advantage", advantage.key)
        if slot == "principal":
            text = tr(SQUADRON_EVERYWHERE_WORDS).format(name)
        else:
            text = tr(SQUADRON_FACTION_WORDS).format(name, state.get("faction") or "?")
        parts.append(text + (tr(SQUADRON_COUNTED_WORDS) if advantage.effect else ""))
    periods = squadron_periods(state)
    # le début de la période en cours, celui du calcul : la date d'enregistrement (`changed_at`) peut en différer
    changed = periods[-1].since if periods else state.get("changed_at")
    if changed and not absent:
        moment = parse_timestamp(changed)
        parts.append(tr(SQUADRON_SINCE_WORDS).format(ui.date_time(moment)))
    if len(periods) > 1:
        # l'historique : chaque période garde ses avantages, les gains passés se jugent sur la leur
        before = []
        for period in periods[:-1]:
            names = [
                terms.term("squadron_advantage", key)
                for key in (period.principal, period.faction_advantage)
                if key and key in rules.squadron
            ]
            when = parse_timestamp(period.since)
            before.append(
                tr("{0} : {1}").format(ui.date_time(when), " / ".join(names) or tr(SQUADRON_NO_ADVANTAGE_WORDS))
            )
        parts.append(tr(SQUADRON_BEFORE_WORDS).format(", ".join(before)))
    joined = state.get("joined_at")
    if joined and not absent:
        entry = parse_timestamp(joined)
        if entry:
            parts.append(tr(SQUADRON_JOINED_WORDS).format(ui.date_time(entry)))
    return tr(" ; ").join(parts) or tr(SQUADRON_EMPTY_WORDS)


CAPACITY_HELP = N_(
    "Soute du profil général. En minage, la soute de chaque vaisseau détermine le temps de remplissage et la part"
    " du trajet dans la boucle. La soute entière peut être vendue même si la demande affichée est plus faible."
    " Cette référence sert aux calculs qui utilisent encore le profil général. À zéro, celui-ci reprend la soute du"
    " dernier vaisseau de minage connu ou, à défaut, celle du vaisseau actuel."
)

DISCORD_HELP = N_(
    "Pour partager l'écran Stratégie avec ton escadron. Dans Discord : Modifier le salon › Intégrations › Webhooks ›"
    " Nouveau webhook › Copier l'URL du webhook, puis colle-la ici. Pour les messages publics, un webhook par sujet,"
    " Powerplay et BGS (le même salon convient). L'adresse est gardée chiffrée pour ta session Windows et n'est jamais"
    " affichée. Un partage de"
    " carte part à ton clic, après un aperçu, tel que l'écran le montre ; les alertes et le rapport de la semaine"
    " partent seuls, si tu les coches. Alertes, rapport et synthèse ont leur propre périmètre, réglé ici (rayon,"
    " centre, rythme, puissances, faction) : les filtres de l'écran Stratégie n'y changent rien. Ce qui part est public"
    " (EDDN), avec tes cibles d'escadron (★) : ni ta position, ni tes distances, ni tes mérites, ni tes cibles perso ;"
    " mais un rayon autour de ta position laisse deviner ta zone (choisis un départ ou un système fixe pour l'éviter)."
    " Tes rapports personnels de l'écran Bilan ont deux destinations séparées : Bilan Powerplay pour tes mérites,"
    " Bilan BGS pour tes actions de faction. Ils ne partent qu'à ton clic après aperçu, un rapport à la fois."
)


# --- ton bilan (écran Bilan et tuile « Bilan » de l'écran Stratégie, D159 et D161) ---------------------------

ACTIVITY_GROUP_LABELS = {  # la fenêtre les traduit (`activity_rows`)
    "squad": N_("★ Cible d'escadron"),
    "power": N_("Ta puissance"),
    "faction": N_("Faction"),
    "other": N_("Ailleurs"),
}
ACTIVITY_COLUMNS = (
    N_("Système"),
    N_("Groupe"),
    N_("Puissance"),
    N_("Renforcement"),
    N_("Déstabilisation"),
    N_("Acquisition"),
    N_("≈ PC"),
    track_view.SHARE_COLUMN,  # ta part du compteur du système (29/09/2026)
    N_("Missions (+)"),
    N_("Primes"),
    N_("Commerce"),
    N_("Exploration"),
    N_("Influence"),
    N_("Dernière action"),
)
ACTIVITY_NUMERIC = (3, 4, 5, 6, 8, 9, 10, 11, 12)  # « Ta part » (7) est un texte, alignée à gauche
SHARE_COLUMN_INDEX = ACTIVITY_COLUMNS.index(track_view.SHARE_COLUMN)


def activity_columns() -> list[str]:
    """Les en-têtes du tableau de ton bilan, dans la langue de l'interface."""
    return [tr(column) for column in ACTIVITY_COLUMNS]


# l'aide de chaque en-tête du tableau de ton bilan (seule « Ta part » en avait une) ; elle prend la
# place de la légende du pied, qui reste lisible par le bouton « ? »
ACTIVITY_COLUMN_HELP = (
    N_("Le système où tu as agi sur la période ; ★ : une cible d'escadron. Clic : sa fiche."),
    N_("Cible d'escadron, système de ta puissance, de la faction suivie, ou ailleurs : l'ordre du rapport personnel."),
    N_("À qui est le système, et son état Powerplay (l'autre client dans l'infobulle de la cellule)."),
    N_("Tes mérites de renforcement dans ce système sur la période."),
    N_("Tes mérites de déstabilisation dans ce système sur la période."),
    N_("Tes mérites d'acquisition dans ce système sur la période."),
    N_("Les points de contrôle que tes mérites valent dans ce système, estimés d'après la loi des mérites."),
    "",  # « Ta part » : son aide à elle (`track_view.share_column_help`)
    N_("Missions rendues pour la faction suivie dans ce système, et les crans d'influence qu'elles ont donnés (+)."),
    N_("Primes rendues à la faction suivie dans ce système, en crédits."),
    N_("Commerce avec la faction suivie dans ce système, en crédits."),
    N_("Données d'exploration et organiques vendues à la faction suivie dans ce système, en crédits."),
    N_("L'influence de la faction suivie dans ce système au dernier relevé, et sa variation sur la période."),
    N_("Ta dernière action dans ce système sur la période, à ton heure."),
)


def activity_column_help(index: int, power: str | None = None, lag_minutes: float | None = None) -> str:
    """L'infobulle d'un en-tête du tableau de ton bilan : ce que dit la colonne ; celle de « Ta part » dit d'où vient
    la part, le retard du compteur, la cible Powerplay de ta puissance nommée."""
    if index == SHARE_COLUMN_INDEX:
        return track_view.share_column_help(power, lag_minutes)
    if 0 <= index < len(ACTIVITY_COLUMN_HELP) and ACTIVITY_COLUMN_HELP[index]:
        return tr(ACTIVITY_COLUMN_HELP[index])
    return ""


MERITS_TOTAL_WORDS = Nn_("{0} mérite", "{0} mérites")


def _merits_total_words(count: int, amount: str, *, lang: Lang | None = None) -> str:
    """Keep the historical plural for a zero total, using the raw count otherwise."""
    return (
        (i18n.interface() if lang is None else lang).ntr(*MERITS_TOTAL_WORDS, 2 if count == 0 else count).format(amount)
    )


def _influence_text(value: float, *, lang: Lang | None = None) -> str:
    """Keep one decimal and the caller's multiplication before UI formatting."""
    ui = i18n.interface() if lang is None else lang
    return ui.decimal(value * 100, 1) + (" %" if ui.source else "%")


def _direct_count_text(value: Any) -> str:
    """Group native integer mission counts while retaining all other empty formats."""
    return integer_text(value) if type(value) is int else f"{value}"


def _thousands(value: float | int | None, *, lang: Lang | None = None) -> str:
    amount = int(round(float(value or 0)))
    return integer_text(amount) if lang is None else integer_text(amount, lang=lang)


def _local_moment(stamp: Any, *, lang: Lang | None = None) -> str:
    if not isinstance(stamp, str) or not stamp:
        return ""
    try:
        moment = parse_timestamp(stamp).astimezone()
        return (i18n.interface() if lang is None else lang).date_time(moment)
    except ValueError:
        return ""


def activity_rows(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Une ligne par système, au format des pages de l'écran Stratégie (cellules [texte, clé de tri]) : cibles
    d'escadron, ta puissance, la faction, ailleurs, dans l'ordre du calcul ; l'adresse ouvre la fiche du système."""
    ui = i18n.interface()
    order = {key: index for index, key in enumerate(contribution.GROUPS)}
    rows: list[dict[str, Any]] = []
    for group in data.get("groups") or []:
        key = str(group["key"])
        for system in group["systems"]:
            merits = system.get("merits") or {}
            work = system.get("faction") or {}
            points = sum((system.get("cp") or {}).values())
            name = contribution.system_name(system, ui)
            if system.get("possible_origins"):
                count = system["total_merits"]
                name = f"{_merits_total_words(count, ui.num(count), lang=ui)} · {name}"
            delta = system.get("influence_delta")
            influence = ""
            if system.get("faction_present") and system.get("influence") is not None:
                influence = _influence_text(system["influence"])
                if delta is not None and abs(delta) >= 0.0005:
                    influence += f" ({ui.decimal(delta * 100, 1, signed=True)} {ui.tr(N_('pt infl.'))})"
            found = (work.get("exploration") or 0) + (work.get("organic") or 0)

            def amount(kind: str, merits: Mapping[str, Any] = merits) -> list[Any]:
                value = int(merits.get(kind) or 0)
                return [_thousands(value) if value else "", value]

            rows.append(
                {
                    "address": system.get("address"),
                    "name": name,
                    # le filtre « travail pour la faction » de la tuile Faction du Bilan
                    "faction_work": bgs_recap.has_work(work),
                    "cells": [
                        [
                            ("★ " if system.get("target") else "") + name,
                            name.casefold(),
                            *([name] if system.get("possible_origins") else []),
                        ],
                        [tr(ACTIVITY_GROUP_LABELS.get(key, key)), [order.get(key, 9), name.casefold()]],
                        [
                            share.where_text(system, tr, lang=None),
                            share.where_text(system, tr, lang=None).casefold(),
                            # l'état dans l'autre client (décision 3)
                            terms.tip("pp_state", system["state"]) if system.get("state") else "",
                        ],
                        amount("reinforcement"),
                        amount("undermining"),
                        amount("acquisition"),
                        [f"≈ {_thousands(points)}" if points else "", points],
                        track_view.share_cell(system),
                        [
                            f"{_direct_count_text(work.get('missions'))}"
                            f" (+{_direct_count_text(work.get('influence_up'))})"
                            if work.get("missions")
                            else "",
                            int(work.get("influence_up") or 0),
                        ],
                        [
                            share.credits_text(work["bounties"], ui) if work.get("bounties") else "",
                            work.get("bounties") or 0,
                        ],
                        [share.credits_text(work["trade"], ui) if work.get("trade") else "", work.get("trade") or 0],
                        [share.credits_text(found, ui) if found else "", found],
                        [influence, system.get("influence") if influence else -1.0],
                        [_local_moment(system.get("last_at")), system.get("last_at") or ""],
                    ],
                }
            )
    return rows


def here_activity_html(
    data: Mapping[str, Any],
    danger: str | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Compose the whole local recap help in its optional captured language context."""
    prose = {} if lang is None else {"lang": lang, "terms_code": lang.code if terms_code is None else terms_code}
    formats = {} if lang is None else {"lang": lang}
    translate = tr if lang is None else lang.tr
    label = html.escape(period_words(data, **formats))
    if data.get("address") is None:
        return f"<b>{label}</b> · " + html.escape(translate(N_("en attente d'un système"))) + "."
    system = data.get("system")
    if not system:
        return f"<b>{label}</b> · " + html.escape(translate(N_("rien ici sur la période"))) + "."
    ui = i18n.interface() if lang is None else lang
    parts: list[str] = []
    merits = merits_text(system.get("merits") or {}, system.get("cp") or {}, control_units=True, **prose)
    if merits:
        count = int(system.get("total_merits") or 0)
        total = html.escape(_merits_total_words(count, _thousands(count, **formats), **formats))
        parts.append(ui.tr("{0} : {1}").format(f"<b>{total}</b>", html.escape(merits)))
    parts.extend(html.escape(line) for line in track_view.here_share_lines(system, data.get("period"), **formats))
    where = (
        share.where_text(system, tr, lang=None)
        if lang is None
        else share.where_text(system, ui, lang=prose["terms_code"])
    )
    if where and (system.get("power") is not None or system.get("state")):
        parts.append(html.escape(translate(N_("système {0}")).format(where)))
    faction = data.get("faction")
    work = share.work_html(system.get("faction") or {}, str(faction) if faction else None, danger, ui)
    if faction and work:
        parts.append(ui.tr("{0} : {1}").format(f"<b>{html.escape(str(faction))}</b>", work))
    if system.get("faction_present") and system.get("influence") is not None:
        influence = translate(N_("influence {0}")).format(_influence_text(float(system["influence"]), **formats))
        delta = system.get("influence_delta")
        if delta is not None and abs(float(delta)) >= 0.0005:
            influence += translate(N_(" ({0} sur la période)")).format(ui.pts(float(delta), signed=True))
        parts.append(html.escape(influence))
    if system.get("last_at"):
        parts.append(
            html.escape(translate(N_("dernière action {0}")).format(_local_moment(system["last_at"], **formats)))
        )
    return f"<b>{label}</b> · " + translate(N_(" ; ")).join(parts)


# ce que disent la tuile, la page « Ton bilan » et l'écran Bilan quand la faction suivie n'a rien reçu de toi
NOTHING_OVER_PERIOD = N_("rien sur la période")


def activity_card(data: Mapping[str, Any], danger: str | None = None) -> tuple[str, str, list[str]]:
    """La tuile « Bilan » de l'écran Stratégie : titre, chiffre clé, lignes (texte riche, échappé) ; `danger` : la
    couleur des vaisseaux de la faction ou de sa police abattus, que la fenêtre donne."""
    totals, targets = data["totals"], data["targets"]
    ui = i18n.interface()
    merits = merits_text(totals["merits"], totals["cp"], control_units=True)
    lines = [html.escape(merits or tr("aucun mérite sur la période"), quote=False)]
    faction = data.get("faction")
    if faction:
        work = share.work_html(totals["faction"], str(faction), danger, ui)
        nothing = html.escape(tr(NOTHING_OVER_PERIOD), quote=False)
        lines.append(tr("{0} : {1}").format(html.escape(str(faction), quote=False), work or nothing))
    squad = next((group["systems"] for group in data.get("groups") or [] if group["key"] == "squad"), [])
    idle = data.get("idle_targets") or []
    if squad or idle:
        line = tr("★ cibles de l'escadron : {0} sur {1} où tu as agi").format(
            integer_text(len(squad)), integer_text(len(squad) + len(idle))
        )
        sape = int(targets["merits"].get("undermining") or 0)
        lines.append(
            html.escape(line + (tr(", déstabilisation {0}").format(_thousands(sape)) if sape else ""), quote=False)
        )
    lines.append(html.escape(signature_text(data.get("signature")), quote=False))
    title = tr("Bilan · {0}").format(period_words(data))
    raw = totals["total_merits"]
    return title, _merits_total_words(raw if type(raw) is int else 2, _thousands(raw)), lines


def period_words(data: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Translate the recap period label, retaining its empty and unknown-label behaviour."""
    label = str(data.get("period_label") or "")
    return (tr(label) if lang is None else lang.tr(label)) if label else ""


def signature_text(signature: Any) -> str:
    """« rapport signé « CMDR Jameson » », « rapport non signé » : ce que dit le Bilan de la signature du rapport."""
    return tr("rapport signé « {0} »").format(signature) if signature else tr("rapport non signé")


ACTIVITY_NOTE = N_(
    "D'après tes journaux. Points de contrôle estimés à partir des mérites, gain par gain : en déstabilisation, la"
    " partie entière de chaque gain ÷ {0} (mesuré) ; en renforcement, ÷ {1}, et ÷ {2} quand le système était sous son"
    " plancher au dernier relevé (Emergency Defence) ; en acquisition, ÷ {8} (mesuré). Ce qui majore tes mérites sans"
    " majorer les points en est retiré : l'avantage d'escadron de mérites depuis ton entrée relevée dans tes journaux"
    " (÷ {3} en déstabilisation, mesuré ; ÷ {9} en acquisition, supposé), la {4} les jours où"
    " tu l'as relevée ; non relevée, elle surestime tes points de déstabilisation d'autant, et les compteurs la"
    " proposent quand ils la montrent (fiche du système). Les mérites d'un sauvetage rendu ne montent pas le compteur"
    " du système où tu rends (mesuré) : à part, sans points ; ceux d'une quête hebdomadaire (sa récompense, un gain"
    " rond de {6} à {7} mérites hors avantage d'escadron, que rien d'écrit juste avant ne peut payer) aussi. Ta part :"
    " tes points que compte le dernier relevé EDDN du système ÷ ce que son compteur a gagné sur la période (le jeu met"
    " jusqu'à {5} à inscrire tes points) ; au-delà de 100 %, le relevé est plus ancien que tes actions, ou cette cible"
    " n'est pas relevée. Missions (+) : les crans d'influence que leurs effets donnent à la faction suivie."
)


def activity_note(rules: GameRules, power: str | None = None) -> str:
    """Légende de l'écran Bilan : d'où viennent les chiffres, et les mérites par point de contrôle des règles, tels
    qu'ils sont appliqués (`tracking.gain_points`), avantage d'escadron compris, dans la langue de l'interface ;
    `power` : ta puissance, dont la cible Powerplay est nommée (`powerplay.focus_name`)."""

    def rate(kind: str, emergency: bool = False, squadron: float = 0.0) -> str:
        return tracking.rate_text(
            rules.merits_per_cp(kind, emergency=emergency, squadron=squadron), form=i18n.interface()
        )

    # l'avantage d'escadron qui majore les mérites sans majorer les points (`SquadronAdvantage.control_points`)
    boost = max(
        (a.value for a in rules.squadron.values() if a.effect == "merits" and not a.control_points), default=0.0
    )
    return tr(ACTIVITY_NOTE).format(
        rate("undermining"),
        rate("reinforcement"),
        rate("reinforcement", True),
        rate("undermining", squadron=boost),
        focus_name(power, tr, mark=True),
        tracking.lag_text(rules.control.counter_lag_minutes, tr),
        _thousands(rules.verification.assignment_min),
        _thousands(rules.verification.assignment_max),
        rate("acquisition"),
        rate("acquisition", squadron=boost),
    )


SIGNATURE_HELP = N_(
    "Le nom qui signe ton rapport personnel. Vide, c'est ton nom de commandant, relu dans tes journaux au moment du"
    " rapport (Emerit ne le garde pas en base) ; saisis un autre nom, un surnom d'escadron par exemple, pour le"
    " remplacer."
)


def signature_placeholder(commander: str | None) -> str:
    """Ce que montre le champ « Signature » vide : le nom qui signera le rapport, dans la langue de l'interface."""
    if commander:
        return tr("vide : CMDR {0}, lu dans tes journaux").format(commander)
    return tr("vide : ton nom de commandant, lu dans tes journaux (aucun trouvé pour l'instant)")


AUTO_SHARE_NOTE = N_(
    "Alertes et rapport : vérification prévue tous les quarts d'heure tant qu'Emerit est ouvert et en ligne,"
    " et après l'actualisation des états Powerplay ou de l'historique des factions. L'envoi dépend des options"
    " activées, d'un salon relié et des observations disponibles ; il n'est pas instantané. Les nouvelles alertes"
    " et les rappels suivent les conditions et délais indiqués pour chaque type. Un webhook ne sait pas épingler :"
    " épingle une fois le message du rapport dans Discord (clic droit › Épingler), Emerit le réécrit ensuite,"
    " et publie au tick le rapport final de la semaine finie en nouveau message."
)
CONFLICT_ALERTS_WORDS = N_("Conflits en attente ou en cours de la faction")
CONFLICT_COVERAGE_WORDS = N_(
    "Les conflits sont suivis séparément des rapprochements d'influence, pour la faction des messages."
    " Ils nécessitent un relevé de conflit avec les deux factions ; un état de faction seul ne suffit pas."
    " Les relevés peuvent être anciens ou incomplets."
)
CONFLICT_MEMORY_WORDS = N_(
    "Ce compte et cette date décrivent les alertes déjà envoyées, pas les conflits encore en cours."
    " L'absence d'un relevé ne confirme pas la fin d'un conflit."
)
POWERPLAY_ALERT_COVERAGE_WORDS = N_(
    "Powerplay : seules les menaces mesurées de « {0} » peuvent alerter, selon la gravité et le périmètre choisis."
    " « {1} », les attaques et les acquisitions ne déclenchent pas ces alertes."
)
# choix des listes d'automatismes : (texte, valeur) ; la fenêtre traduit les textes (`qt._choices`)
MIN_SEVERITY_CHOICES = ((N_("critiques et élevées"), "élevée"), (N_("critiques seulement"), "critique"))
REMIND_CHOICES = (
    (N_("jamais"), 0),
    (N_("toutes les 6 h"), 6),
    (N_("toutes les 12 h"), 12),
    (N_("toutes les 24 h"), 24),
)
TREND_CHOICES = ((N_("1 jour"), 1), (N_("2 jours"), 2), (N_("3 jours"), 3), (N_("5 jours"), 5), (N_("7 jours"), 7))
QUIET_CHOICES = ((N_("12 h"), 12), (N_("24 h"), 24), (N_("48 h"), 48), (N_("72 h"), 72), (N_("une semaine"), 168))
WHERE_CHOICES = ((N_("où elle contrôle ou mène"), "lead"), (N_("partout où elle pèse (7 % et plus)"), "all"))
REPORT_HOURS_CHOICES = (
    (N_("1 h"), 1),
    (N_("2 h"), 2),
    (N_("3 h"), 3),
    (N_("6 h"), 6),
    (N_("12 h"), 12),
    (N_("24 h"), 24),
)
# le centre du rayon des envois Discord (décision 8) : ton point de départ (`profile.departure`) ou un système fixe
CENTER_CHOICES = ((N_("ton point de départ"), "departure"), (N_("un système fixe"), "system"))
AUTO_HELP = {
    "powerplay_alerts": N_(
        "Poste une alerte quand un système de ta puissance passe dans « À défendre avant le tick » (sous son plancher,"
        " ou qui tombe avant le tick au rythme de la déstabilisation mesuré sur la fenêtre de ce périmètre) : une fois"
        " par système et par cycle, de nouveau s'il passe d'élevée à critique ou s'il revient six heures après s'être"
        " éteint."
    ),
    "bgs_alerts": N_(
        "Poste une alerte quand une faction passe à moins de tant de points d'influence de la faction des messages"
        " (ligne « Faction » de cette carte), l'écart s'étant resserré d'au moins un point sur la période : pas de"
        " nouvel envoi pour la même rivale avant le délai choisi, sauf si l'écart passe sous 5 points ou si elle passe"
        " devant."
    ),
    "report": N_(
        "Un message par webhook, publié une fois puis réécrit, sur le périmètre des alertes du même webhook :"
        " territoire ou faction, ce qui changerait au tick, urgences, cibles. Épingle-le une fois dans Discord ; au"
        " tick, le rapport final de la semaine finie part en nouveau message."
    ),
    "radius_ly": N_(
        "Le rayon s’applique aux alertes, au rapport et à la synthèse du bot Powerplay."
        " En mode restreint, les cibles d’escadron restent suivies à toute distance."
        " Choisis « partout » pour supprimer la limite. Le rayon de l’écran Stratégie est indépendant."
    ),
    "center": N_(
        "Le centre du rayon : ton point de départ (celui choisi dans Destinations, sinon ta position, qui suit tes"
        " sauts, sinon celui du profil), ou un système fixe, qui ne bouge pas avec toi. Autour de ta position, la liste"
        " des systèmes envoyés laisse deviner ta zone : choisis un départ ou un système fixe pour l'éviter. Sans rayon,"
        " le centre ne sert pas."
    ),
    "center_system": N_(
        "Le système fixe au centre du rayon : un système connu d'Emerit, avec ses coordonnées. Enregistré à la sortie"
        " du champ."
    ),
    "window_hours": N_(
        "La fenêtre qui mesure la déstabilisation et le renforcement récents des alertes, du rapport et de la"
        " synthèse : d'elle dépend « À défendre avant le tick ». Indépendante de la « Déstabilisation récente » de"
        " l'écran Stratégie."
    ),
    "faction": N_(
        "Les deux bots utilisent cette faction pour identifier les systèmes qu’elle contrôle."
        " Elle sert aussi aux avertissements de juridiction. Laisse ce champ vide pour utiliser la faction"
        " de ton escadron ({0}). Emerit enregistre le nom quand tu quittes ce champ."
    ),
}
NO_WEBHOOK_WORDS = N_("sans webhook, rien ne part")


def _ago(now: datetime, stamp: str | None) -> str:
    hours = age_hours(now, stamp)
    return "?" if hours is None else ago_text(hours)


def auto_alert_text(
    state: Mapping[str, Any],
    enabled: bool,
    configured: bool,
    now: datetime,
    error: str | None = None,
    danger: str = "#b03a2e",
) -> str:
    """État des alertes d'un webhook pour l'écran Réglages, dans la langue de l'interface ; `error` : le dernier
    envoi raté de ce webhook."""
    if not configured:
        return tr(NO_WEBHOOK_WORDS)
    if enabled and error:
        failed = html.escape(tr("dernier envoi raté : {0}").format(error))
        return tr("{0} (retenté au passage suivant)").format(f"<span style='color:{danger}'>{failed}</span>")
    parts = []
    if state.get("last_at"):
        parts.append(tr("dernière alerte : {0}, {1}").format(state.get("last_label"), _ago(now, state["last_at"])))
    elif enabled:
        parts.append(tr("aucune alerte partie pour l'instant"))
    active = int(state.get("active") or 0)
    if enabled and active:
        parts.append(tr("{0} en cours").format(active))
    return " · ".join(parts) or tr("désactivées")


def auto_conflict_text(
    state: Mapping[str, Any],
    enabled: bool,
    configured: bool,
    now: datetime,
    error: str | None = None,
    danger: str | None = None,
) -> str:
    """Describe sent conflict notifications without inferring a current conflict count."""
    if not configured:
        return tr("Relie un salon BGS pour activer les alertes de conflit.")
    parts = []
    if not enabled:
        parts.append(tr("Alertes de conflit désactivées"))
    if enabled and error:
        options = {"danger": danger} if danger is not None else {}
        parts.append(auto_alert_text({}, True, True, now, error, **options))
    parts.append(tr("Conflits signalés : {0}").format(_thousands(int(state.get("signalled") or 0))))
    if state.get("last_at"):
        parts.append(
            tr("Dernière alerte de conflit : {0} · {1}").format(
                html.escape(str(state.get("last_label") or "")), _ago(now, state["last_at"])
            )
        )
    return " · ".join(parts)


def auto_report_text(
    state: Mapping[str, Any], enabled: bool, configured: bool, now: datetime, danger: str = "#b03a2e"
) -> str:
    """État du rapport épinglé d'un webhook pour l'écran Réglages, dans la langue de l'interface."""
    if not configured:
        return tr(NO_WEBHOOK_WORDS)
    if state.get("error"):
        return f"<span style='color:{danger}'>{html.escape(str(state['error']))}</span>"
    if not state.get("message_id"):
        return tr("publié au prochain passage") if enabled else tr("désactivé")
    text = tr("message publié {0}, réécrit {1}").format(
        _ago(now, state.get("posted_at")), _ago(now, state.get("updated_at"))
    )
    if not enabled:
        return tr("{0} ; plus réécrit").format(text)
    if state.get("pinned"):
        return tr("{0} · épinglé ✓").format(text)
    return tr("{0} · <b>à épingler</b> : dans Discord, clic droit sur le message › Épingler").format(text)


# --- le périmètre des envois Discord (décision 8) : la phrase en clair des Réglages et des aperçus --------------------

SCOPE_LEAD_WORDS = N_("Alertes, rapport et synthèse : {0}.")
SCOPE_RADIUS_WORDS = N_("dans un rayon de {0} AL autour de {1}")
# sans rayon, les sections à faire tomber et les acquisitions gardent leurs systèmes où qu'ils soient, au-delà du
# territoire de ta puissance : « sur tout le territoire d'Arissa Lavigny-Duval » (la spécification) le cachait
SCOPE_ANYWHERE_WORDS = N_("sans limite de distance")
# le centre et d'où il vient : « choisi », « commandant », « profil » (`profile.departure`), « fixe »
SCOPE_CENTER_WORDS = {
    "choisi": N_("ton point de départ ({0}, choisi dans Destinations)"),
    "commandant": N_("ton point de départ (ta position : {0} ; il suit tes sauts)"),
    "profil": N_("ton point de départ (départ du profil : {0})"),
    "fixe": N_("{0} (système fixe)"),
}
SCOPE_NO_CENTER_WORDS = N_("ton point de départ (aucun connu)")
SCOPE_WINDOW_WORDS = N_("rythme de la déstabilisation mesuré sur {0} h")
SCOPE_POWERS_WORDS = N_("puissances visées : {0}")
SCOPE_ALL_POWERS_WORDS = N_("puissances visées : toutes")
SCOPE_FACTION_WORDS = N_("faction des avertissements : {0} (carte BGS)")
SCOPE_NO_FACTION_WORDS = N_("faction des avertissements : aucune (carte BGS)")
SCOPE_UNKNOWN_FACTION_WORDS = N_("faction des avertissements : « {0} », inconnue localement (carte BGS)")
SCOPE_UNKNOWN_CENTER_WORDS = N_("Coordonnées de {0} inconnues : le rayon ne filtre rien")
SCOPE_NO_CENTER_KNOWN_WORDS = N_("Aucun centre connu : le rayon ne filtre rien")
SCOPE_FOOT_WORDS = N_("Les filtres de l'écran Stratégie n'y changent rien.")
BGS_SCOPE_WORDS = N_(
    "Le bot BGS surveille uniquement les systèmes contrôlés par {0}. Les alertes de rapprochement mesurent"
    " l’évolution de l’écart sur {1}. Cette faction sert aussi aux avertissements des cartes Powerplay."
)
BGS_WIDE_SCOPE_WORDS = N_(
    "Le bot BGS suit {0} dans tous les systèmes où elle est présente. Les alertes de rapprochement s’appliquent"
    " {1}, sur {2}. Cette faction sert aussi aux avertissements des cartes Powerplay."
)
BGS_WHERE_WORDS = {"lead": N_("là où elle contrôle ou mène"), "all": N_("partout où elle pèse (7 % et plus)")}
BGS_NO_FACTION_WORDS = N_(
    "Aucune faction : renseigne celle de ton escadron ({0}) ou saisis-en une ; aucune alerte BGS ne part."
)
BGS_UNKNOWN_FACTION_WORDS = N_(
    "« {0} » : faction inconnue localement ; aucune alerte BGS ne part tant qu'Emerit ne la connaît pas (ses systèmes"
    " arrivent avec l'historique)."
)
FACTION_FROM_SQUADRON_WORDS = N_("celle de ton escadron ({0})")
FACTION_DEFAULT_WORDS = N_("celle de ton escadron")
FACTION_UNKNOWN_WORDS = N_("faction inconnue localement")


def discord_scope_reach(info: Mapping[str, Any]) -> tuple[str, str]:
    """Ce que couvre le périmètre Powerplay (`alerts.Scope.info`) : le rayon et son centre, ou « sans limite de
    distance » ; et ce qui le contredit (coordonnées du centre inconnues), vide sinon. La phrase des Réglages et
    l'infobulle de la tuile Cycle de l'écran Stratégie le disent de même."""
    radius = info.get("radius_ly")
    if not radius:
        return tr(SCOPE_ANYWHERE_WORDS), ""
    center, origin = str(info.get("center") or ""), str(info.get("origin") or "")
    if not center:
        return tr(SCOPE_RADIUS_WORDS).format(int(radius), tr(SCOPE_NO_CENTER_WORDS)), tr(SCOPE_NO_CENTER_KNOWN_WORDS)
    where = tr(SCOPE_CENTER_WORDS.get(origin, SCOPE_CENTER_WORDS["profil"])).format(center)
    warning = "" if info.get("known") else tr(SCOPE_UNKNOWN_CENTER_WORDS).format(center)
    return tr(SCOPE_RADIUS_WORDS).format(int(radius), where), warning


def discord_scope_parts(info: Mapping[str, Any], kind: str = "powerplay") -> dict[str, str]:
    """La phrase en clair du périmètre Discord d'un webhook (`alerts.Scope.info` et jours de tendance BGS),
    dans la langue de l'interface : `text` la phrase, `warning` ce qui la contredit (coordonnées du centre
    inconnues ; à montrer en couleur d'avertissement), `foot` le rappel que l'écran Stratégie n'y change rien."""
    if kind == "bgs":
        named, faction = str(info.get("faction_name") or ""), info.get("faction")
        if not named:
            text = tr(BGS_NO_FACTION_WORDS).format(settings_path("squadron"))
        elif not faction:
            text = tr(BGS_UNKNOWN_FACTION_WORDS).format(named)
        else:
            days = {value: label for label, value in TREND_CHOICES}.get(info.get("trend_days"))
            trend = tr(days) if days else tr("{0} jours").format(info.get("trend_days"))
            if info.get("bgs_controlled_only", True):
                text = tr(BGS_SCOPE_WORDS).format(faction, trend)
            else:
                where = BGS_WHERE_WORDS.get(str(info.get("where")), BGS_WHERE_WORDS["lead"])
                text = tr(BGS_WIDE_SCOPE_WORDS).format(faction, tr(where), trend)
        return {"text": text, "warning": "", "foot": tr(SCOPE_FOOT_WORDS)}
    reach, warning = discord_scope_reach(info)
    parts = [reach, tr(SCOPE_WINDOW_WORDS).format(info.get("window_hours"))]
    powers = [str(p) for p in info.get("powers") or []]
    parts.append(tr(SCOPE_POWERS_WORDS).format(", ".join(powers)) if powers else tr(SCOPE_ALL_POWERS_WORDS))
    faction, named = info.get("faction"), str(info.get("faction_name") or "")
    if faction:
        parts.append(tr(SCOPE_FACTION_WORDS).format(faction))
    elif named:  # saisie (ou celle de l'escadron) mais inconnue localement : la carte BGS le dit aussi
        parts.append(tr(SCOPE_UNKNOWN_FACTION_WORDS).format(named))
    else:
        parts.append(tr(SCOPE_NO_FACTION_WORDS))
    text = tr(SCOPE_LEAD_WORDS).format(" · ".join(parts))
    if info.get("pp_controlled_only"):
        text += " " + powerplay_territory_text(info)
    return {"text": text, "warning": warning, "foot": tr(SCOPE_FOOT_WORDS)}


def powerplay_territory_text(info: Mapping[str, Any]) -> str:
    """Explain the restricted territory in the settings, previews and Strategy tooltip."""
    if not (faction := info.get("faction")):
        return tr("Faction non identifiée. Seules les cibles d’escadron sont suivies, même hors rayon.")
    return tr(
        "Dans ce périmètre, seuls les systèmes contrôlés par {0} sont suivis."
        " Les cibles d’escadron sont toujours incluses, même hors rayon."
    ).format(faction)


# un nombre et son unité ne se séparent pas en fin de ligne (« 6 / h » à 1520 px, relevé du 01/10/2026)
SCOPE_UNIT = re.compile(r"(\d) (h|AL|LY|jours?|days?|pts)\b")


def discord_scope_html(info: Mapping[str, Any], kind: str = "powerplay", warn: str = "#b8860b") -> str:
    """`discord_scope_parts` en texte riche : la phrase, l'avertissement en couleur `warn`, le pied ; un nombre reste
    sur la ligne de son unité."""
    parts = discord_scope_parts(info, kind)
    text = html.escape(parts["text"], quote=False)
    if parts["warning"]:
        text += f" <span style='color:{warn}'>{html.escape(parts['warning'], quote=False)}.</span>"
    return SCOPE_UNIT.sub(r"\1&nbsp;\2", f"{text} {html.escape(parts['foot'], quote=False)}")


def discord_scope_plain(info: Mapping[str, Any], kind: str, config: Mapping[str, Any] | None = None) -> str:
    """`discord_scope_parts` en texte simple, pour le terminal ; `config` : les réglages (`alerts.Settings`), dont
    la phrase BGS cite la durée de la tendance."""
    data = dict(info)
    bgs = (config or {}).get("bgs")
    pp = (config or {}).get("powerplay")
    if pp is not None:
        data.setdefault("pp_controlled_only", pp.controlled_only)
    if bgs is not None:
        data.setdefault("bgs_controlled_only", bgs.controlled_only)
        data.setdefault("where", bgs.where)
        data.setdefault("trend_days", getattr(bgs, "trend_days", 3))
    parts = discord_scope_parts(data, kind)
    warning = f" {parts['warning']}." if parts["warning"] else ""
    return f"{parts['text']}{warning} {parts['foot']}"


def discord_faction_note(info: Mapping[str, Any]) -> str:
    """À côté du champ « Faction » de la carte BGS, comme dans l'écran Stratégie : « → nom exact » quand il diffère
    de la saisie, « faction inconnue localement », ou rien."""
    typed = str(info.get("faction_typed") or "")
    named = str(info.get("faction_name") or "")
    faction = info.get("faction")
    if faction and faction != (typed or named):
        return f"→ {faction}"
    if named and not faction:
        return tr(FACTION_UNKNOWN_WORDS)
    return ""


def discord_faction_placeholder(info: Mapping[str, Any]) -> str:
    """Describe the squadron faction used when the faction field is empty."""
    squadron = str(info.get("squadron_faction") or "")
    return tr(FACTION_FROM_SQUADRON_WORDS).format(squadron) if squadron else tr(FACTION_DEFAULT_WORDS)


# ce que fait chaque tâche et quand elle tourne ; les tâches réseau n'ont pas de bouton (décision D168) : elles
# tournent seules, derrière un plancher entre deux passages
JOB_HELP = {
    "markets": N_(
        "Demande à Ardent les acheteurs des marchandises minables autour de la référence (prix, demandes)."
        " Toutes les 6 h, au début d'une session de jeu et quand la référence change ; jamais deux fois en moins"
        " de 30 min."
    ),
    "powerplay": N_(
        "Demande à Spansh l'état Powerplay des destinations sans état récent (100 fiches au plus), tes cibles"
        " d'abord."
        " Toutes les 12 h, une heure après le tick du jeudi et quand tu cibles un système ; jamais deux fois en"
        " moins de 30 min."
    ),
    "sites": N_(
        "Réimporte les listes communautaires de RES et de hotspots (EliteMining, EDPM) et résout leurs systèmes via"
        " Ardent. Tous les 7 jours, ou quand Emerit change de sources ; jamais deux fois en moins de 24 h."
    ),
    "enrich": N_(
        "Télécharge chez Spansh anneaux, hotspots, stations et marchés des meilleures destinations incomplètes, cinq"
        " par passage, les fiches que tu ouvres d'abord (une fois par fiche et par session, dans la même limite)."
        " Toutes les heures ; jamais deux fois en moins de 5 min."
    ),
    "history": N_(
        "La zone de chaque puissance suivie couvre ses systèmes et leurs voisins. Ta zone inclut aussi les"
        " systèmes de la faction suivie et tes cibles. Les jours d’archives EDDN manquants complètent"
        " l’historique. Pour un nouveau système, Emerit vérifie les fichiers locaux des quatorze derniers jours au"
        " plus et reprend après une interruption. Toutes les 12 h, une heure après le tick du jeudi ou après un"
        " changement de faction, de cible ou de puissance suivie, avec un délai minimal de 30 min."
    ),
    "candidates": N_(
        "Au démarrage, Emerit recalcule le classement avec les données locales de cette session, même si tes "
        "vaisseaux n’ont pas changé. Si le dernier classement enregistré est consultable, l’écran Destinations "
        "l’affiche avec sa date. Les passages suivants tiennent compte de l’intervalle prévu et des nouvelles "
        "données des journaux et de la collecte."
    ),
    "rescan": N_(
        "Relit tous les journaux pour compléter les événements retenus, sans rejouer les observations."
        " Automatique quand une nouvelle version en retient de nouveaux."
    ),
    "update": N_(
        "Par défaut, Emerit vérifie les mises à jour sur GitHub cinq minutes après le lancement, puis une fois "
        "par jour. La vérification transmet la version d’Emerit et lit quelques centaines d’octets. Après un échec, "
        "Emerit attend au moins six heures. L’écran Réglages te propose la mise à jour."
    ),
}


def _goods(refined_json: str | None) -> str:
    refined = json.loads(refined_json) if refined_json else {}
    goods = sorted(refined.items(), key=lambda kv: -kv[1])
    return ", ".join(f"{marked_term('commodity', k, short=True)} {v}" for k, v in goods) or "rien"


def tool_text(signature: str | None, rules: GameRules | None) -> str:
    """Outillage de coupe d'une session, en clair : la forme courte d'Emerit de chaque outil, le nom du client en
    infobulle (`sheet.tools_text`) ; « - » quand aucun Loadout ne l'a daté."""
    if not signature:
        return "-"
    return tools_text(signature, rules) if rules is not None else str(signature)


# la liste du niveau de RES d'une note (écran Ici) : les niveaux, du plus fort au plus faible, par leur terme
# (`res_note_items`), puis « aucun RES », une phrase d'Emerit
RES_NOTE_LEVELS: tuple[str, ...] = ("res_hazardous", "res_high", "res", "res_low")
NO_RES = "none"


def res_note_items() -> list[tuple[str, str]]:
    """Libellés et valeurs de la liste du niveau de RES d'une note, dans les termes affichés : « RES [Danger] »…"""
    return [*((res_text(level), level) for level in RES_NOTE_LEVELS), (tr("aucun RES"), NO_RES)]


def ring_choices(
    candidate: dict[str, Any] | None,
    material: str | None = None,
    rules: GameRules | None = None,
    *,
    lang: Lang | None = None,
) -> list[tuple[str, str]]:
    """Anneaux du système pour la note de RES : (libellé avec classe et hotspots, nom complet).

    `material` restreint la liste aux anneaux qui peuvent porter ce hotspot : ceux où il est relevé, et
    ceux jamais relevés dont la classe l'admet. Aucun anneau compatible ne serait un piège : la liste
    complète revient alors.
    """
    lang = lang or i18n.interface()
    evidence = (candidate or {}).get("evidence") or {}
    name = (candidate or {}).get("system_name")
    by_ring = evidence.get("hotspots_by_ring") or {}
    choices: list[tuple[str, str]] = []
    for ring in evidence.get("rings") or []:
        if ring.get("kind") != "ring" or not ring.get("ring"):
            continue
        klass = ring.get("class")
        entry = by_ring.get(ring.get("key") or "")
        signals = sorted((entry or {}).get("signals") or {}, key=lambda symbol: terms.fold(commodity_name(symbol)))
        if material and not _ring_admits(material, entry, signals, klass, rules):
            continue
        parts = [ring_class_text(klass, ui_lang=lang)]
        if entry is None:
            parts.append(lang.tr("anneau non relevé"))
        elif signals:
            parts.append(
                lang.ntr("hotspot {0}", "hotspots {0}", len(signals)).format(
                    ", ".join(commodity_name(s) for s in signals)
                )
            )
            if entry.get("coverage") == "partial":
                parts.append(lang.tr("relevé de hotspots partiel"))
            elif entry.get("coverage") == "conflicting":
                parts.append(lang.tr("relevés de hotspots contradictoires"))
        elif entry.get("coverage") in {"partial", "conflicting"}:
            parts.append(lang.tr("hotspots à vérifier"))
        else:
            parts.append(lang.tr("aucun hotspot relevé"))
        short = body_short(ring["ring"], name) or ring["ring"]
        choices.append((f"{short} ({', '.join(parts)})", str(ring["ring"])))
    # les anneaux que seul un site désigne (un drop sans catalogue des anneaux) : notables aussi
    listed = {ring_key(ring, name) for _label, ring in choices}
    for site in _site_rings(candidate or {}):
        key = ring_key(str(site["ring"]), name)
        if key in listed:
            continue
        listed.add(key)
        klass = site.get("class")
        entry = by_ring.get(site.get("key") or "")
        signals = sorted((entry or {}).get("signals") or {}, key=lambda symbol: terms.fold(commodity_name(symbol)))
        if material and not _ring_admits(material, entry, signals, klass, rules):
            continue
        parts = [ring_class_text(klass, ui_lang=lang), lang.tr("désigné par tes sites")]
        short = body_short(str(site["ring"]), name) or str(site["ring"])
        choices.append((f"{short} ({', '.join(parts)})", str(site["ring"])))
    if material and not choices:
        return ring_choices(candidate, None, rules, lang=lang)
    return choices


def _ring_admits(
    material: str,
    entry: dict[str, Any] | None,
    signals: list[str],
    ring_class: str | None,
    rules: GameRules | None,
) -> bool:
    """Cet anneau peut-il porter ce hotspot ? Relevé : seulement s'il y est. Non relevé : si sa classe
    l'admet (table communautaire), ou si sa classe est inconnue."""
    if entry is not None and (material in signals or entry.get("coverage") not in {"partial", "conflicting"}):
        return material in signals
    if rules is None or ring_class is None:
        return True
    return ring_class in (rules.asteroid.get(material) or {})


def res_form_key(candidate: dict[str, Any] | None) -> tuple[Any, ...]:
    """Signature des données qui alimentent la note de RES : anneaux et hotspots relevés.

    Tant qu'elle ne change pas, le rafraîchissement du guide ne réécrit pas les deux listes : il
    effacerait ta saisie en cours, comme il le faisait pour les pénalités.
    """
    evidence = (candidate or {}).get("evidence") or {}
    rings = tuple(
        (str(r.get("ring")), str(r.get("class") or ""))
        for r in evidence.get("rings") or []
        if r.get("kind") == "ring" and r.get("ring")
    )
    spots = tuple(
        (key, (entry or {}).get("coverage"), tuple(sorted((entry or {}).get("signals") or {})))
        for key, entry in sorted((evidence.get("hotspots_by_ring") or {}).items())
    )
    sites = tuple(sorted(str(site["ring"]) for site in _site_rings(candidate or {})))
    return ((candidate or {}).get("system_address"), rings, spots, sites)


def res_notes_text(candidate: dict[str, Any] | None, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Render received manual RES notes without relabelling opaque source data.

    An explicit UI language also pins client terms; its code supplies the client
    default. Without it, preserve canonical text, ordering and owner calls.
    """
    evidence = (candidate or {}).get("evidence") or {}
    name = (candidate or {}).get("system_name")
    client = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    parts: list[str] = []
    for site in evidence.get("sites") or []:
        notes = [s for s in site.get("sources") or [] if s.get("kind") == "note"]
        if not notes:
            continue
        level = site.get("res_class")
        if lang is None:
            label = "aucun RES" if site.get("no_res") else (res_level_text(level) if level else "?")
        else:
            label = (
                lang.tr(N_("aucun RES"))
                if site.get("no_res")
                else (res_level_text(level, terms_code=client) if level else "?")
            )
        where = body_short(site.get("ring"), name) or site.get("ring")
        spot = next((str(n.get("material")) for n in notes if n.get("material")), "")
        if lang is None:
            hotspot = f", hotspot {commodity_name(spot)}" if spot else ""
            parts.append(f"{label} sur {where}{hotspot} (noté le {fmt_day(notes[-1].get('at'))})")
        else:
            hotspot = lang.tr(N_(", hotspot {0}")).format(commodity_name(spot, terms_code=client)) if spot else ""
            parts.append(
                lang.tr(N_("{0} sur {1}{2} (noté le {3})")).format(
                    label, where, hotspot, fmt_day(notes[-1].get("at"), lang=lang)
                )
            )
    if lang is None:
        if parts:
            return "tes notes : " + " ; ".join(parts)
        return "aucune note ; un drop enregistre déjà l'anneau et le niveau du RES"
    if parts:
        return lang.tr(N_("tes notes : {0}")).format(lang.tr(N_(" ; ")).join(parts))
    return lang.tr(N_("aucune note ; un drop enregistre déjà l'anneau et le niveau du RES"))
