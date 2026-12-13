# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Fiche d'essai d'un système candidat.

Une fiche rassemble, pour un système, ce qu'Emerit sait et d'où, ce que tes journaux ont vérifié, tes
essais passés et ce qu'il reste à faire sur place. Elle ne prédit rien : les seuls chiffres de rendement
et de mérites sont ceux mesurés dans tes journaux.

La fiche est d'abord un document structuré (`document`) : en-tête de faits, puis des sections faites de
paragraphes, de tableaux et de listes. `render` l'écrit en texte (terminal, `emerit sheet`) et `render_html`
dans le sous-ensemble HTML de Qt (titres, tableaux, couleurs) pour le panneau du guide.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from math import isfinite
from typing import Any, Literal

from emerit import checks, contribution, i18n, market_selection, mixed_hold, rank_prose, terms, tracking, trials
from emerit import loops as power_loops
from emerit.acquisition_advice import AcquisitionMiningAdvice
from emerit.acquisition_advice import project as acquisition_mining_advice
from emerit.bgs import bgs_state, bgs_states, jurisdiction_msg, jurisdiction_warning, state_label, states_label
from emerit.candidates import (
    BGS_STATE_CONFLICT,
    RING_VERDICT_KEYS,
    Candidate,
    _apply_state_prices,
    _fixed_markets,
    _mining_receipt_admits_decision,
    _mining_receipt_is_well_formed,
    age_hours,
    body_short,
    carrier_effect,
    confirmed_at,
    exclusion_reason,
    expected_price_text,
    fmt_day,
    fmt_population,
    followed_conduct,
    followed_warning,
    is_chosen,
    mining_block,
    mining_decision_available,
    mining_receipt_reference_rate,
    mining_stop_text,
    penalties_apply,
    price_means,
    rate_fact_text,
    recorded_ground_placement,
    ring_key,
    stale_penalties_text,
    station_now,
    status_label,
    tick_suffix,
    verdict,
)
from emerit.catalog import PAD_RANK, classify_signal, ship_name
from emerit.config import Settings
from emerit.i18n import N_, Lang, Nn_, ntr, tr
from emerit.msg import Arg, Msg
from emerit.powerplay import FOCUS_MARK, cycle_id, iso_utc, parse_timestamp
from emerit.rules import (
    ASTEROID_METHODS,
    METHOD_LABELS,
    MINING_ACTIVITY,
    TOOL_SIZE_LABELS,
    GameRules,
    parse_tool_signature,
)
from emerit.score import (
    CONFIDENCE_HELP,
    SOURCE_LABELS,
    confidence_help,
    fmt_merits,
    hold_text,
    law_text,
    measured_text,
    project_mining_notes,
    source_label,
    stale_sales_text,
)

# les classes d'anneau, les réserves, les niveaux de RES, les marchandises et les effets sont des termes du jeu,
# marqués là où la fiche les compose (`marked_term`) : le rendu HTML porte l'autre client en infobulle
RES_ORDER = ("res_hazardous", "res_high", "res", "res_low")
SOURCE_NAMES = {
    "journal": N_("toi"),
    "local": N_("toi"),
    "eddn": N_("EDDN"),
    "spansh": N_("Spansh"),
    "ardent": N_("Ardent"),
    "note": N_("ta note"),
    "drop": N_("ton drop"),
}
STATUS_TONES = {
    "recommandable": "ok",
    "à vérifier": "warn",
    "exclu": "danger",
    "EXPLOITER": "ok",
    "RESTE": "ok",
    "NEXT": "warn",
    "STOP": "danger",
    "EXCLU": "danger",
}
QUOTE_AGE_TONES = {"recent": "ok", "aging": "warn", "old": "danger", "unknown": "muted"}
# colours of the HTML documents; the window replaces them with its palette (`emerit.app.theme.html_colors`,
# decision D166), the command line and the tests keep these light ones
HTML_COLORS: dict[str, str] = {
    "text": "#1b1f24",
    "muted": "#5f6b7a",
    "heading": "#2b5797",
    "highlight": "#fff3c4",
    "stripe": "#f7f9fb",
    "row": "#ffffff",
    "table_head": "#e6ebf0",
    "ok": "#1f7a3a",
    "warn": "#886a00",
    "danger": "#8b2c2c",
}


def set_html_colors(colors: Mapping[str, str]) -> None:
    HTML_COLORS.update({k: v for k, v in colors.items() if k in HTML_COLORS})


def status_tone(status: str | None, tones: Mapping[str, str] = STATUS_TONES) -> str:
    """Ton d'un statut ou d'un verdict, choisi d'après sa clé entière : la valeur est la clé seule (« à vérifier »,
    qui contient une espace) ou la clé suivie de sa phrase (« STOP : soute pleine »). La clé la plus longue
    l'emporte ; « muted » sans clé connue. On lui passe la clé, jamais le mot affiché (`status_label`) : « écarté »
    ou « VENDRE » n'ont pas de ton."""
    text = str(status or "")
    for key in sorted(tones, key=len, reverse=True):
        if text == key or text.startswith(f"{key} "):
            return tones[key]
    return "muted"


def status_color(status: str | None, colors: Mapping[str, str] | None = None) -> str:
    tones = colors or HTML_COLORS
    return tones.get(status_tone(status), tones["muted"])


# Find surface stations under their planet. Odyssey settlements are reported as Settlement by Spansh
# and OnFootSettlement in game journals.
SURFACE_SETTLEMENTS = frozenset({"Settlement", "OnFootSettlement", "Surface Settlement"})
SURFACE_STATIONS = frozenset(
    {
        "Planetary Outpost",
        "CraterOutpost",
        "Planetary Port",
        "CraterPort",
        "SurfaceStation",
        "Planetary Construction Depot",
        "PlanetaryConstructionDepot",
    }
)
MEGASHIPS = frozenset({"Mega ship", "MegaShip"})


class BlockText(str):
    """Plain document text with a stable, non-displayed identifier."""

    key: str
    annotations: tuple[BlockText, ...]

    def __new__(cls, text: str, key: str, annotations: tuple[BlockText, ...] = ()) -> BlockText:
        value = super().__new__(cls, text)
        value.key = key
        value.annotations = annotations
        return value

    def __reduce__(self):
        return type(self), (str(self), self.key, self.annotations)


class Gap(BlockText):
    """A missing-data paragraph identified where it is composed."""


CHECKLIST_FACT = "À confirmer sur place"  # le fait qui liste ce qui tient le statut « à vérifier »
CARRIER_FACT = "Porte-vaisseaux de forteresse"  # le fait du porte-vaisseaux, dans le terme du client français (D222)
TODO_TITLE = "À faire sur place"  # la section de la routine sur place, que l'écran Ici porte dans « À faire ici »
# Ce qui manque pour chiffrer le système, tel que la fiche le dit : l'écran Ici retire ces phrases des documents et les
# rassemble au pied de « À faire ici », chacune avec le geste qui la comble (`present.here_documents`) ; la sortie
# texte de `emerit sheet` les garde telles quelles
RINGS_UNKNOWN = Gap("Anneaux : inconnus (scan du système sur place, ou `emerit enrich`)", "rings")
NO_ORDER = Gap("Aucun ordre exploitable connu : rien à retenir pour l'évaluation.", "no_order")
NO_BUY_ORDER = Gap(
    "Aucun ordre d'achat connu ici pour ce qui est présent dans le système (`emerit markets`).", "no_buy_order"
)
NO_STATION = Gap("Aucune station connue (`emerit enrich`).", "stations")
NO_SCORE = Gap("pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit", "score")
NO_TRIALS = BlockText(
    "aucun", "no_trials"
)  # « Tes sessions ici » sans mesure : la facette « Mes mesures » invite à mesurer à la place
ACTIVITIES_TABLE = "activities"  # la table des activités du score, la même que celle de la synthèse
# ce que dit la table des activités du score : il part avec elle quand la facette la laisse à « Quoi faire »
FIRST_ROW_NOTE = BlockText(
    "Le score du système est celui de la première ligne, la meilleure de tes activités cochées ;"
    " les activités non cochées sont là pour dire ce qu'elles vaudraient.",
    "first_row",
)
PRESENCE_ORDER = {"measured": 0, "hotspot": 1, "planetary": 2, "prior": 3}
MAX_PLANETARY_BUYERS = 5  # marchandises des corps posables listées au plus, hors mesure et hotspot
MAX_PRIOR_BUYERS = 6  # marchandises seulement compatibles avec les anneaux (a priori) listées au plus
MAX_STATIONS = 8
MAX_FOLDED = 12  # marchandises repliées dans la note « aussi présents » au plus
MAX_OTHER_BUYERS = 2  # autres acheteurs détaillés par marchandise ; le reste compté
# gras d'un fragment de cellule : deux caractères de contrôle, rendus en HTML, retirés en texte brut.
# Les tables ne savaient mettre en gras qu'une colonne entière, ce qui ne sert à rien sur une cellule
# longue : seul le prix le plus haut a besoin de sauter aux yeux.
BOLD_OPEN, BOLD_CLOSE = "", ""
# terme du jeu d'un fragment (décision 3) : « TERM_OPEN famille TERM_FIELD clé TERM_FIELD langue TERM_WORD mot
# TERM_CLOSE », des caractères de contrôle que le rendu HTML change en <span title> (l'infobulle de `terms.tip`) et que
# le texte brut retire. La fiche marque un terme là où elle le compose (`marked_term`), jamais en cherchant un mot dans
# sa prose : « Aucune station connue » ou « RES Low » ne sont pas des termes.
TERM_OPEN, TERM_FIELD, TERM_WORD, TERM_CLOSE = "\x0e", "\x1f", "\x1e", "\x0f"
SHORT_FLAG = "+short"  # après la langue : le terme est montré sous sa forme courte (`marked_term(short=True)`)
_TERM_MARK = re.compile("\x0e([^\x1e\x0f]*)\x1e([^\x0f]*)\x0f")
_QUOTE_AGE_MARK = re.compile(r"\x11(recent|aging|old|unknown)\x1e([^\x12]*)\x12")
MAX_SALE_ROWS = 8  # lignes de la table de vente au moins, au-delà des marchandises évaluées et des hotspots


# --- document structuré ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class Table:
    columns: tuple[str, ...]
    rows: list[list[str]]
    numeric: frozenset[int] = frozenset()  # colonnes alignées à droite
    strong: frozenset[int] = frozenset()  # colonnes en gras : la valeur essentielle de chaque ligne
    highlight: frozenset[int] = frozenset()  # lignes mises en évidence (fond jaune pâle, gras)
    muted: frozenset[int] = frozenset()  # lignes grisées : lisibles, mais écartées
    # le nom stable d'une table qu'un autre document porte aussi (« activities ») : la fiche à facettes n'en garde
    # qu'une ; jamais rendu
    key: str = ""
    annotations: tuple[BlockText, ...] = field(default=(), kw_only=True)
    cell_anchors: dict[tuple[int, int], str] = field(default_factory=dict, kw_only=True)
    section_links: dict[tuple[int, int], str] = field(default_factory=dict, kw_only=True)


@dataclass(frozen=True, slots=True)
class FacetReference:
    """A local document link bound to an accepted system and document generation."""

    address: int
    generation: int
    label: str
    facet: Literal["markets"] = "markets"

    def __post_init__(self) -> None:
        if (
            self.facet != "markets"
            or isinstance(self.address, bool)
            or not isinstance(self.address, int)
            or self.address <= 0
            or isinstance(self.generation, bool)
            or not isinstance(self.generation, int)
            or self.generation < 0
        ):
            raise ValueError("Invalid local facet reference")

    @property
    def href(self) -> str:
        return f"emerit-facet:markets?address={self.address}&generation={self.generation}"


@dataclass(frozen=True, slots=True)
class MiningQuoteDetail:
    """Captured, bounded quote lines omitted from the initial mining summary."""

    rows: tuple[str, ...]
    label: str
    captured_at: str
    ui_language: str
    terms_language: str


def quote_capture_time(stamp: str, *, lang: Lang | None = None) -> str:
    """Display a captured instant in UTC without changing its admission identity."""
    if type(stamp) is not str:
        return "?"
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if moment.tzinfo is None or moment.utcoffset() is None:
            return "?"
        utc = moment.astimezone(UTC)
    except (ValueError, OverflowError):
        return "?"
    ui = i18n.interface() if lang is None else lang
    return ui.tr("{0} à {1} UTC").format(ui.date(utc), utc.strftime("%H:%M:%S"))


# The fallback keeps the exact count and first six prices when detail would be
# disproportionately expensive. These limits are presentation-only.
MINING_QUOTE_DETAIL_ROWS = 256
MINING_QUOTE_DETAIL_COMPARISONS = 100_000
MINING_QUOTE_DETAIL_CHARACTERS = 131_072
MINING_QUOTE_PENDING_HREF = "emerit-mining-quotes:pending"


@dataclass(slots=True)
class Section:
    """Une section d'un document. `key` : son nom stable (ASCII), celui que la fenêtre range dans une facette et dont
    elle fait une ancre ; le titre est une phrase, qui peut changer ou se traduire."""

    title: str
    blocks: list[tuple[str, Any]] = field(default_factory=list)
    key: str = ""

    def p(self, text: str) -> None:
        self.blocks.append(("p", text))

    def note(self, text: str) -> None:
        self.blocks.append(("note", text))

    def strong(self, text: str) -> None:
        self.blocks.append(("strong", text))

    def table(self, table: Table) -> None:
        self.blocks.append(("table", table))

    def bullets(self, items: list[str]) -> None:
        if items:
            self.blocks.append(("bullets", list(items)))

    def checks(self, items: list[str]) -> None:
        if items:
            self.blocks.append(("checks", list(items)))


@dataclass(frozen=True, slots=True)
class Fact:
    """A document fact whose identity and presentation never depend on its label."""

    key: str
    label: str
    value: str
    strong: bool = field(default=False, kw_only=True)
    status_key: str = field(default="", kw_only=True)
    tone: str = field(default="", kw_only=True)
    gap_key: str = field(default="", kw_only=True)

    def __iter__(self):
        """Keep plain label/value iteration available to text consumers."""
        return iter((self.label, self.value))


@dataclass(slots=True)
class Document:
    name: str
    status: str
    facts: list[Fact]
    sections: list[Section]
    kind: str = ""


# --- document keys --------------------------------------------------------------------------------------------

# la facette de chaque fait et de chaque section, par genre de document : « todo » (Quoi faire), « mining » (Mérites
# et minage), « powerplay » (Powerplay et BGS), « measures » (Mes mesures) ; « zone » : ce que portent les zones A à E
# de la fiche (statut, verdict, liste à confirmer, routine sur place). Une section de carte (« card:… ») va avec les
# consignes, dans « Quoi faire ». Un identifiant que deux documents portent (le verdict, la soute, l'état Powerplay, la
# distance) va dans la même facette : la fiche n'en garde qu'un (tranche 4). « zone » vaut exactement ce que les zones
# d'Ici montrent déjà (`present.here_documents` le retire des documents) : rien de ce qu'elles ne montrent pas.
FACETS: Mapping[str, Mapping[str, str]] = {
    "activity_history": {"activity_history": "todo"},
    "sheet": {
        "status": "zone",
        "checklist": "zone",
        "verdict": "zone",
        "powerplay": "powerplay",
        "effect": "mining",
        "rate": "mining",
        "system": "powerplay",
        "distance": "mining",
        "fortress": "mining",
        "notes": "mining",
        "mining": "mining",
        "selling": "mining",
        "hold": "todo",
        "score": "mining",
        "cargo_fleet": "todo",
        "applied": "rules",
        "trials": "measures",
        "todo": "zone",
    },
    "synthesis": {
        "verdict": "zone",
        "backlog": "todo",  # ce que la raffinerie a rendu après soute pleine, et son reliquat : avec la soute
        "quay": "todo",
        "followed": "zone",
        "potential": "mining",
        "ignore": "todo",
        "cycle": "todo",
        "time": "todo",
        "hold": "todo",
        "activities": "todo",
        "targets_here": "mining",
        "landmarks": "todo",
    },
    "strategy": {
        "powerplay": "powerplay",
        "margin": "powerplay",
        "at_tick": "powerplay",
        "counters": "powerplay",
        "reading": "powerplay",
        "decoding": "powerplay",
        "faction": "powerplay",
        "population": "powerplay",
        "distance": "mining",
        "bgs_tick": "powerplay",
        "card": "todo",
        "metrics": "powerplay",  # « Chiffres » de chaque carte
        "recent": "powerplay",
        "past_cycles": "powerplay",
        "supports": "powerplay",
        "race": "powerplay",
        "factions": "powerplay",
        "conflicts": "powerplay",
    },
    # les consignes des cartes du dernier tableau de bord (`present.consignes_document`) : « Quoi faire »
    "cards": {"card": "todo"},
    # l'économie et la sécurité du système seules (`present.economy_document`), à côté de la faction et de la
    # population de la fiche Stratégie
    "economy": {"system": "powerplay"},
}


def facet_of(document: Document, key: str) -> str | None:
    """La facette d'un fait ou d'une section (son identifiant, `card:…` compris) dans son document ; None si le
    document ou l'identifiant n'en a pas."""
    table = FACETS.get(document.kind) or {}
    return table.get(key.split(":", 1)[0]) if key else None


def fact_value(document: Document, key: str) -> str | None:
    """La valeur d'un fait, d'après son identifiant ; None quand le document ne l'a pas."""
    return next((fact.value for fact in document.facts if fact.key == key), None)


def section_by_key(document: Document, key: str) -> Section | None:
    """La section d'un document, d'après son identifiant ; None quand le document ne l'a pas."""
    return next((section for section in document.sections if section.key == key), None)


# --- données de la fiche --------------------------------------------------------------------------------------


def build(
    conn: sqlite3.Connection,
    candidate: Candidate,
    now: datetime,
    *,
    settings: Settings | None = None,
    rules: GameRules | None = None,
    selection: market_selection.Snapshot | None = None,
) -> dict[str, Any]:
    """Toutes les données d'une fiche, sérialisables en JSON.

    `rules` permet de dresser la liste des acheteurs de ce qui est présent dans le système (hotspots, teneurs
    mesurées, corps posables) ; `settings` donne le pad de ton vaisseau (`required_pad`, celui de l'évaluation) : les
    acheteurs où tu ne peux pas te poser sortent de la table (sur un système fourni en stations, elle redevient
    lisible), comptés dans `hidden_buyers`, et la fiche dit ce pad (`pad`). Aucun filtre de l'écran Destinations n'y
    entre : un filtre d'affichage ne change jamais un calcul (le filtre « pad » ne fait que masquer des lignes).
    """
    address = candidate.system_address
    selection = selection if selection is not None else market_selection.load(conn)
    summary = trials.summarize(conn, address)
    overall = trials.summarize(conn, None, activity="undermining")
    row = candidate.as_row()
    visits = [dict(r) for r in trials.list_visits(conn, address, limit=5)]
    floor = settings.required_pad if settings is not None else None
    mining_ship = (candidate.evidence.get("activity_ships") or {}).get(MINING_ACTIVITY) or {}
    if mining_ship.get("pad") in PAD_RANK:
        floor = mining_ship["pad"]
        if settings is not None:
            settings = replace(settings, required_pad=floor)
    fleet_pads = sorted({o["pad"] for o in _sale_outfits(candidate.evidence)}, key=PAD_RANK.__getitem__)
    buyers, hidden = (
        _buyers(conn, row, settings, rules, floor, now, selection=selection) if rules is not None else ([], {})
    )
    tried = summary.as_dict()
    if rules is not None and summary.merit_moments:
        # ce qui majorait chaque vente sans majorer les points (avantage d'escadron, cible du jour relevée), retiré
        # comme au Bilan : la fiche dit les mêmes points de sape que lui (`_trials_rows`)
        boosts = contribution.Boosts.load(conn, rules)
        power = settings.power if settings is not None else None
        tried["merit_boosts"] = [
            list(
                boosts.of(
                    rules,
                    power=power,
                    kind="undermining",
                    moment=moment,
                    address=address,
                    faction=row.get("controlling_faction"),
                )
            )
            for moment in summary.merit_moments
        ]
    # la soute mêlée conseillée sur l'anneau où l'évaluation fait miner (5 octobre 2026) : estimée, dite seulement quand
    # un mélange y rapporte assez de plus que la meilleure marchandise seule
    advice = mixed_hold.for_candidate(conn, row, rules) if rules is not None else None
    return {
        "generated_at": iso_utc(now),
        "pad": floor,
        "mining_pads": fleet_pads,
        "candidate": row,
        "market_selection": selection.facts(conn, address),
        "mixed_hold": asdict(advice) if advice is not None else None,
        "mixed_hold_gain": rules.mixed_hold.min_gain if rules is not None else None,
        "trials": tried,
        "overall_undermining": overall.as_dict(),
        "sessions": [dict(r) for r in trials.list_sessions(conn, address, limit=5)],
        "sales": [dict(r) for r in trials.list_sales(conn, address, limit=5)],
        "visits": visits,
        "buyers": buyers,
        "hidden_buyers": hidden,
        "res_counts": _res_counts(conn, visits[0]) if visits else None,
        "verdict": _verdict(row, visits, rules) if rules is not None and visits else None,
        "ledger": trials.prediction_ledger(conn, address, limit=5, rules=rules),
        "donations": trials.list_donations(conn, address),
    }


def _verdict(row: dict[str, Any], visits: list[dict[str, Any]], rules: GameRules) -> dict[str, Any] | None:
    """Verdict sur l'anneau de ton dernier drop, avec ce que tu y as déjà prospecté ; quand le minage ne paie rien
    ici (carrier forteresse, acquisition), le verdict le dit au lieu d'arbitrer les anneaux."""
    blocked = mining_block(row)
    if blocked:
        text = mining_stop_text(blocked)
        return {"state": "blocked", "key": "EXCLU", "text": f"{status_label('EXCLU')} : {text}", "detail": text}
    try:
        drops = json.loads(visits[0].get("res_drop_list") or "[]")
    except ValueError:
        return None
    if not isinstance(drops, list) or not drops:
        return None
    here = drops[-1].get("body_name") if isinstance(drops[-1], dict) else None
    if not here:
        return None
    prospected = 0
    system_name = row.get("system_name")
    for measured in ((row.get("evidence") or {}).get("prospecting") or {}).values():
        if body_short(measured.get("ring"), system_name) == body_short(here, system_name):
            prospected = int(measured.get("asteroids") or 0)
    return verdict(row, here, prospected, rules)


def _res_counts(conn: sqlite3.Connection, visit: dict[str, Any]) -> dict[str, Any] | None:
    """Sites RES vus pendant ton dernier passage (signaux FSS), comptés par niveau."""
    first, last = visit.get("first_event_id"), visit.get("last_event_id")
    if first is None or last is None:
        return None
    counts: dict[str, int] = {}
    for (payload,) in conn.execute(
        "SELECT payload FROM journal_events WHERE event = 'FSSSignalDiscovered' AND event_id BETWEEN ? AND ?",
        (first, last),
    ):
        try:
            ev = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(ev, dict) or ev.get("SignalType") != "ResourceExtraction":
            continue
        klass = classify_signal(ev.get("SignalName"), ev.get("SignalType"), ev.get("IsStation")) or "res"
        counts[klass] = counts.get(klass, 0) + 1
    if not counts:
        return None
    return {"at": visit.get("honk_at") or visit.get("arrived_at"), "counts": counts}


def _presence(
    evidence: dict[str, Any], rules: GameRules, system_name: str, retained: Mapping[str, Any] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Collect measured, hotspot and planetary evidence separately from compatible classes.

    Recorded ores and refined tonnes identify their own bodies even without a compatible class or a reported
    location count. The retained planetary site comes first; a class alone never becomes observed evidence.
    """
    presence: dict[str, list[dict[str, Any]]] = {}
    rings_by_key = {r["key"]: r for r in evidence.get("rings") or [] if r.get("key")}
    by_ring = evidence.get("hotspots_by_ring") or {}
    for key, entry in by_ring.items():
        signals = entry.get("signals") or {}
        if not signals or any(other != key and other.startswith(key + " ") for other in by_ring):
            continue  # relevé au niveau de la planète (Spansh) : doublon des anneaux détaillés
        ring = rings_by_key.get(key) or {}
        # relevé au niveau du corps (« hotspot 3 ») : la classe de l'anneau est inconnue, mais celles
        # des anneaux de ce corps la bornent, ce qui suffit à dire quelle méthode l'atteindrait
        body_rings = [r for other, r in rings_by_key.items() if other.startswith(key + " ")]
        body_classes = sorted({str(r.get("class")) for r in body_rings if r.get("class")})
        method_unknown = not ring.get("class") and (
            bool(ring) or not body_rings or any(not r.get("class") for r in body_rings)
        )
        for commodity, count in signals.items():
            presence.setdefault(commodity, []).append(
                {
                    "kind": "hotspot",
                    "ring": entry.get("ring"),
                    "count": int(count),
                    "class": ring.get("class"),
                    "classes": body_classes,
                    **({"method_unknown": True} if method_unknown else {}),
                }
            )
    for measured in (evidence.get("prospecting") or {}).values():
        asteroids = int(measured.get("asteroids") or 0)
        if not asteroids:
            continue
        measured_ring = rings_by_key.get(ring_key(measured.get("ring"), system_name) or "") or {}
        for commodity, stats in (measured.get("materials") or {}).items():
            known = stats.get("event_known")
            hits = stats.get("event_positive")
            mean = stats.get("event_mean")
            share = stats.get("event_share")
            valid_surface = (
                type(known) is int
                and known == asteroids
                and type(hits) is int
                and 0 < hits <= asteroids
                and _finite_number(mean)
                and 0 < mean <= 100
                and _finite_number(share)
                and 0 < share <= 1
            )
            # Surface evidence does not certify the historical core counter.
            cores = 0
            hits = hits if valid_surface else 0
            if hits or cores:
                presence.setdefault(commodity, []).insert(
                    0,
                    {
                        "kind": "measured",
                        "ring": measured.get("ring"),
                        "class": measured_ring.get("class"),
                        **({"method_unknown": True} if not measured_ring.get("class") else {}),
                        "hits": hits,
                        "cores": cores,
                        "asteroids": asteroids,
                        "mean": mean if valid_surface else None,
                        "share": share if valid_surface else None,
                    },
                )
    strong = set(presence)
    system_classes = list(evidence.get("system_ring_classes") or [])
    if system_classes:
        for commodity, (classes, _measure) in rules.entries(ASTEROID_METHODS).items():
            classes_ok = [k for k in system_classes if k in classes]
            if commodity in strong:
                # A measured site or hotspot leaves other rings eligible when their class supports a mining method
                # absent from the known sites.
                rings = rules.asteroid.get(commodity, {})
                covered = _fact_classes(presence[commodity], system_classes, rings)
                reached = {m for k in covered for m in rings.get(k, ())}
                classes_ok = [k for k in classes_ok if k not in covered and set(rings.get(k, ())) - reached]
            if not classes_ok:
                continue
            priors = [p for p in (rules.frequency_of(commodity, k) for k in classes_ok) if p is not None]
            presence.setdefault(commodity, []).append(
                {"kind": "prior", "classes": classes_ok, "prior": max(priors) if priors else None}
            )
    bodies = list(evidence.get("bodies") or [])
    chosen = retained if retained is not None and retained.get("method") == "planetary" else None
    site = (chosen or {}).get("body") or {}
    for commodity, classes in rules.planetary.items():
        aimed = chosen is not None and commodity == chosen.get("commodity")
        matching = [
            b
            for b in bodies
            if (
                commodity in (b.get("noted") or ())
                or (b.get("refined") or {}).get(commodity)
                or (
                    b.get("class") in classes
                    and ((b.get("mining_locations") or 0) > 0 or (aimed and b.get("name") == site.get("name")))
                )
            )
        ]
        if not matching:
            continue
        fact: dict[str, Any] = {
            "kind": "planetary",
            "classes": sorted({str(b["class"]) for b in matching if b.get("class") in classes}),
            "seen": [
                {"name": b.get("name"), "tons": int(b["refined"][commodity])}
                for b in matching
                if (b.get("refined") or {}).get(commodity)
            ],
        }
        noted = [{"name": b.get("name")} for b in matching if commodity in (b.get("noted") or ())]
        if noted:
            fact["noted"] = noted
        if aimed and site:
            fact["site"] = {
                "name": site.get("name"),
                "class": site.get("class"),
                "locations": site.get("mining_locations"),
                "noted": any(b.get("name") == site.get("name") for b in noted),
            }
        facts = presence.setdefault(commodity, [])
        if aimed:
            facts.insert(0, fact)
        else:
            facts.append(fact)
    return presence


def _fact_classes(facts: list[dict[str, Any]], system_classes: Sequence[str], rings: dict[str, Any]) -> set[str]:
    """Classes d'anneaux que des relevés (mesure, hotspot) couvrent : celle de l'anneau, sinon celles des anneaux
    du corps ; un relevé sans aucune classe couvre toutes celles du système, comme dans `_methods_for`."""
    covered: set[str] = set()
    for fact in facts:
        if fact.get("method_unknown"):
            continue
        classes = [fact["class"]] if fact.get("class") else list(fact.get("classes") or [])
        covered.update(classes or [k for k in system_classes if k in rings])
    return covered


def _methods_for(
    commodity: str,
    facts: list[dict[str, Any]],
    rules: GameRules,
    system_classes: Sequence[str] = (),
    *,
    confirmed_only: bool = False,
) -> list[str]:
    """Méthodes qui atteignent cette marchandise **ici**, d'après les classes d'anneaux en présence.

    La table communautaire donne les méthodes par classe d'anneau : lister celles d'une autre classe
    ferait croire qu'on peut laser une painite là où aucun anneau métallique n'existe. Quand la classe
    de l'anneau manque (hotspot relevé au niveau du corps), les anneaux du corps puis ceux du système
    bornent la réponse ; vide, c'est qu'aucune méthode ne l'atteint ici.
    """
    methods: list[str] = []
    rings = rules.asteroid.get(commodity, {})
    for fact in facts:
        if fact["kind"] == "planetary":
            methods.append("planetary")
            continue
        if fact.get("method_unknown"):
            continue
        classes = [fact["class"]] if fact.get("class") else list(fact.get("classes") or [])
        if not classes:
            classes = [k for k in system_classes if k in rings]
        for klass in classes:
            available = rules.confirmed_methods(commodity, klass) if confirmed_only else rings.get(klass, ())
            methods.extend(m for m in available if m not in methods)
    if (
        not methods
        and not system_classes
        and not any(fact.get("method_unknown") or fact.get("class") or fact.get("classes") for fact in facts)
    ):
        methods = (
            [m for klass in rings for m in rules.confirmed_methods(commodity, klass)]
            if confirmed_only
            else list(rules.methods_of(commodity))
        )
    return [m for m in (*ASTEROID_METHODS, "planetary") if m in methods]


def _methods_text(
    methods: list[str],
    enabled: frozenset[str] = frozenset(),
    *,
    lang: Lang | None = None,
    unknown: bool = False,
    unverified: Sequence[str] = (),
) -> str:
    """Les méthodes qui atteignent la marchandise **ici**, d'après les classes d'anneaux en présence ; parmi elles,
    celles que tu évalues quand la fiche les connaît (`enabled`). Les autres se disent sur le relevé qu’elles seules
    atteignent (`_presence_text`).

    Celles qu'aucune de tes méthodes activées ne couvre ne sont plus dans la table : `_hidden_note` les nomme,
    avec la méthode qu'il faudrait activer.
    """
    if unknown:
        selected = [m for m in methods if m in enabled] if enabled else methods
        label = "méthode à confirmer" if lang is None else lang.tr("méthode à confirmer")
        if not selected:
            return label
        return (
            _methods_text(selected, lang=lang, unverified=unverified)
            + (" ; " if lang is None else lang.tr(" ; "))
            + label
        )
    if not methods:
        return "aucune sur ces anneaux" if lang is None else lang.tr("aucune sur ces anneaux")
    yours = [m for m in methods if m in enabled] if enabled else methods
    labels = []
    for method in yours or methods:
        label = METHOD_LABELS.get(method, method)
        label = label if lang is None else lang.tr(label)
        if method in unverified:
            template = N_("{0} (à confirmer)")
            label = (template if lang is None else lang.tr(template)).format(label)
        labels.append(label)
    return ", ".join(labels)


def _tier(facts: list[dict[str, Any]]) -> int:
    return min(PRESENCE_ORDER.get(f["kind"], 9) for f in facts)


def mining_place(c: Mapping[str, Any]) -> str:
    """Le système où l'évaluation fait miner : l'appui retenu en acquisition (2 octobre 2026), sinon le système même.
    Les clés d'anneau de ses relevés se lisent avec son nom (`candidates.ring_key`)."""
    source = (c.get("evidence") or {}).get("acquisition_source")
    source = source if isinstance(source, Mapping) else {}
    return str(source.get("name") or c.get("system_name") or "")


def acquisition_distance_text(advice: AcquisitionMiningAdvice, *, lang: Lang | None = None) -> str:
    """Name the consulted target as origin, preserving a known zero and an unknown distance."""
    origin = advice.target_name or (tr("le système consulté") if lang is None else lang.tr("le système consulté"))
    if advice.distance_ly is None:
        return (tr("Distance depuis {0} inconnue") if lang is None else lang.tr("Distance depuis {0} inconnue")).format(
            origin
        )
    return (tr("{0} AL de {1}") if lang is None else lang.tr("{0} AL de {1}")).format(
        i18n.interface().decimal(advice.distance_ly) if lang is None else lang.decimal(advice.distance_ly, 1), origin
    )


def acquisition_advice_text(advice: AcquisitionMiningAdvice, *, lang: Lang | None = None) -> str:
    """Compose one advice line from validated facts, independently of its native placement."""
    if advice.issue == "same_address":
        return (
            tr(
                "Conseil de minage : l'appui reçu désigne le système consulté ; le lieu où miner ailleurs"
                " reste inconnu."
            )
            if lang is None
            else lang.tr(
                "Conseil de minage : l'appui reçu désigne le système consulté ; le lieu où miner ailleurs"
                " reste inconnu."
            )
        )
    if advice.issue == "unusable":
        return (
            tr("Conseil de minage : le système où miner n'est pas utilisable dans cette évaluation.")
            if lang is None
            else lang.tr("Conseil de minage : le système où miner n'est pas utilisable dans cette évaluation.")
        )
    if advice.copy_name is None:
        return (
            tr("Conseil de minage : le système où miner n'est pas indiqué dans cette évaluation.")
            if lang is None
            else lang.tr("Conseil de minage : le système où miner n'est pas indiqué dans cette évaluation.")
        )
    return (
        tr("Conseil : miner à {0} · {1}, puis vendre ici")
        if lang is None
        else lang.tr("Conseil : miner à {0} · {1}, puis vendre ici")
    ).format(
        advice.source_name,
        acquisition_distance_text(advice) if lang is None else acquisition_distance_text(advice, lang=lang),
    )


def _sale_outfits(evidence: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The compared outfits with a known hold, pad and permitted mining method."""
    return [
        outfit
        for outfit in evidence.get("mining_ship_options") or ()
        if outfit.get("methods") and outfit.get("pad") in PAD_RANK and (outfit.get("capacity") or 0) > 0
    ]


def _buyers(
    conn: sqlite3.Connection,
    c: dict[str, Any],
    settings: Settings | None,
    rules: GameRules,
    ship_pad: str | None = None,
    now: datetime | None = None,
    *,
    selection: market_selection.Snapshot | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Ordres d'achat des stations du système pour ce qui est présent ici, sauf celles au pad plus petit que
    `ship_pad` (celui de ton vaisseau), comptées à part.

    Toutes les marchandises mesurées ou à hotspot ; puis, en nombre limité, celles des corps posables (si le
    minage planétaire est évalué) et celles seulement compatibles avec les anneaux du système (a priori).
    """
    evidence = c.get("evidence") or {}
    selection = selection if selection is not None else market_selection.load(conn)
    excluded = selection.excluded(c.get("system_address"))
    stations = {
        market_id: {**s, "system_address": c.get("system_address"), "station_name": s.get("station_name")}
        for market_id, s in _fixed_markets(evidence.get("stations") or (), excluded).items()
    }
    if not stations:
        return [], {}
    # l'option retenue par l'évaluation : au sol, son corps compte même sans emplacement annoncé (`_presence`)
    retained = next(
        (
            o
            for o in evidence.get("alternatives") or []
            if o.get("commodity") == c.get("best_commodity") and o.get("method") == c.get("best_method")
        ),
        None,
    )
    presence = _presence(evidence, rules, mining_place(c), retained)
    system_classes = [str(k) for k in evidence.get("system_ring_classes") or []]
    for commodity, facts in presence.items():
        for fact in facts:  # la méthode de chaque relevé, pour dire lequel s'atteint comment (`_presence_text`)
            fact["methods"] = _methods_for(commodity, [fact], rules, system_classes)
    placeholders = ", ".join("?" for _ in stations)
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT market_id, commodity, sell_price, demand, demand_bracket, observed_at, last_confirmed_at, source"
            f" FROM market_observations WHERE is_latest = 1 AND sell_price > 0 AND market_id IN ({placeholders})",
            tuple(stations),
        ).fetchall()
    ]
    required = PAD_RANK.get(settings.required_pad) if settings is not None else None
    floor = PAD_RANK.get(ship_pad or "")
    max_age = settings.market_max_age_hours if settings is not None else None
    skipped = 0
    out: list[dict[str, Any]] = []
    # Use the same dated market and faction evidence as the ranking for this buyer.
    _apply_state_prices(rows, stations, rules, price_means(conn, rules), now, max_age, conn)
    outfits = _sale_outfits(evidence)
    winner = (evidence.get("activity_ships") or {}).get(MINING_ACTIVITY) or {}
    fleet_hidden = 0
    for row in rows:
        facts = presence.get(row["commodity"])
        if not facts:
            continue
        station = stations[int(row["market_id"])]
        now_state = row.get("station_now")
        pad = station.get("max_pad")
        methods = _methods_for(row["commodity"], facts, rules, system_classes)
        confirmed_methods = _methods_for(row["commodity"], facts, rules, system_classes, confirmed_only=True)
        other_ship = None
        pad_ok = None if required is None or pad not in PAD_RANK else PAD_RANK[pad] >= required
        if outfits and pad in PAD_RANK:
            compatible = [
                outfit
                for outfit in outfits
                if PAD_RANK[outfit["pad"]] <= PAD_RANK[pad]
                and (not methods or set(methods).intersection(outfit["methods"]))
            ]
            if not compatible:
                fleet_hidden += 1
                continue
            pad_ok = True
            if winner and all(outfit.get("fingerprint") != winner.get("fingerprint") for outfit in compatible):
                other_ship = {
                    field: compatible[0].get(field) for field in ("name", "model", "ident", "ship_key", "equipment")
                }
        elif floor is not None and pad in PAD_RANK and PAD_RANK[pad] < floor:
            skipped += 1  # tu ne peux pas t'y poser : hors table, compté dans la note
            continue
        seen = confirmed_at(row)
        age_band = (
            quote_age_band(now, seen, settings.market_fresh_hours, settings.market_max_age_hours)
            if now is not None and settings is not None
            else None
        )
        out.append(
            {
                "commodity": row["commodity"],
                "presence": facts,
                "methods": methods,
                "unverified_methods": [m for m in methods if m not in confirmed_methods],
                "station": station.get("station_name"),
                "pad": pad,
                "pad_ok": pad_ok,
                "other_ship": other_ship,
                "dist_ls": station.get("dist_from_star_ls"),
                "station_type": station.get("station_type"),
                "body": body_short(station.get("body_name"), str(c.get("system_name") or "")),
                "station_state": now_state["state"] if now_state else station.get("faction_state"),
                **({"state_conflict_at": now_state["at"]} if now_state and now_state.get("state_conflict") else {}),
                "station_economy": station.get("economy"),
                "station_status": station.get("status"),
                "sell_price": row["sell_price"],
                "direct_price": row.get("direct_price", row["sell_price"]),
                "state_price": row.get("state_price"),
                "price_decay": row.get("price_decay"),
                "sibling_price": row.get("sibling_price"),
                "demand": row["demand"],
                "demand_bracket": row.get("demand_bracket"),
                "observed_at": row["observed_at"],
                # A repeated confirmation refreshes the quote even when its value is unchanged.
                "seen_at": seen,
                "quote_age_hours": age_hours(now, seen) if now is not None and age_band != "unknown" else None,
                "stale": age_band in ("old", "unknown"),
                "age_band": age_band,
                "source": row["source"],
                "tier": _tier(facts),
            }
        )
    out.sort(key=lambda b: (b["tier"], -(b["sell_price"] or 0), b["commodity"], b["station"] or ""))
    hidden = {"pad": skipped, "required_pad": ship_pad} if skipped else {}
    if fleet_hidden:
        hidden["fleet"] = fleet_hidden
    # plafonds par marchandise : tout ce qui est mesuré ou à hotspot, puis quelques corps posables et a priori
    best_price: dict[str, int] = {}
    for buyer in out:
        best_price[buyer["commodity"]] = max(best_price.get(buyer["commodity"], 0), int(buyer["sell_price"] or 0))
    planetary_wanted = "planetary" in (evidence.get("mining_methods") or [])
    kept: set[str] = {str(c.get("best_commodity") or "")}  # la marchandise retenue, quels que soient les plafonds
    kept.update(o["commodity"] for o in outfits if o.get("commodity"))
    for tier, cap in (
        (0, None),
        (1, None),
        (2, MAX_PLANETARY_BUYERS if planetary_wanted else 0),
        (3, MAX_PRIOR_BUYERS),
    ):
        names = sorted({b["commodity"] for b in out if b["tier"] == tier}, key=lambda n: -best_price[n])
        kept.update(names if cap is None else names[:cap])
    return [b for b in out if b["commodity"] in kept], hidden


def quote_age_band(now: datetime, stamp: str | None, fresh_hours: float, old_hours: float) -> str:
    """Classify the last direct market reading using both thresholds from its calculation."""
    age = age_hours(now, stamp) if isinstance(stamp, str) else None
    if age is None or age < 0:
        return "unknown"
    if age > old_hours:
        return "old"
    return "recent" if age <= fresh_hours else "aging"


def quote_stamp(stamp: str | None, lang: Lang) -> str | None:
    """A full localised calendar date with UTC time, including the year of old quotes."""
    if not isinstance(stamp, str):
        return None
    try:
        when = parse_timestamp(stamp).astimezone(UTC)
    except (ValueError, OverflowError):
        return None
    return f"{lang.date(when)} {when:%H:%M} UTC"


def mining_quote_dates(quote: Mapping[str, Any], lang: Lang) -> list[str]:
    """Keep direct, comparison-market and faction-state observations attached to their own dates."""

    def with_source(label: str, observation: Mapping[str, Any]) -> str:
        source = SOURCE_NAMES.get(str(observation.get("source") or ""))
        return lang.tr("{0} ({1})").format(label, lang.tr(source)) if source else label

    stamp = quote_stamp(quote.get("confirmed_at") or quote.get("observed_at"), lang)
    direct = lang.tr(N_("relevé direct du {0}")).format(stamp) if stamp else lang.tr("Date du relevé inconnue")
    dates = [with_source(direct, quote)]
    sibling = quote.get("sibling_price")
    if isinstance(sibling, Mapping) and sibling:
        if not (sibling.get("price_decay") and sibling.get("direct_price") is not None):
            station = sibling.get("station") or lang.tr("station inconnue")
            stamp = quote_stamp(sibling.get("seen_at"), lang)
            origin = (
                lang.tr(N_("relevé de {0} du {1}")).format(station, stamp)
                if stamp
                else f"{station} · {lang.tr('date inconnue')}"
            )
            dates.append(with_source(origin, sibling))
    state = quote.get("state_price")
    if isinstance(state, Mapping) and state:
        stamp = quote_stamp(state.get("state_at"), lang)
        dates.append(lang.tr("État daté du {0}").format(stamp) if stamp else lang.tr("Date de l’état inconnue"))
    return dates


def hold_value(buyer: Mapping[str, Any], capacity: int | None, demand_limits_sale: bool = False) -> float:
    """Estimate revenue from the sellable part of a hold. With unlimited sales use capacity at the offered price.
    When demand limits sales, prefer the evaluated sellable share, then use the demand quantity. Unknown
    capacity falls back to the unit price.
    """
    price = float(buyer.get("sell_price") or 0)
    if not capacity:
        return price
    share = buyer.get("demand_share")
    if share is not None:
        return price * int(capacity) * min(1.0, float(share))
    if not demand_limits_sale:
        return price * int(capacity)
    return price * min(int(buyer.get("demand") or 0), int(capacity))


def buyer_groups(
    buyers: list[dict[str, Any]],
    capacity: int | None = None,
    retained: tuple[Any, Any] | None = None,
    demand_limits_sale: bool = False,
) -> list[dict[str, Any]]:
    """Group sale options by commodity, keeping the retained sale first, then the expected hold value."""
    groups: dict[str, dict[str, Any]] = {}
    for buyer in buyers:
        group = groups.setdefault(
            buyer["commodity"],
            {
                "commodity": buyer["commodity"],
                "presence": buyer["presence"],
                "methods": buyer["methods"],
                "unverified_methods": buyer.get("unverified_methods", []),
                "tier": buyer["tier"],
                "buyers": [],
            },
        )
        group["buyers"].append(buyer)
    for group in groups.values():
        group["buyers"].sort(
            key=lambda b: (
                (b["commodity"], b["station"]) != retained,
                -hold_value(b, capacity, demand_limits_sale),
                -(b["sell_price"] or 0),
                bool(b.get("stale")),
                bool(b.get("sibling_price") or b.get("state_price") or b.get("price_decay")),
                b["quote_age_hours"] if b.get("quote_age_hours") is not None else float("inf"),
                b["station"] or "",
            )
        )
    return sorted(
        groups.values(),
        key=lambda g: (g["tier"], -hold_value(g["buyers"][0], capacity, demand_limits_sale), g["commodity"]),
    )


def station_place(station_type: str | None) -> str | None:
    """« base au sol », « au sol », « mégavaisseau » ; None pour une station orbitale ou un type inconnu."""
    if station_type in SURFACE_SETTLEMENTS:
        return "base au sol"
    if station_type in SURFACE_STATIONS:
        return "au sol"
    if station_type in MEGASHIPS:
        return "mégavaisseau"
    return None


def surface_bodies_missing(stations: list[Mapping[str, Any]]) -> bool:
    """Vrai si une station au sol de ce système n'a pas de corps connu : un dump Spansh le donnerait."""
    return any(
        station_place(s.get("station_type")) in ("base au sol", "au sol") and not s.get("body_name")
        for s in stations
        if not s.get("is_carrier")
    )


def station_tags(
    pad: str | None,
    station_type: str | None = None,
    dist_ls: float | None = None,
    *,
    pad_ok: bool | None = None,
    body: str | None = None,
    lang: Lang | None = None,
) -> str:
    """Ce qui suit le nom d'une station, entre parenthèses : « M, base au sol sur 5 d a, 1 801 sl ».

    Le corps (nom court, sans le système) ne se dit que pour une station au sol, ou de type inconnu : une station
    orbitale se trouve dans la liste de navigation, une base au sol sur sa planète.
    """
    if lang is not None:
        parts = [str(pad or "?") + (" " + lang.tr("trop petit") if pad_ok is False else "")]
        place = None
        if station_type in SURFACE_SETTLEMENTS:
            place = lang.tr("base au sol sur {0}").format(body) if body else lang.tr("base au sol")
        elif station_type in SURFACE_STATIONS:
            place = lang.tr("au sol sur {0}").format(body) if body else lang.tr("au sol")
        elif station_type in MEGASHIPS:
            place = lang.tr("mégavaisseau")
        elif station_type is None and body:
            place = lang.tr("corps : {0}").format(body)
        if place:
            parts.append(place)
        if dist_ls is not None:
            try:
                distance = lang.num(dist_ls)
            except (TypeError, ValueError):
                distance = str(dist_ls)
            parts.append(lang.tr("{0} sl").format(distance))
        return ", ".join(parts)
    parts = [str(pad or "?") + (" trop petit" if pad_ok is False else "")]
    place = station_place(station_type)
    if body and (place in ("base au sol", "au sol") or station_type is None):
        place = f"{place or 'au sol'} sur {body}"
    if place:
        parts.append(place)
    if dist_ls is not None:
        parts.append(f"{_num(dist_ls)} sl")
    return ", ".join(parts)


# --- mise en forme --------------------------------------------------------------------------------------------


def _age(
    now: datetime,
    stamp: str | None,
    *,
    lang: Lang | None = None,
    number_of: Callable[[float], str] | None = None,
    future_unknown: bool = False,
) -> str:
    hours = age_hours(now, stamp)
    if hours is None or (future_unknown and hours < 0):
        return "date inconnue" if lang is None else lang.tr("date inconnue")
    if hours < 1:
        return "il y a moins d'une heure" if lang is None else lang.tr("il y a moins d'une heure")
    if hours < 48:
        return (
            f"il y a {hours:.0f} h"
            if lang is None
            else lang.tr("il y a {0} h").format(lang.num(hours) if number_of is None else number_of(hours))
        )
    return (
        f"il y a {hours / 24:.0f} j"
        if lang is None
        else lang.tr("il y a {0} j").format(lang.num(hours / 24) if number_of is None else number_of(hours / 24))
    )


def _num(value: Any, *, lang: Lang | None = None) -> str:
    """Entier avec séparateur de milliers (espace fine insécable) ; « ? » si inconnu."""
    if value is None:
        return "?"
    try:
        return lang.quantity(value) if lang is not None else f"{int(round(float(value))):,}".replace(",", " ")
    except (TypeError, ValueError):
        return str(value)


def _source(value: str | None) -> str:
    return SOURCE_NAMES.get(value or "", value or "?")


def marked_term(family: str, key: Any, lang: str | None = None, *, short: bool = False, inline: bool = False) -> str:
    """Le terme d'une clé dans un document (`terms.term`), marqué pour que son rendu HTML porte l'infobulle du terme ;
    une clé inconnue ou absente reste un mot nu. `lang` : celle des termes (None : ceux de l'affichage ; une couche qui
    compose un message la passe toujours) ; `short` : sa forme courte, l'infobulle disant alors son nom entier ;
    `inline` : au milieu d'une phrase (`terms.inline`, la minuscule d'un libellé d'Emerit seulement)."""
    word = terms.inline(family, key, lang, short=short) if inline else terms.term(family, key, lang, short=short)
    canon = terms.canonical(family, key)
    if canon is None:
        return word
    code = terms.language(lang) + (SHORT_FLAG if short else "")
    return f"{TERM_OPEN}{family}{TERM_FIELD}{canon}{TERM_FIELD}{code}{TERM_WORD}{word}{TERM_CLOSE}"


def capitalized(fragment: str) -> str:
    """Un fragment de document en tête de phrase : la majuscule sur sa première lettre visible, celle d'un terme marqué
    comprise (« Déstabilisation contre … »), la marque gardée."""
    if fragment.startswith(TERM_OPEN) and TERM_WORD in fragment:
        head, _sep, rest = fragment.partition(TERM_WORD)
        return f"{head}{TERM_WORD}{rest[:1].upper()}{rest[1:]}"
    return fragment[:1].upper() + fragment[1:]


def marked_state(value: Any, lang: str | None = None, *, ui_lang: Lang | None = None) -> str:
    """Un état BGS dans un document (`bgs.state_label`), marqué ; « aucun état » est une phrase d'Emerit, pas un
    terme."""
    if ui_lang is not None and lang is None:
        lang = ui_lang.code
    state = bgs_state(value)
    if state is None or state == "None":
        return state_label(value, lang) if ui_lang is None else state_label(value, lang, ui_lang=ui_lang)
    return marked_term("bgs_state", state, lang)


def marked_states(values: Any, lang: str | None = None, *, ui_lang: Lang | None = None) -> str:
    """Des états BGS dans un document (`bgs.states_label`), chacun marqué."""
    states = [s for s in bgs_states(values) if s != "None"]
    if ui_lang is not None:
        code = lang or ui_lang.code
        return (
            ", ".join(marked_state(s, code, ui_lang=ui_lang) for s in states)
            if states
            else states_label((), code, ui_lang=ui_lang)
        )
    return ", ".join(marked_state(s, lang) for s in states) if states else states_label((), lang)


def economy_family(value: Any) -> str:
    """La famille d'une économie : celle d'une station touchée (endommagée, en réparation, de sauvetage) est rangée à
    part des treize (`station_economy`)."""
    return "station_economy" if terms.canonical("station_economy", value) is not None else "economy"


def economy_term(value: str | None, lang: str | None = None) -> str | None:
    """L'économie d'un système ou d'une station dans les termes d'un client (None : ceux de l'affichage)."""
    if not value:
        return None
    return terms.term(economy_family(value), value, lang)


def security_text(value: str, lang: str | None = None, *, mark: bool = False, ui_lang: Lang | None = None) -> str:
    """« Haute sécurité » (les termes du client français disent déjà « sécurité »), « sécurité Medium » : la sécurité
    d'un système dans une phrase française, jamais un « Low » nu ; `mark` : le terme marqué, pour une fiche."""
    word = terms.term("security", value, lang)
    shown = marked_term("security", value, lang) if mark else word
    if ui_lang is not None:
        return ui_lang.tr(N_("Sécurité : {0}")).format(shown)
    return shown if "securite" in terms.fold(word) else f"sécurité {shown}"


def _security(value: str) -> str:
    return security_text(value, mark=True)


def _res_name(klass: str | None) -> str:
    """Le niveau d'un RES dans une phrase de la fiche, par sa forme courte (« [Danger] », « HAZ ») : le nom entier du
    site est dans l'infobulle."""
    return marked_term("site", klass, short=True) if terms.canonical("site", klass) else str(klass or "?")


def _res(level: str | None) -> str:
    """« RES [Danger] » : un RES de niveau connu, dans une phrase de la fiche."""
    return f"RES {_res_name(level)}"


def _commodity(symbol: str | None, *, short: bool = False) -> str:
    """Une marchandise dans la fiche : le nom du client (`short` : la forme courte d'Emerit), l'autre en infobulle."""
    return marked_term("commodity", symbol, short=short) if symbol else "-"


def activity_name(score: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Le nom d'une activité chiffrée (une ligne de `activity_scores`) dans la fiche : son terme, d'après sa clé, dans
    les termes de l'affichage ; le libellé rangé avec le classement pour une clé que les termes ne connaissent pas."""
    key = score.get("key")
    if terms.canonical("activity", key) is not None:
        return (
            marked_term("activity", key)
            if lang is None
            else marked_term("activity", key, terms_code if terms_code is not None else lang.code)
        )
    return str(score.get("label") or key or "?")


def _effect(effect: str | None) -> str:
    """Un effet Powerplay dans la fiche (« déstabilisation », « Undermining »), « ? » sans effet."""
    return marked_term("effect", effect) if effect else "?"


def _activity(
    c: dict[str, Any], settings: Settings, rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    power, state = c.get("controlling_power"), c.get("powerplay_state")
    if state is None:
        return (
            "inconnue (état Powerplay manquant)" if lang is None else lang.tr(N_("inconnue (état Powerplay manquant)"))
        )
    if power == settings.power:
        # renforcement : le minerai doit être extrait ET vendu ici (règle `reinforcement_same_system`)
        bonus = float(c.get("bonus") or 0.0)
        text = (
            f"{_effect('reinforcement')} de {power}, minerai extrait et vendu ici"
            if lang is None
            else lang.tr(N_("{0} de {1}, minerai extrait et vendu ici")).format(
                marked_term("effect", "reinforcement", code), power
            )
        )
        return text + (
            (
                f", bonus {bonus:+.0%}"
                if lang is None
                else lang.tr(N_(", bonus {0}")).format(lang.pct(bonus, digits=0, signed=True))
            )
            if bonus
            else ""
        )
    if power and state in rules.hostile_states:
        bonus = float(c.get("bonus") or 0.0)
        text = (
            f"{capitalized(_effect('undermining'))} contre {power}"
            if lang is None
            else lang.tr(N_("{0} contre {1}")).format(marked_term("effect", "undermining", code), power)
        ) + (
            (
                f", bonus +{bonus:.0%}"
                if lang is None
                else lang.tr(N_(", bonus {0}")).format(lang.pct(bonus, digits=0, signed=True))
            )
            if bonus
            else ""
        )
        vulnerability = float(c.get("vulnerability") or 1.0)
        if vulnerability != 1.0:
            text += (
                f", vulnérable à la vente de minerai ×{vulnerability:g}".replace(".", ",")
                if lang is None
                else lang.tr(N_(", vulnérable à la vente de minerai ×{0}")).format(
                    f"{vulnerability:g}".replace(".", "," if lang.source else ".")
                )
            )
        if c.get("focused"):
            # trois cibles par jour : ne rien dire quand ce n'est pas coché, c'est le cas courant
            text += (
                " (⌖ cible Powerplay de ta puissance aujourd'hui, relevée par toi)"
                if lang is None
                else lang.tr(N_(" (⌖ cible Powerplay de ta puissance aujourd'hui, relevée par toi)"))
            )
        return text
    if state == "Unoccupied" and c.get("pp_activity") != "acquisition":
        # inoccupé, mais ta puissance n'y figure pas : elle ne peut pas l'acquérir (`Powers` du système, D195) ; l'état
        # est un terme du jeu, marqué où le document le compose
        unoccupied = (
            marked_term("pp_state", "Unoccupied", inline=True)
            if lang is None
            else marked_term("pp_state", "Unoccupied", code, inline=True)
        )
        return (
            f"aucun : {unoccupied}, ta puissance n'est pas de celles qui peuvent l'acquérir"
            if lang is None
            else lang.tr(N_("aucun : {0}, ta puissance n'est pas de celles qui peuvent l'acquérir")).format(unoccupied)
        )
    if state == "Unoccupied":
        # le minerai d'ici ne paie rien ; celui d'un appui de ta puissance, vendu ici, paie (loi mesurée le 02/10/2026)
        advice = acquisition_mining_advice(c)
        if advice is not None and advice.copy_name is not None:
            return (
                tr("{0} ; minerai à extraire à {1} ({2}, {3}) et à vendre ici, le minerai d'ici ne paie rien")
                if lang is None
                else lang.tr(
                    N_("{0} ; minerai à extraire à {1} ({2}, {3}) et à vendre ici, le minerai d'ici ne paie rien")
                )
            ).format(
                capitalized(_effect("acquisition")) if lang is None else marked_term("effect", "acquisition", code),
                advice.source_name,
                marked_term("pp_state", advice.source_state)
                if lang is None
                else marked_term("pp_state", advice.source_state, code),
                acquisition_distance_text(advice) if lang is None else acquisition_distance_text(advice, lang=lang),
            )
        text = (
            tr("{0} ; minage sans appui chiffrable : le minerai d'ici ne paie rien")
            if lang is None
            else lang.tr(N_("{0} ; minage sans appui chiffrable : le minerai d'ici ne paie rien"))
        ).format(capitalized(_effect("acquisition")) if lang is None else marked_term("effect", "acquisition", code))
        # An unusable source does not establish why no support was selected.
        return text + (
            (
                ". " + acquisition_advice_text(advice)
                if lang is None
                else lang.tr(N_(". {0}")).format(acquisition_advice_text(advice, lang=lang))
            )
            if advice is not None
            else ""
        )
    return "inconnue" if lang is None else lang.tr(N_("inconnue"))


def _ly(value: Any) -> str:
    return f"{float(value or 0):.1f}".replace(".", ",")


def _class_label(klass: str | None) -> str:
    return marked_term("ring_class", klass) if klass else "classe inconnue"


def _body_class(klass: str | None) -> str:
    return marked_term("body_class", klass) if klass else "classe inconnue"


def _short(name: str | None, system_name: str) -> str:
    return body_short(name, system_name) or str(name or "?")


def _mining_day(stamp: str | None, lang: Lang) -> str:
    """Format the same received ISO day/month without changing shared date owners."""
    if not stamp:
        return "?"
    try:
        return lang.day_month(parse_timestamp(stamp))
    except ValueError:
        return "?"


def _mining_source(value: str | None, lang: Lang) -> str:
    """Translate owned source labels, preserving an unknown source verbatim."""
    return lang.tr(SOURCE_NAMES[value]) if value in SOURCE_NAMES else value or "?"


def _mining_res_name(klass: str | None, terms_code: str) -> str:
    """Mark the same known short RES key under an explicit client, otherwise retain its raw value."""
    return marked_term("site", klass, terms_code, short=True) if terms.canonical("site", klass) else str(klass or "?")


def _site_res_text(site: dict[str, Any] | None, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    if site is None:
        return "-"
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    res = (
        (_res(site["res_class"]) if terms.canonical("site", site.get("res_class")) else "site sans RES connu")
        if lang is None
        else (
            f"RES {_mining_res_name(site['res_class'], code)}"
            if terms.canonical("site", site.get("res_class"))
            else lang.tr("site sans RES connu")
        )
    )
    if site.get("no_res"):
        res = "sans RES (ta note)" if lang is None else lang.tr("sans RES (ta note)")
    proofs: list[str] = []
    for source in site.get("sources") or []:
        if source.get("kind") == "drop":
            proofs.append(
                f"drop du {fmt_day(source.get('at'))}"
                if lang is None
                else lang.tr("drop du {0}").format(_mining_day(source.get("at"), lang))
            )
        elif source.get("kind") == "note":
            level = source.get("res_class")
            what = (
                (_res(level) if level else "aucun RES")
                if lang is None
                else (f"RES {_mining_res_name(level, code)}" if level else lang.tr("aucun RES"))
            )
            proofs.append(
                f"{what} noté par toi le {fmt_day(source.get('at'))}"
                if lang is None
                else lang.tr("{0} noté par toi le {1}").format(what, _mining_day(source.get("at"), lang))
            )
        else:
            details = [
                (_commodity(source["material"]) if lang is None else marked_term("commodity", source["material"], code))
                if source.get("material")
                else None,
                (
                    _res_name(source.get("res_level"))
                    if lang is None
                    else _mining_res_name(source.get("res_level"), code)
                )
                if source.get("res_level")
                else None,
            ]
            detail = ", ".join(str(v) for v in details if v)
            proofs.append(
                f"liste {source.get('source')}" + (f" ({detail})" if detail else "")
                if lang is None
                else lang.tr("liste {0}").format(source.get("source")) + (f" ({detail})" if detail else "")
            )
    return res + (
        (" ; " + " ; ".join(proofs) if proofs else "")
        if lang is None
        else (lang.tr(" ; ") + lang.tr(" ; ").join(proofs) if proofs else "")
    )


def _hotspot_text(signals: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    ordered = sorted(signals.items(), key=lambda kv: (-int(kv[1]), kv[0]))
    return ", ".join(
        f"{_commodity(k)} ×{v}"
        if lang is None
        else f"{marked_term('commodity', k, terms_code if terms_code is not None else lang.code)} ×{v}"
        for k, v in ordered
    )


def waiting_text(expected: float, *, lang: Lang | None = None) -> str:
    """« environ 31 000 mérites attendus, pas encore reçus » : des mérites que la règle prévoit, que le jeu n'a pas
    encore écrits (décision 16)."""
    if expected >= 0.5:
        if lang is not None:
            count = round(expected) if isfinite(expected) else 2
            return lang.ntr(
                *Nn_("environ {0} mérite attendu, pas encore reçu", "environ {0} mérites attendus, pas encore reçus"),
                count,
            ).format(fmt_merits(expected, lang=lang))
        return f"environ {fmt_merits(expected)} mérites attendus, pas encore reçus"
    return "mérites attendus, pas encore reçus" if lang is None else lang.tr(N_("mérites attendus, pas encore reçus"))


# Marge du contrôle d'une vente : dans ±15 % des mérites attendus, la vente est conforme. Les mérites attendus portent
# toute la loi (pénalités du système, cible du jour relevée, avantage d'escadron) et tombent au mérite près quand les
# tonnes payées sont bien comptées ; la marge couvre ce qui ne l'est pas (tonnes rendues après soute pleine, compte
# approché) et un rendement mesuré sur peu de ventes. Elle sépare sans ambiguïté la cible du jour non relevée (+22 %).
SALE_CONTROL_MARGIN = 0.15
GAP_FOCUS, GAP_ABOVE, GAP_BELOW = "focus", "above", "below"


def sale_gap(row: Mapping[str, Any]) -> tuple[float, str | None] | None:
    """Compare a paid mineral sale with its expected award, including known system and squadron modifiers. Identify
    a possible unrecorded daily focus only when its prediction is closer and inside the tolerance. Otherwise
    classify unexplained differences outside the margin.
    """
    merits, expected = row.get("merits"), row.get("expected_merits")
    if merits is None or not expected:
        return None
    deviation = float(merits) / float(expected) - 1.0
    focused = row.get("expected_focused")
    if focused and float(merits) > float(expected) and float(focused) > float(expected):
        nearer = float(merits) ** 2 > float(expected) * float(focused)  # au-delà du milieu (géométrique) des deux
        if nearer and abs(float(merits) / float(focused) - 1.0) <= SALE_CONTROL_MARGIN:
            return deviation, GAP_FOCUS
    if abs(deviation) <= SALE_CONTROL_MARGIN:
        return deviation, None
    return deviation, GAP_ABOVE if deviation > 0 else GAP_BELOW


SALE_DONATION_OVERLAP = N_("Don de crédits au même moment, gain de la vente non identifié")
SALE_PAYMENT_PENDING = N_("Gain reçu, attribution en cours")


def sale_control(row: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Describe a historical sale using its persisted expectations and optional captured context."""
    word = (lambda text: text) if lang is None else lang.tr
    tons = int(row.get("tons") or 0)
    quay = int(row.get("quay_tons") or 0)
    backlog = int(row.get("backlog_tons") or 0)
    where = ""
    if tons and quay + backlog >= tons:
        where = word(
            N_("sorti de la raffinerie à quai") if quay >= backlog else N_("rendu par la raffinerie après soute pleine")
        )
    elif row.get("from_carrier"):
        where = word(N_("repris du porte-vaisseaux"))
    elif row.get("mined_here") is not None and not row["mined_here"]:
        where = word(N_("extrait ailleurs"))
    elif row.get("pp_activity") == "acquisition" and row.get("mined_here"):
        effect = (
            "acquisition"
            if lang is None
            else marked_term("effect", "acquisition", terms_code or lang.code, inline=True)
        )
        where = word(N_("extrait ici en {0}")).format(effect)

    # The saved rule and the observed award are independent. Older rows can lack either.
    expects, merits = row.get("rule_expects"), row.get("merits")
    if row.get("payment_pending"):
        return word(SALE_PAYMENT_PENDING)
    if expects == 0 or merits is None:
        if expects == 0:
            verdict = word(N_("règle infirmée") if merits else N_("aucun mérite attendu"))
            if row.get("donation_overlap") and merits is None:
                verdict += " · " + word(SALE_DONATION_OVERLAP)
        elif expects == 1 or row.get("expected_merits"):
            expected = float(row.get("expected_merits") or 0.0)
            verdict = waiting_text(expected) if lang is None else waiting_text(expected, lang=lang)
        else:
            verdict = word(N_("aucun gain retrouvé pour cette vente"))
        return f"{where}, {verdict}" if where else verdict
    gap = sale_gap(row)
    if gap is None:
        return where or "-"
    deviation, cause = gap
    text = word(N_("{0} vs attendu")).format(
        f"{deviation:+.0%}" if lang is None else lang.pct(deviation, digits=0, signed=True)
    )
    if cause == GAP_FOCUS:
        text += " " + word(N_("(⌖ cible Powerplay de ta puissance non relevée ce jour-là ?)"))
    elif cause == GAP_ABOVE:
        text += " " + word(
            N_("(plus qu'attendu : avantage d'escadron non déclaré, ou pénalités du système plus douces ?)")
        )
    elif cause == GAP_BELOW:
        text += " " + word(N_("(moins qu'attendu : pénalités du système non relevées, ou plus fortes ?)"))
    refinery_parts = []
    if quay:
        refinery_parts.append(word(N_("{0} t sorties à quai")).format(quay if lang is None else lang.quantity(quay)))
    if backlog:
        refinery_parts.append(
            word(N_("≈ {0} t rendues après soute pleine")).format(backlog if lang is None else lang.quantity(backlog))
        )
    if refinery_parts:
        text += ", " + word(N_(" et ")).join(refinery_parts)
    if row.get("from_carrier"):
        return f"{where}, {text}"
    return text


def _res_proofs(proofs: list[dict[str, Any]], *, lang: Lang | None = None, terms_code: str | None = None) -> list[str]:
    """Preuves de RES, condensées : signaux FSS cumulés en une clause, puis listes et drops."""
    out: list[str] = []
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    signals = [p for p in proofs if p.get("kind") == "signal"]
    if signals:
        signals.sort(key=lambda p: RES_ORDER.index(p["class"]) if p.get("class") in RES_ORDER else 9)
        counts = ", ".join(
            f"{_res_name(p.get('class'))} ×{p.get('sightings')}"
            if lang is None
            else f"{_mining_res_name(p.get('class'), code)} ×{p.get('sightings')}"
            for p in signals
        )
        latest = max(signals, key=lambda p: p.get("seen_at") or "")
        out.append(
            f"signaux FSS cumulés {counts}"
            f" (dernier le {fmt_day(latest.get('seen_at'))}, {_source(latest.get('source'))})"
            if lang is None
            else lang.tr("signaux FSS cumulés {0} (dernier le {1}, {2})").format(
                counts, _mining_day(latest.get("seen_at"), lang), _mining_source(latest.get("source"), lang)
            )
        )
    for proof in proofs:
        kind = proof.get("kind")
        if kind == "catalog":
            details = [
                proof.get("ring"),
                (_commodity(proof["material"]) if lang is None else marked_term("commodity", proof["material"], code))
                if proof.get("material")
                else None,
                (_res_name(proof.get("res_level")) if lang is None else _mining_res_name(proof.get("res_level"), code))
                if proof.get("res_level")
                else None,
            ]
            detail = ", ".join(str(v) for v in details if v)
            out.append(
                f"liste {proof.get('source')} : {detail or 'sans détail'}"
                if lang is None
                else lang.tr("liste {0} : {1}").format(proof.get("source"), detail or lang.tr("sans détail"))
            )
        elif kind == "note":
            level = proof.get("res_class")
            what = (
                (_res(level) if level and level != "none" else "aucun RES")
                if lang is None
                else (f"RES {_mining_res_name(level, code)}" if level and level != "none" else lang.tr("aucun RES"))
            )
            out.append(
                f"{what} sur {proof.get('ring') or '?'}, noté par toi le {fmt_day(proof.get('at'))}"
                if lang is None
                else lang.tr("{0} sur {1}, noté par toi le {2}").format(
                    what, proof.get("ring") or "?", _mining_day(proof.get("at"), lang)
                )
            )
        elif kind == "drop":
            state = (
                ("valide" if proof.get("valid") else f"ancien ({proof.get('age_days')} j)")
                if lang is None
                else (
                    lang.tr("valide")
                    if proof.get("valid")
                    else lang.tr("ancien (âge inconnu)")
                    if proof.get("age_days") is None
                    else lang.tr("ancien ({0} j)").format(proof.get("age_days"))
                )
            )
            body = proof.get("body_name") or ("anneau inconnu" if lang is None else lang.tr("anneau inconnu"))
            out.append(
                f"drop vérifié le {fmt_day(proof.get('at'))} sur {body}, {_res(proof.get('res_class'))}, {state}"
                if lang is None
                else lang.tr("drop vérifié le {0} sur {1}, {2}, {3}").format(
                    _mining_day(proof.get("at"), lang),
                    body,
                    f"RES {_mining_res_name(proof.get('res_class'), code)}",
                    state,
                )
            )
    return out


def carrier_moot_text(
    c: dict[str, Any],
    rules: GameRules,
    *,
    mark: bool = False,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Pourquoi la vérification du porte-vaisseaux de forteresse est sans objet ici, dans l'ordre des règles de
    l'évaluation (`candidates._carrier_moot`) : la phrase dit la règle appliquée (décision 19), jamais « hors
    Stronghold » d'un Stronghold de ta puissance. Là où elle se lit, le porte-vaisseaux est déjà nommé (le fait de la
    fiche, la colonne des Destinations) : elle ne le renomme pas (D222)."""
    state = c.get("powerplay_state")
    if lang is not None:
        if state is None:
            return lang.tr(N_("sans objet tant que l'état Powerplay du système est inconnu"))
        if rules.carrier_only_in_stronghold and state != "Stronghold":
            stronghold = (
                marked_term("pp_state", "Stronghold", terms_code)
                if mark
                else terms.term("pp_state", "Stronghold", terms_code)
            )
            return lang.tr(N_("sans objet hors {0} (aucun ne s'y déploie)")).format(stronghold)
        if c.get("pp_activity") in ("reinforcement", "acquisition"):
            return lang.tr(N_("sans objet ici : il n'annule que la {0} de tes ennemis, pas ton {1} ni ton {2}")).format(
                terms.inline("effect", "undermining", terms_code),
                terms.inline("effect", "reinforcement", terms_code),
                terms.inline("effect", "acquisition", terms_code),
            )
        return lang.tr(N_("sans objet ici"))
    if state is None:
        return "sans objet tant que l'état Powerplay du système est inconnu"
    if rules.carrier_only_in_stronghold and state != "Stronghold":
        stronghold = marked_term("pp_state", "Stronghold") if mark else terms.term("pp_state", "Stronghold")
        return f"sans objet hors {stronghold} (aucun ne s'y déploie)"
    if c.get("pp_activity") in ("reinforcement", "acquisition"):
        return (
            "sans objet ici : il n'annule que la déstabilisation de tes ennemis, pas ton"
            " renforcement ni ton acquisition"
        )
    return "sans objet ici"


def _carrier_text(
    c: dict[str, Any],
    evidence: dict[str, Any],
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    carrier = evidence.get("carrier") or {}
    check = (evidence.get("verification") or {}).get("carrier") or carrier.get("verification")
    status = c.get("carrier_status")
    if status == "présent":
        where = carrier.get("station") or ("signal FSS" if lang is None else lang.tr(N_("signal FSS")))
        when = fmt_day(carrier.get("seen_at") or carrier.get("signal_seen_at"))
        # la phrase suit l'évaluation (I2, I3) : la fiche ne dit jamais « écarté » d'un système qu'elle recommande
        return (
            f"présent ({where}, vu le {when}) : {carrier_effect(c, evidence, rules)}"
            if lang is None
            else lang.tr(N_("présent ({0}, vu le {1}) : {2}")).format(
                where, when, carrier_effect(c, evidence, rules, ui_lang=lang, terms_code=code)
            )
        )
    if status == "sans objet":
        text = (
            carrier_moot_text(c, rules, mark=True)
            if lang is None
            else carrier_moot_text(c, rules, mark=True, lang=lang, terms_code=code)
        )
        if check:
            # ta vérification reste dite : elle vaudra si l'effet ici change (un honk n'est jamais perdu)
            text += (
                f" ; absent à ton honk du {fmt_day(check['verified_at'])} (cycle {check['cycle_id']})"
                if lang is None
                else lang.tr(N_(" ; absent à ton honk du {0} (cycle {1})")).format(
                    fmt_day(check["verified_at"]), check["cycle_id"]
                )
            )
        return text
    if status == "absent" and check:
        return (
            (
                f"absent, vérifié par toi (honk le {fmt_day(check['verified_at'])},"
                f" {check['dwell_s'] // 60} min sur place, cycle {check['cycle_id']})"
            )
            if lang is None
            else lang.tr(N_("absent, vérifié par toi (honk le {0}, {1} min sur place, cycle {2})")).format(
                fmt_day(check["verified_at"]), check["dwell_s"] // 60, check["cycle_id"]
            )
        )
    if status == "absent":
        return "absent" if lang is None else lang.tr(N_("absent"))
    if check:
        return (
            (
                f"inconnu ; ta dernière vérification date du cycle {check['cycle_id']}"
                f" (honk le {fmt_day(check['verified_at'])}), à refaire"
            )
            if lang is None
            else lang.tr(N_("inconnu ; ta dernière vérification date du cycle {0} (honk le {1}), à refaire")).format(
                check["cycle_id"], fmt_day(check["verified_at"])
            )
        )
    return (
        "inconnu, aucune vérification sur place"
        if lang is None
        else lang.tr(N_("inconnu, aucune vérification sur place"))
    )


def _option_tags(
    option: Mapping[str, Any], station: Mapping[str, Any] | None, system_name: str, *, lang: Lang | None = None
) -> str:
    """Pad, type au sol, corps et distance de la station d'une option, d'après la fiche de cette station."""
    station = station or {}
    if lang is not None:
        return station_tags(
            option.get("pad"),
            station.get("station_type"),
            option.get("dist_ls"),
            body=body_short(station.get("body_name"), system_name),
            lang=lang,
        )
    return station_tags(
        option.get("pad"),
        station.get("station_type"),
        option.get("dist_ls"),
        body=body_short(station.get("body_name"), system_name),
    )


def _option_line(
    option: dict[str, Any],
    now: datetime,
    system_name: str,
    station: Mapping[str, Any] | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    usable = "" if option.get("usable") else " (hors critères)" if lang is None else lang.tr(" (hors critères)")
    goal = " *" if option.get("community_goal") else ""
    site = (
        (
            f", sur {_short(option['site'], system_name)}"
            if lang is None
            else lang.tr(", sur {0}").format(_short(option["site"], system_name))
        )
        if option.get("site")
        else ""
    )
    extra = ""
    prospect = option.get("prospect")
    if prospect:
        hits, count = prospect.get("hits"), prospect.get("asteroids")
        valid_counts = type(hits) is int and type(count) is int and 0 < hits <= count
        plural = ntr if lang is None else lang.ntr
        if valid_counts and prospect.get("method") == "core":
            extra += plural(
                *Nn_(", cœurs relevés : {0}/{1} prospection", ", cœurs relevés : {0}/{1} prospections"), count
            ).format(hits, count)
        elif valid_counts and prospect.get("method") != "core":
            mean, share = prospect.get("mean"), prospect.get("share")
            if _finite_number(mean) and 0 < mean <= 100 and _finite_number(share) and 0 < share <= 1:
                extra += plural(
                    *Nn_(
                        ", présent dans {0}/{1} prospection ; proportion moyenne relevée {2}",
                        ", présent dans {0}/{1} prospections ; proportion moyenne relevée {2}",
                    ),
                    count,
                ).format(hits, count, _prospect_percent(mean, lang))
    if option.get("hotspot"):
        extra += ", hotspot" if lang is None else lang.tr(", hotspot")
    method = METHOD_LABELS.get(option.get("method") or "", option.get("method") or "?")
    if lang is not None:
        code = terms_code if terms_code is not None else lang.code
        return lang.tr("{0} {1}{2}, {3} ({4}), {5}{6} ; {7}{8}{9}").format(
            marked_term("commodity", option["commodity"], code),
            _price_text(option, now, lang=lang, terms_code=code),
            goal,
            option.get("station") or lang.tr("station inconnue"),
            _option_tags(option, station, system_name, lang=lang),
            _age(now, option.get("confirmed_at") or option.get("observed_at"), lang=lang, future_unknown=True),
            usable,
            lang.tr(method),
            site,
            extra,
        )
    return N_("{0} {1}{2}, {3} ({4}), {5}{6} ; {7}{8}{9}").format(
        _commodity(option["commodity"]),
        _price_text(option, now),
        goal,
        option.get("station"),
        _option_tags(option, station, system_name),
        _age(now, option.get("confirmed_at") or option.get("observed_at"), future_unknown=True),
        usable,
        method,
        site,
        extra,
    )


GROUND_REFINED_WORDS = N_("{0} t raffinées au Rhino sur {1}")
GROUND_NOTED_WORDS = N_("minerai noté sur {0}")
GROUND_OBSERVED_WORDS = N_("au sol : {0}")
GROUND_LOCATIONS_WORDS = Nn_("{0} emplacement", "{0} emplacements")
GROUND_LOCATIONS_UNKNOWN_WORDS = N_("emplacements à confirmer")
GROUND_POSSIBLE_WORDS = N_("possible au sol sur {0} ({1}, {2})")
GROUND_CLASSES_WORDS = N_("corps posables {0}")


def _ground_text(
    fact: Mapping[str, Any], system_name: str, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """Keep independent observed bodies visible; class compatibility alone remains a possibility."""
    seen = fact.get("seen") or []
    parts = [
        (
            tr(GROUND_REFINED_WORDS).format(b["tons"], _short(b.get("name"), system_name))
            if lang is None
            else lang.tr(GROUND_REFINED_WORDS).format(lang.num(b["tons"]), _short(b.get("name"), system_name))
        )
        for b in seen
    ]
    refined_names = {b.get("name") for b in seen}
    noted_names = {b.get("name") for b in fact.get("noted") or []}
    parts.extend(
        (tr(GROUND_NOTED_WORDS) if lang is None else lang.tr(GROUND_NOTED_WORDS)).format(
            _short(b.get("name"), system_name)
        )
        for b in fact.get("noted") or []
        if b.get("name") not in refined_names
    )
    site = fact.get("site")
    if site and site.get("name") not in refined_names | noted_names:
        locations = site.get("locations")
        where = (
            (
                ntr(*GROUND_LOCATIONS_WORDS, locations).format(locations)
                if lang is None
                else lang.ntr(*GROUND_LOCATIONS_WORDS, locations).format(lang.num(locations))
            )
            if locations is not None
            else tr(GROUND_LOCATIONS_UNKNOWN_WORDS)
            if lang is None
            else lang.tr(GROUND_LOCATIONS_UNKNOWN_WORDS)
        )
        body = _short(site.get("name"), system_name)
        if site.get("noted"):
            parts.append((tr(GROUND_NOTED_WORDS) if lang is None else lang.tr(GROUND_NOTED_WORDS)).format(body))
        else:
            parts.append(
                tr(GROUND_POSSIBLE_WORDS).format(body, _body_class(site.get("class")), where)
                if lang is None
                else lang.tr(GROUND_POSSIBLE_WORDS).format(
                    body,
                    marked_term("body_class", site.get("class"), terms_code if terms_code is not None else lang.code),
                    where,
                )
            )
    if parts:
        return (
            (tr(GROUND_OBSERVED_WORDS) if lang is None else lang.tr(GROUND_OBSERVED_WORDS)).format(", ".join(parts))
            if seen or noted_names
            else ", ".join(parts)
        )
    return (
        tr(GROUND_CLASSES_WORDS).format(", ".join(_body_class(k) for k in fact.get("classes") or []))
        if lang is None
        else lang.tr(GROUND_CLASSES_WORDS).format(
            ", ".join(
                marked_term("body_class", k, terms_code if terms_code is not None else lang.code)
                for k in fact.get("classes") or []
            )
        )
    )


def _presence_text(
    facts: list[dict[str, Any]],
    system_name: str,
    enabled: frozenset[str] = frozenset(),
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Les relevés d'une marchandise ; la méthode de l'un d'eux quand elle est plus étroite que celle des autres :
    « hotspot B 5 ×2 (cœur) ; a priori (métallique) ~10% » dit que le laser vise l'anneau métallique, pas B 5. Quand la
    fiche connaît tes méthodes (`enabled`), seules elles comptent, et un relevé qu'aucune n'atteint le dit :
    « hotspot 1 B Ring (cœur, méthode non activée) »."""

    def yours(methods: Sequence[str]) -> list[str]:
        return [m for m in methods if m in enabled] if enabled else list(methods)

    translate = tr if lang is None else lang.tr
    plural = ntr if lang is None else lang.ntr
    reach = {m for f in facts if f.get("kind") != "planetary" for m in yours(f.get("methods") or ())}
    parts: list[str] = []
    for fact in facts:
        kind = fact.get("kind")
        ring = _short(fact.get("ring"), system_name)
        texts: list[str] = []
        if kind == "measured":
            if fact.get("cores"):
                texts.append(
                    plural(
                        *Nn_(
                            "cœurs relevés : {0}/{1} prospection sur {2}",
                            "cœurs relevés : {0}/{1} prospections sur {2}",
                        ),
                        fact["asteroids"],
                    ).format(fact["cores"], fact["asteroids"], ring)
                )
            if fact.get("hits"):
                mean = (
                    translate(N_(" ; proportion moyenne relevée {0}")).format(_prospect_percent(fact["mean"], lang))
                    if fact.get("mean") is not None
                    else ""
                )
                texts.append(
                    plural(
                        *Nn_(
                            "présent dans {0}/{1} prospection{2}, sur {3}",
                            "présent dans {0}/{1} prospections{2}, sur {3}",
                        ),
                        fact["asteroids"],
                    ).format(fact["hits"], fact["asteroids"], mean, ring)
                )
        elif kind == "hotspot":
            texts.append(
                (f"hotspot {ring}" if lang is None else lang.tr("hotspot {0}").format(ring))
                + (
                    (f" ×{fact['count']}" if lang is None else lang.tr(" ×{0}").format(lang.num(fact["count"])))
                    if int(fact.get("count") or 1) > 1
                    else ""
                )
            )
        elif kind == "planetary":
            texts.append(
                _ground_text(fact, system_name)
                if lang is None
                else _ground_text(fact, system_name, lang=lang, terms_code=terms_code)
            )
        else:
            classes = ", ".join(
                _class_label(k)
                if lang is None
                else marked_term("ring_class", k, terms_code if terms_code is not None else lang.code)
                for k in fact.get("classes") or []
            )
            prior = fact.get("prior") if not enabled or "laser" in enabled else None
            texts.append(
                (f"a priori ({classes})" if lang is None else lang.tr("a priori ({0})").format(classes))
                + (
                    (
                        f" ~{prior:.0%}"
                        if lang is None
                        else lang.tr(" ~{0}").format(_selling_percent(float(prior) * 100, lang))
                    )
                    if prior and prior >= 0.005
                    else ""
                )
            )
        own = fact.get("methods")
        if texts and kind != "planetary" and fact.get("method_unknown"):
            texts[-1] += " (méthode à confirmer)" if lang is None else lang.tr(" (méthode à confirmer)")
        elif texts and kind != "planetary" and own is not None:
            mine = yours(own)
            if own and not mine:
                inactive = "méthode non activée" if len(own) == 1 else "méthodes non activées"
                texts[-1] += (
                    f" ({_methods_text(list(own))}, {inactive})"
                    if lang is None
                    else lang.tr(" ({0}, {1})").format(
                        _methods_text(list(own), lang=lang),
                        (lang.tr("méthode non activée") if len(own) == 1 else lang.tr("méthodes non activées")),
                    )
                )
            elif set(mine) < reach:
                texts[-1] += (
                    f" ({_methods_text(mine)})"
                    if lang is None
                    else lang.tr(" ({0})").format(_methods_text(mine, lang=lang))
                )
        parts.extend(texts)
    return (" ; " if lang is None else lang.tr(" ; ")).join(parts)


def _finite_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _prospect_percent(value: float, lang: Lang | None = None) -> str:
    """Format a received proportion without displaying a positive value as zero."""
    language = lang or i18n.interface()
    if 0 < value < 0.1:
        return language.tr(N_("< 0,1 %"))
    digits = 1 if 0 < value < 1 else 0
    return language.tr(N_("{0} %")).format(language.decimal(float(value), digits=digits))


def _selling_percent(value: float, lang: Lang) -> str:
    """Format an already received percentage with the original zero-digit precision."""
    return lang.tr("{0} %").format(lang.decimal(float(value), digits=0))


def quote_mark(quote: Mapping[str, Any]) -> str:
    """Distinguish a price inferred from another market or a measured state/age adjustment."""
    if quote.get("sibling_price"):
        return "≈"
    return "~" if quote.get("state_price") or quote.get("price_decay") else ""


def _price_text(
    item: Mapping[str, Any],
    now: datetime | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Display an observed price or a state-adjusted or comparable-station estimate, with the local observation and
    the source of the estimate.
    """
    sibling = item.get("sibling_price")
    if sibling:
        if sibling.get("price_decay") and sibling.get("direct_price") is not None:
            ui = lang or i18n.lang("fr")
            return ui.tr(
                N_("≈ {0} cr/t selon l’âge du relevé de {1} ({2} cr/t · {3}). Dernier prix ici : {4} cr/t.")
            ).format(
                ui.quantity(item.get("sell_price")),
                sibling.get("station") or ui.tr("station inconnue"),
                ui.quantity(sibling["direct_price"]),
                quote_stamp(sibling.get("seen_at"), ui) or ui.tr("date inconnue"),
                ui.quantity(sibling.get("seen_price")),
            )
        when = (
            (
                f", relevé {_age(now, sibling.get('seen_at'), future_unknown=True)}"
                if lang is None
                else lang.tr(", relevé {0}").format(_age(now, sibling.get("seen_at"), lang=lang, future_unknown=True))
            )
            if now is not None
            else ""
        )
        who = sibling.get("station") or ("une station sœur" if lang is None else lang.tr("une station sœur"))
        if int(sibling.get("seen_price") or 0) == int(item.get("sell_price") or 0):
            return (
                f"{_num(item.get('sell_price'))} cr/t (même prix à {who}{when})"
                if lang is None
                else lang.tr("{0} cr/t (même prix à {1}{2})").format(lang.quantity(item.get("sell_price")), who, when)
            )
        if lang is not None:
            return lang.tr("≈ {0} cr/t d'après {1}{2} ({3} relevés ici)").format(
                lang.quantity(item.get("sell_price")), who, when, lang.quantity(sibling.get("seen_price"))
            )
        return (
            f"≈ {_num(item.get('sell_price'))} cr/t d'après {who}{when} ({_num(sibling.get('seen_price'))} relevés ici)"
        )
    info = item.get("state_price") or item.get("price_decay")
    if not info:
        return (
            f"{_num(item.get('sell_price'))} cr/t"
            if lang is None
            else lang.tr("{0} cr/t").format(lang.quantity(item.get("sell_price")))
        )
    if not info.get("state"):
        ui = lang or i18n.lang("fr")
        percent = float(info["share"]) * 100
        share = ui.tr("{0} %").format(ui.decimal(percent, digits=0 if percent.is_integer() else 1))
        if info.get("age_hours") is None:
            return ui.tr("~{0} cr/t ({1} relevés, âge du relevé inconnu ; part retenue {2})").format(
                ui.quantity(item.get("sell_price")),
                ui.quantity(info.get("seen_price")),
                share,
            )
        days = float(info.get("age_hours") or 0) / 24.0
        when = f"{days:.0f} j" if days >= 1 else f"{float(info.get('age_hours') or 0):.0f} h"
        if lang is not None:
            when = (
                lang.tr("{0} j").format(lang.num(days))
                if days >= 1
                else lang.tr("{0} h").format(lang.num(float(info.get("age_hours") or 0)))
            )
            return lang.tr("~{0} cr/t ({1} relevés il y a {2}, prix dopé usé à {3})").format(
                lang.quantity(item.get("sell_price")),
                lang.quantity(info.get("seen_price")),
                when,
                share,
            )
        return (
            f"~{_num(item.get('sell_price'))} cr/t ({_num(info.get('seen_price'))} relevés il y a {when},"
            f" prix dopé usé à {float(info['share']):.0%})"
        )
    ui = lang or i18n.lang("fr")
    state = info["state"]
    observed = (
        ui.tr(N_("aucun état qui monte les prix")) if state == "None" else marked_state(state, terms_code, ui_lang=lang)
    )
    if info.get("combined"):
        observed = marked_states(info["states"], terms_code, ui_lang=lang)
    if owner := info.get("faction"):
        observed = ui.tr(N_("{0} · {1}")).format(owner, observed)
    words = (
        N_("≈ {0} cr/t si ces états persistent ensemble ({1}) · {2} cr/t relevés")
        if info.get("combined")
        else N_("≈ {0} cr/t si l’état observé persiste ({1}) · {2} cr/t relevés")
    )
    return ui.tr(words).format(ui.quantity(item.get("sell_price")), observed, ui.quantity(info.get("seen_price")))


def _buyer_text(
    buyer: dict[str, Any],
    now: datetime,
    *,
    compact: bool = False,
    strong_price: bool = False,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Un acheteur en une ligne. `compact` sert aux « autres » : station, prix, demande, âge, sans plus.

    Sur un système fourni en stations, la colonne des autres acheteurs devenait illisible : la forme
    courte tient sur une ligne et le plafond de `_others_text` garde les meilleurs.
    """
    demand = _num(buyer.get("demand")) + (" (nulle)" if buyer.get("demand") is not None and not buyer["demand"] else "")
    seen = buyer.get("seen_at") or buyer.get("observed_at")
    ui = lang or i18n.lang("fr")
    elapsed = _age(now, seen, lang=lang, future_unknown=True)
    band = buyer.get("age_band")
    if band in QUOTE_AGE_TONES:
        elapsed = f"\x11{band}\x1e{elapsed}\x12"
    info = buyer.get("sibling_price") or buyer.get("state_price") or buyer.get("price_decay")
    notes: list[str] = []
    if buyer.get("state_conflict_at") and not compact:
        notes.append(ui.tr(BGS_STATE_CONFLICT))
    if buyer.get("age_band") == "old" or (not buyer.get("age_band") and buyer.get("stale") and seen):
        notes.append(ui.tr(N_("prix ancien à confirmer")))
    if buyer.get("age_band") != "unknown" and (info or buyer.get("stale")) and (stamp := quote_stamp(seen, ui)):
        notes.append(ui.tr(N_("relevé direct du {0}")).format(stamp))
    sibling = buyer.get("sibling_price")
    if sibling and not compact and (stamp := quote_stamp(sibling.get("seen_at"), ui)):
        notes.append(ui.tr(N_("relevé de {0} du {1}")).format(sibling.get("station") or "?", stamp))
    if buyer.get("other_ship"):
        notes.append(ui.tr(N_("accessible avec {0}")).format(_fleet_ship_name(buyer["other_ship"], ui)))
    old = ", " + ", ".join(notes) if notes else ""
    if lang is not None:
        code = terms_code if terms_code is not None else lang.code
        tags = station_tags(
            buyer.get("pad"),
            buyer.get("station_type"),
            None if compact else buyer.get("dist_ls"),
            pad_ok=buyer.get("pad_ok"),
            body=buyer.get("body"),
            lang=lang,
        )
        price = _price_text(buyer, now, lang=lang, terms_code=code)
        who = buyer.get("station") or lang.tr("station inconnue")
        if compact:
            quantity = (
                lang.tr("demande inconnue")
                if buyer.get("demand") is None
                else lang.tr("{0} t").format(lang.num(buyer["demand"]))
            )
            return lang.tr("{0} ({1}) {2}, {3}, {4}{5}").format(
                who, tags, bold(price) if strong_price else price, quantity, elapsed, old
            )
        demand = (
            lang.tr("demande inconnue")
            if buyer.get("demand") is None
            else (lang.tr("demande {0} (nulle)") if not buyer.get("demand") else lang.tr("demande {0}")).format(
                lang.num(buyer["demand"])
            )
        )
        return lang.tr("{0} ({1}) {2}, {3}, {4} ({5}){6}").format(
            who,
            tags,
            price,
            demand,
            elapsed,
            (
                lang.tr(SOURCE_NAMES[buyer["source"]])
                if buyer.get("source") in SOURCE_NAMES
                else buyer.get("source") or "?"
            ),
            old,
        )
    if compact:
        tags = station_tags(
            buyer.get("pad"), buyer.get("station_type"), pad_ok=buyer.get("pad_ok"), body=buyer.get("body")
        )
        price = _price_text(buyer, now)
        return (
            f"{buyer.get('station') or '?'} ({tags}) {bold(price) if strong_price else price},"
            f" {_num(buyer.get('demand'))} t, {elapsed}{old}"
        )
    tags = station_tags(
        buyer.get("pad"),
        buyer.get("station_type"),
        buyer.get("dist_ls"),
        pad_ok=buyer.get("pad_ok"),
        body=buyer.get("body"),
    )
    return (
        f"{buyer.get('station') or '?'} ({tags}) {_price_text(buyer, now)}, demande {demand},"
        f" {elapsed} ({_source(buyer.get('source'))}){old}"
    )


def _others_text(
    buyers: list[dict[str, Any]], now: datetime, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """Present the other sale options with their bids."""
    if not buyers:
        return "-"
    shown = [
        (
            _buyer_text(b, now, compact=True, strong_price=index == 0)
            if lang is None
            else _buyer_text(b, now, compact=True, strong_price=index == 0, lang=lang, terms_code=terms_code)
        )
        for index, b in enumerate(buyers[:MAX_OTHER_BUYERS])
    ]
    rest = buyers[MAX_OTHER_BUYERS:]
    if rest:
        most = max(rest, key=lambda b: int(b.get("sell_price") or 0))
        ui = lang or i18n.lang("fr")
        shown.append(
            ui.ntr("+{0} autre (max {1} cr/t)", "+{0} autres (max {1} cr/t)", len(rest)).format(
                ui.num(len(rest)), ui.num(most.get("sell_price") or 0)
            )
            + (" · " + ui.tr(N_("prix ancien à confirmer")) if most.get("stale") else "")
        )
    return (" ; " if lang is None else lang.tr(" ; ")).join(shown)


def _cleaner_service(station: Mapping[str, Any], lang: Lang | None, code: str | None) -> str | None:
    services = station.get("services")
    if isinstance(services, str):
        try:
            services = json.loads(services)
        except ValueError:
            return None
    if not isinstance(services, (list, tuple)) or not any(
        terms.canonical("station_service", service) == "UnderworldContact" for service in services
    ):
        return None
    label = marked_term("station_service", "UnderworldContact", code)
    translate = lang.tr if lang else i18n.lang("fr").tr
    date = station.get("services_at")
    if date:
        return translate(N_("{0} (relevé du {1})")).format(label, fmt_day(date))
    return translate(N_("{0} (date inconnue)")).format(label)


def _station_text(
    station: dict[str, Any], system_name: str = "", *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    if lang is not None:
        code = terms_code if terms_code is not None else lang.code
        parts = [
            lang.tr("type reçu : {0}").format(station["station_type"])
            if station.get("station_type")
            else lang.tr("type inconnu"),
            lang.tr("pad {0}").format(station.get("max_pad") or "?"),
        ]
        if station.get("dist_from_star_ls") is not None:
            parts.append(lang.tr("{0} sl").format(lang.num(station["dist_from_star_ls"])))
        if station.get("body_name"):
            parts.append(lang.tr("corps : {0}").format(body_short(station["body_name"], system_name)))
        if station.get("economy"):
            parts.append(marked_term(economy_family(station["economy"]), station["economy"], code))
        now_state = station_now(station)
        if now_state is not None and (now_state["states"] or now_state["state"] != "None"):
            states = (
                marked_states(now_state["states"], code, ui_lang=lang)
                if now_state["states"]
                else marked_state(now_state["state"], code, ui_lang=lang)
            )
            who = f"{now_state['faction']} " if now_state.get("faction") else ""
            parts.append(lang.tr("{0}{1} ({2})").format(who, states, fmt_day(now_state["at"])))
        if cleaner := _cleaner_service(station, lang, code):
            parts.append(cleaner)
        if station.get("status"):
            parts.append(lang.tr("statut reçu : {0}").format(station["status"]))
        return lang.tr("{0} ({1})").format(station.get("station_name") or lang.tr("station inconnue"), ", ".join(parts))
    parts = [station.get("station_type") or "type inconnu", f"pad {station.get('max_pad') or '?'}"]
    if station.get("dist_from_star_ls") is not None:
        parts.append(f"{_num(station['dist_from_star_ls'])} sl")
    if station.get("body_name"):
        parts.append(f"sur {body_short(station['body_name'], system_name)}")
    if station.get("economy"):
        parts.append(marked_term(economy_family(station["economy"]), station["economy"]))
    now_state = station_now(station)
    if now_state is not None and (now_state["states"] or now_state["state"] != "None"):
        states = marked_states(now_state["states"]) if now_state["states"] else marked_state(now_state["state"])
        who = f"{now_state['faction']} " if now_state.get("faction") else ""
        parts.append(f"{who}{states} ({fmt_day(now_state['at'])})")
    if cleaner := _cleaner_service(station, None, None):
        parts.append(cleaner)
    if station.get("status"):
        parts.append(f"état {station['status']}")
    return f"{station.get('station_name') or '?'} ({', '.join(parts)})"


# --- document -------------------------------------------------------------------------------------------------


def _system_fact(c: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> Fact:
    """Compose the system fact with canonical defaults or explicitly captured UI and client languages."""
    if lang is None:
        system_parts = [f"population {fmt_population(c.get('population'))}"]
        if c.get("controlling_faction") or c.get("faction_state"):
            states = [s for s in (c.get("faction_states") or []) if s]
            text = f"faction {c.get('controlling_faction') or '?'} : {marked_state(c.get('faction_state'))}"
            if len(states) > 1:
                text += f" ({marked_states(states)})"
            pending = [s for s in (c.get("faction_pending_states") or []) if s]
            if pending:
                text += f", en attente {marked_states(pending)}"
            system_parts.append(text)
        if c.get("economy"):
            system_parts.append(f"économie {marked_term(economy_family(c['economy']), c['economy'])}")
        if c.get("security"):
            system_parts.append(_security(str(c["security"])))
        return Fact("system", "Système", " ; ".join(system_parts))

    code = terms_code or lang.code
    system_parts = [lang.tr(N_("population {0}")).format(fmt_population(c.get("population"), lang=lang))]
    if c.get("controlling_faction") or c.get("faction_state"):
        states = [state for state in (c.get("faction_states") or []) if state]
        text = lang.tr(N_("faction {0} : {1}")).format(
            c.get("controlling_faction") or "?", marked_state(c.get("faction_state"), code, ui_lang=lang)
        )
        if len(states) > 1:
            text += f" ({marked_states(states, code, ui_lang=lang)})"
        pending = [state for state in (c.get("faction_pending_states") or []) if state]
        if pending:
            text += lang.tr(N_(", en attente {0}")).format(marked_states(pending, code, ui_lang=lang))
        system_parts.append(text)
    if c.get("economy"):
        system_parts.append(
            lang.tr(N_("économie {0}")).format(marked_term(economy_family(c["economy"]), c["economy"], code))
        )
    if c.get("security"):
        system_parts.append(security_text(str(c["security"]), code, mark=True, ui_lang=lang))
    return Fact("system", lang.tr(N_("Système")), lang.tr(N_(" ; ")).join(system_parts))


def _facts(
    data: dict[str, Any],
    c: dict[str, Any],
    evidence: dict[str, Any],
    settings: Settings,
    rules: GameRules,
    now: datetime,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[Fact]:
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    merit = evidence.get("merit_score") or {}
    facts: list[Fact] = []
    exclusion = exclusion_reason(c)
    if exclusion:
        # An excluded system shows the exclusion reason. It has no eligible merit score.
        facts.append(Fact("status", "Statut", f"{status_label('exclu')} : {exclusion}", strong=True))
    else:
        scores = c.get("activity_scores") or []
        reference_rate = mining_receipt_reference_rate(scores, merit)
        refused = "mining_basket_receipt" in evidence and not _mining_receipt_admits_decision(evidence, reference_rate)
        best_activity = c.get("best_activity")
        chosen = c.get("chosen_activities")
        another_activity = best_activity not in (None, MINING_ACTIVITY) or (
            isinstance(chosen, (list, tuple, set, frozenset)) and MINING_ACTIVITY not in chosen
        )
        if another_activity:
            admitted_rate = c.get("merits_per_hour_est") if best_activity is not None else None
            admitted_confidence = c.get("score_confidence")
        else:
            admitted_rate = None if refused else merit.get("merits_per_hour")
            admitted_confidence = None if refused else merit.get("confidence")
        if admitted_rate is not None:
            score = f"score ≈ {fmt_merits(admitted_rate)} mérites/h, confiance {admitted_confidence}"
        elif c.get("score"):
            score = f"prix retenu {c['score']:.0f} cr/t, pas de score de mérites"
        else:
            score = "pas de score"
        facts.append(Fact("status", "Statut", f"{status_label(c['status'])} ; {score}", strong=True))
    if c.get("status") == "à vérifier" and c.get("checklist"):
        facts.append(
            Fact(
                "checklist", CHECKLIST_FACT, " ; ".join(str(item) for item in c["checklist"]), strong=True, tone="warn"
            )
        )
    if data.get("verdict") and not exclusion:
        facts.append(
            Fact(
                "verdict",
                "Verdict",
                str(data["verdict"].get("text") or ""),
                strong=True,
                status_key=_verdict_key(data) or "",
            )
        )
    facts.append(
        Fact(
            "powerplay",
            "Powerplay",
            (
                f"{c.get('controlling_power') or '?'} / {marked_term('pp_state', c.get('powerplay_state'))},"
                f" {_age(now, c.get('pp_observed_at'))} ; cycle courant {cycle_id(now)}"
                if lang is None
                else lang.tr(N_("{0} / {1}, {2} ; cycle courant {3}")).format(
                    c.get("controlling_power") or "?",
                    marked_term("pp_state", c.get("powerplay_state"), code),
                    _age(now, c.get("pp_observed_at"), lang=lang, number_of=lambda value: f"{value:.0f}"),
                    str(cycle_id(now)),
                )
            ),
        )
    )
    activity = [
        _activity(c, settings, rules) if lang is None else _activity(c, settings, rules, lang=lang, terms_code=code)
    ]
    if c.get("frontline_distance_ly") is not None:
        state = (
            (
                f", {marked_term('pp_state', c['frontline_state'])}"
                if lang is None
                else lang.tr(N_(", {0}")).format(marked_term("pp_state", c["frontline_state"], code))
            )
            if c.get("frontline_state")
            else ""
        )
        activity.append(
            f"front à {float(c['frontline_distance_ly']):.0f} AL ({c.get('frontline_system') or '?'}{state})"
            if lang is None
            else lang.tr(N_("front à {0} AL ({1}{2})")).format(
                f"{float(c['frontline_distance_ly']):.0f}", c.get("frontline_system") or "?", state
            )
        )
    if not penalties_apply(c):
        # hors sape, rien n'est demandé : un relevé ancien (système qui a changé de main) se lit sans peser
        text = (
            f"pénalités de déstabilisation : sans objet ici ({_effect(c.get('pp_activity'))})"
            if lang is None
            else lang.tr(N_("pénalités de {0} : sans objet ici ({1})")).format(
                marked_term("effect", "undermining", code),
                marked_term("effect", c.get("pp_activity"), code) if c.get("pp_activity") else "?",
            )
        )
        if c.get("ssp") or c.get("bfp"):
            text += (
                f", relevé ancien hors du score (SSP {marked_term('penalty_level', c.get('ssp'))}"
                f" / BFP {marked_term('penalty_level', c.get('bfp'))}, le {fmt_day(c.get('penalties_observed_at'))})"
                if lang is None
                else lang.tr(N_(", relevé ancien hors du score (SSP {0} / BFP {1}, le {2})")).format(
                    marked_term("penalty_level", c.get("ssp"), code),
                    marked_term("penalty_level", c.get("bfp"), code),
                    fmt_day(c.get("penalties_observed_at"), lang=lang),
                )
            )
        activity.append(text)
    elif c.get("ssp") or c.get("bfp"):
        activity.append(
            f"pénalités de déstabilisation SSP {marked_term('penalty_level', c.get('ssp'))}"
            f" / BFP {marked_term('penalty_level', c.get('bfp'))}"
            f" (relevées le {fmt_day(c.get('penalties_observed_at'))})"
            if lang is None
            else lang.tr(N_("pénalités de {0} SSP {1} / BFP {2} (relevées le {3})")).format(
                marked_term("effect", "undermining", code),
                marked_term("penalty_level", c.get("ssp"), code),
                marked_term("penalty_level", c.get("bfp"), code),
                fmt_day(c.get("penalties_observed_at"), lang=lang),
            )
        )
    elif c.get("stale_penalties"):
        # relevé fait dans un état Powerplay quitté depuis : il n'étiquette plus le système, le score prend l'estimation
        activity.append(
            f"pénalités de déstabilisation : {stale_penalties_text(c['stale_penalties'], mark=marked_term)} (panneau"
            " Powerplay"
            " en jeu, puis"
            " formulaire de l'écran Ici)"
            if lang is None
            else lang.tr(
                N_("pénalités de {0} : {1} (panneau Powerplay en jeu, puis formulaire de l'écran Ici)")
            ).format(
                marked_term("effect", "undermining", code),
                stale_penalties_text(c["stale_penalties"], code, mark=marked_term, ui_lang=lang),
            )
        )
    else:
        activity.append(
            "pénalités de déstabilisation SSP / BFP non relevées (panneau Powerplay en jeu, puis formulaire de l'écran"
            " Ici)"
            if lang is None
            else lang.tr(
                N_("pénalités de {0} SSP / BFP non relevées (panneau Powerplay en jeu, puis formulaire de l'écran Ici)")
            ).format(marked_term("effect", "undermining", code))
        )
    facts.append(
        Fact(
            "effect",
            "Effet" if lang is None else lang.pgettext("mining facts", "Effet"),
            " ; ".join(activity) if lang is None else lang.tr(N_(" ; ")).join(activity),
        )
    )
    rate = rate_fact_text(c) if lang is None else rate_fact_text(c, code, ui_lang=lang)
    if rate:
        facts.append(Fact("rate", "Taux" if lang is None else lang.tr(N_("Multiplicateur du système")), rate))
    facts.append(_system_fact(c) if lang is None else _system_fact(c, lang=lang, terms_code=terms_code))
    reference = data.get("reference_system") or settings.reference_system
    if c.get("distance_ly") is not None:
        facts.append(
            Fact(
                "distance",
                "Distance" if lang is None else lang.tr(N_("Distance")),
                f"{c['distance_ly']:.0f} AL de {reference}"
                if lang is None
                else lang.tr(N_("{0} AL de {1}")).format(f"{c['distance_ly']:.0f}", reference),
            )
        )
    else:
        facts.append(
            Fact(
                "distance",
                "Distance" if lang is None else lang.tr(N_("Distance")),
                f"inconnue (départ {reference})"
                if lang is None
                else lang.tr(N_("inconnue (départ {0})")).format(reference),
            )
        )
    facts.append(
        Fact(
            "fortress",
            CARRIER_FACT if lang is None else terms.term("item", "stronghold_carrier", code),
            _carrier_text(c, evidence, rules)
            if lang is None
            else _carrier_text(c, evidence, rules, lang=lang, terms_code=code),
        )
    )
    # les marchandises mises de côté sont détaillées dans « Où vendre », la cause d'exclusion dans le statut : pas
    # deux fois
    reasons = (
        checks.reasons(c, exclude=frozenset({"set_aside", "exclusion"}))
        if lang is None
        else checks.reasons(
            c, exclude=frozenset({"set_aside", "exclusion"}), context=rank_prose.RankProseContext(lang, code)
        )
    )
    if reasons:
        facts.append(
            Fact(
                "notes",
                "Notes" if lang is None else lang.tr(N_("Notes")),
                " ; ".join(reasons) if lang is None else lang.tr(N_(" ; ")).join(reasons),
            )
        )
    return facts


def _ring_method_status(
    commodity: str, ring_class: str | None, methods: object, rules: GameRules | None
) -> tuple[int, list[str]]:
    """Classify the documented methods for this ring without implying ship admission."""
    if rules is None or not ring_class or not isinstance(methods, (list, tuple, set, frozenset)) or not methods:
        return 1, []
    available = rules.asteroid.get(commodity, {}).get(ring_class)
    if not available:
        return 1, []
    known = list(rules.confirmed_methods(commodity, ring_class))
    selected = [m for m in known if m in methods]
    if selected:
        return 0, selected
    possible = [m for m in available if m in methods]
    return (1, possible) if possible else (2, known)


def _ring_method_text(
    commodity: str,
    ring_class: str | None,
    methods: object,
    rules: GameRules | None,
    *,
    lang: Lang | None = None,
) -> str:
    status, known = _ring_method_status(commodity, ring_class, methods, rules)
    translate = tr if lang is None else lang.tr
    if status == 1:
        return _methods_text(known, lang=lang, unverified=known) if known else translate(N_("méthode à confirmer"))
    labels = ", ".join(translate(METHOD_LABELS.get(method, method)) for method in known)
    label = N_("méthodes évaluées : {0}") if status == 0 else N_("hors réglages : {0}")
    result = translate(label).format(labels)
    if status == 0 and rules is not None and ring_class:
        available = rules.confirmed_methods(commodity, ring_class)
        disabled = [method for method in ASTEROID_METHODS if method in available and method not in methods]
        if disabled:
            extra = ", ".join(translate(METHOD_LABELS.get(method, method)) for method in disabled)
            result += translate(N_(" ; hors réglages : {0}")).format(extra)
        uncertain = [m for m in rules.unverified_methods.get(commodity, {}).get(ring_class, ()) if m in methods]
        if uncertain:
            result += " · " + _methods_text(uncertain, lang=lang, unverified=uncertain)
    return result


def _ring_quote(
    commodity: str,
    buyers: list[dict[str, Any]],
    now: datetime,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str:
    """Describe one quote among already received buyers, never a complete market search."""
    translate = tr if lang is None else lang.tr
    name = _commodity(commodity) if lang is None else marked_term("commodity", commodity, terms_code or lang.code)
    matching = [
        buyer for buyer in buyers if buyer.get("commodity") == commodity and buyer.get("sell_price") is not None
    ]
    if not matching:
        return translate(N_("{0} : prix indisponible dans cette vue")).format(name)

    def order(buyer: Mapping[str, Any]) -> tuple[int, float, str, str, str, str, str, str]:
        stamp = buyer.get("seen_at") or buyer.get("observed_at")
        hours = age_hours(now, stamp) if isinstance(stamp, str) else None
        valid = hours is not None and isfinite(hours) and hours >= 0
        return (
            0 if valid else 1,
            hours if valid else 0,
            str(buyer.get("station") or "").casefold(),
            str(buyer.get("station") or ""),
            str(buyer.get("body") or ""),
            str(buyer.get("observed_at") or ""),
            str(buyer.get("source") or ""),
            str(buyer.get("seen_at") or ""),
        )

    buyer = min(matching, key=order)
    tied = [candidate for candidate in matching if order(candidate) == order(buyer)]
    if len(tied) > 1 and any(
        any(
            candidate.get(key) != buyer.get(key)
            for key in ("sell_price", "state_price", "price_decay", "sibling_price", "stale")
        )
        for candidate in tied
    ):
        return translate(N_("{0} : prix indisponible dans cette vue")).format(name)
    stamp = buyer.get("seen_at") or buyer.get("observed_at")
    hours = age_hours(now, stamp) if isinstance(stamp, str) else None
    when = (
        _age(now, stamp, lang=lang)
        if hours is not None and isfinite(hours) and hours >= 0
        else translate(N_("date future, âge inconnu"))
        if hours is not None and isfinite(hours) and hours < 0
        else translate(N_("date inconnue"))
    )
    adjusted = buyer.get("sibling_price") or buyer.get("state_price") or buyer.get("price_decay")
    price = _num(buyer.get("sell_price")) if lang is None else lang.num(buyer.get("sell_price"))
    station = buyer.get("station") or translate(N_("station inconnue"))
    kind = translate(N_("prix estimé")) if adjusted else translate(N_("prix relevé"))
    if buyer.get("state_price"):
        kind = translate(N_("prix estimé d’après le dernier état observé de la faction"))
    elif buyer.get("price_decay"):
        kind = translate(N_("prix ajusté selon l'âge"))
    sibling = buyer.get("sibling_price")
    if isinstance(sibling, Mapping):
        source_stamp = sibling.get("seen_at")
        source_age = age_hours(now, source_stamp) if isinstance(source_stamp, str) else None
        source_when = (
            _age(now, source_stamp, lang=lang)
            if source_age is not None and isfinite(source_age) and source_age >= 0
            else translate(N_("date future, âge inconnu"))
            if source_age is not None and isfinite(source_age) and source_age < 0
            else translate(N_("date inconnue"))
        )
        kind = translate(N_("prix estimé d'après {0}, relevé {1}")).format(
            sibling.get("station") or translate(N_("station inconnue")), source_when
        )
        if sibling.get("price_decay") and sibling.get("direct_price") is not None:
            ui = lang or i18n.lang("fr")
            kind += ui.tr(N_(" ; prix relevé à {0} : {1} cr/t")).format(
                sibling.get("station") or ui.tr("station inconnue"), ui.num(sibling["direct_price"])
            )
            kind += " · " + ui.tr(N_("prix ajusté selon l'âge"))
    if isinstance(adjusted, Mapping) and adjusted.get("seen_price") is not None:
        observed_price = _num(adjusted["seen_price"]) if lang is None else lang.num(adjusted["seen_price"])
        kind += translate(N_(" ; prix relevé à {0} : {1} cr/t")).format(station, observed_price)
    stale = translate(N_(" ; ancien")) if buyer.get("stale") else ""
    return translate(N_("{0} : {1}, {2} cr/t ({3}), relevé de cette station {4}{5}")).format(
        name, station, price, kind, when, stale
    )


def _prospect_mentions_text(sample: Mapping[str, Any], total: int, lang: Lang | None) -> str:
    """Describe legacy numeric mentions without treating their rounded sum as event coverage."""
    translate = tr if lang is None else lang.tr
    plural = ntr if lang is None else lang.ntr
    hits, summed, legacy_mean = sample.get("hits"), sample.get("sum"), sample.get("mean")
    known, positive, mean = sample.get("event_known"), sample.get("event_positive"), sample.get("event_mean")
    known_mean = (
        type(known) is int
        and 0 < known <= total
        and type(positive) is int
        and 0 <= positive <= known
        and _finite_number(mean)
        and 0 <= mean <= 100
        and ((positive == 0 and mean == 0) or (positive > 0 and mean > 0))
    )
    if known_mean:
        language = lang or i18n.interface()
        if 0 < mean < 0.1:
            percentage = language.tr(N_("< 0,1 %"))
        else:
            percentage = language.decimal(mean, 1) + (" %" if language.source else "%")
        mean_text = plural(
            *Nn_("moyenne de {0} lecture connue : {1}", "moyenne de {0} lectures connues : {1}"), known
        ).format(known, percentage)
        if type(hits) is int and hits > 0:
            mentions = plural(*Nn_("{0} mention avec proportion", "{0} mentions avec proportion"), hits).format(hits)
            return mentions + (tr(" ; ") if lang is None else lang.tr(" ; ")) + mean_text
        return mean_text
    if type(hits) is int and hits > 0:
        return plural(
            *Nn_(
                "{0} mention avec proportion ; proportion moyenne indisponible",
                "{0} mentions avec proportion ; proportion moyenne indisponible",
            ),
            hits,
        ).format(hits)
    if (
        type(hits) is int
        and hits == 0
        and type(summed) in (int, float)
        and summed == 0
        and type(legacy_mean) in (int, float)
        and legacy_mean == 0
    ):
        return translate(N_("aucune proportion relevée"))
    return translate(N_("proportion inconnue"))


def _mining_section(
    data: dict[str, Any],
    c: dict[str, Any],
    evidence: dict[str, Any],
    system_name: str,
    mining_name: str | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    rules: GameRules | None = None,
    now: datetime | None = None,
) -> Section:
    """Où miner : les anneaux du système, ou ceux de l'appui retenu en acquisition (`mining_name`, celui dont les clés
    d'anneau se lisent ; les noms restent entiers, préfixés de l'appui), puis le RES du système."""
    mine = Section(
        "Où miner : anneaux, hotspots, RES" if lang is None else lang.tr("Où miner : anneaux, hotspots, RES"),
        key="mining",
    )
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    source = evidence.get("acquisition_source")
    source = source if isinstance(source, Mapping) else {}
    advice = acquisition_mining_advice(c, generated_at=data.get("generated_at"))
    keys_name = mining_name or system_name
    if advice is not None and advice.copy_name is None:
        mine.note(acquisition_advice_text(advice) if lang is None else acquisition_advice_text(advice, lang=lang))
    if source and advice is not None and advice.copy_name is not None:
        here = [_short(r.get("ring"), system_name) for r in source.get("here_rings") or [] if r.get("kind") == "ring"]
        mine.strong(
            (
                tr(
                    "Minerai à extraire à {0} ({1}, {2}), à vendre ici : en {3}, le minerai extrait ici{4}"
                    " ne paierait rien (guides de la communauté, non mesuré)."
                )
                if lang is None
                else lang.tr(
                    "Minerai à extraire à {0} ({1}, {2}), à vendre ici : en {3}, le minerai extrait ici{4}"
                    " ne paierait rien (guides de la communauté, non mesuré)."
                )
            ).format(
                advice.source_name,
                marked_term("pp_state", advice.source_state)
                if lang is None
                else marked_term("pp_state", advice.source_state, code),
                acquisition_distance_text(advice) if lang is None else acquisition_distance_text(advice, lang=lang),
                _effect("acquisition") if lang is None else marked_term("effect", "acquisition", code),
                f" ({', '.join(here)})" if here else "",
            )
        )
        for entry in source.get("others") or []:
            if not isinstance(entry, Mapping):
                continue
            other = acquisition_mining_advice({**c, "evidence": {"acquisition_source": entry}})
            if other is None:
                continue
            value = entry.get("merits_per_hour")
            mine.note(
                (
                    tr("Autre appui : {0} ({1}, {2}), {3}")
                    if lang is None
                    else lang.tr("Autre appui : {0} ({1}, {2}), {3}")
                ).format(
                    other.source_name or "?",
                    marked_term("pp_state", other.source_state)
                    if lang is None
                    else marked_term("pp_state", other.source_state, code),
                    acquisition_distance_text(other) if lang is None else acquisition_distance_text(other, lang=lang),
                    (
                        (
                            tr("≈ {0} mérites/h, confiance {1}{2}")
                            if lang is None
                            else lang.tr("≈ {0} mérites/h, confiance {1}{2}")
                        ).format(
                            fmt_merits(value, lang=lang),
                            entry.get("confidence") or "?",
                            (
                                f" ({_commodity(entry.get('commodity'))})"
                                if lang is None
                                else f" ({marked_term('commodity', entry.get('commodity'), code)})"
                            )
                            if entry.get("commodity")
                            else "",
                        )
                        if value is not None
                        else (tr("sans score") if lang is None else lang.tr("sans score"))
                    ),
                )
            )
    rings_all = evidence.get("rings") or []
    rings = [r for r in rings_all if r.get("kind") == "ring"]
    belts = [r for r in rings_all if r.get("kind") == "belt"]
    by_ring = evidence.get("hotspots_by_ring") or {}
    sites = {s.get("key"): s for s in evidence.get("sites") or [] if s.get("key")}
    methods = evidence.get("mining_methods")
    observed: dict[str, int] = {}
    observed_methods: dict[str, set[str]] = {}

    def observe(commodity: str, ring_class: str | None) -> None:
        status, known = _ring_method_status(commodity, ring_class, methods, rules)
        previous = observed.get(commodity)
        if previous is None or status < previous:
            observed[commodity] = status
            observed_methods[commodity] = set(known)
        elif status == previous:
            observed_methods[commodity].update(known)

    def quote(commodity: str, buyers: list[dict[str, Any]]) -> str:
        line = _ring_quote(commodity, buyers, now, lang=lang, terms_code=code)
        translate = tr if lang is None else lang.tr
        status = observed[commodity]
        if status == 1:
            method = translate(N_("méthode à confirmer"))
        else:
            labels = ", ".join(
                translate(METHOD_LABELS[item]) for item in ASTEROID_METHODS if item in observed_methods[commodity]
            )
            method = translate(
                N_("méthodes évaluées pour ces anneaux : {0}")
                if status == 0
                else N_("méthodes non sélectionnées pour ces anneaux dans les réglages : {0}")
            ).format(labels)
        return line + " · " + method

    if rings:
        rows: list[list[str]] = []
        body_records: dict[str, tuple[str, Mapping[str, Any]]] = {}
        extra_hotspots: list[tuple[str, list[str]]] = []
        ordered = sorted(
            rings,
            key=lambda r: (r.get("distance_ls") if r.get("distance_ls") is not None else 1e12, r.get("ring") or ""),
        )
        for ring in ordered:
            entry = by_ring.get(ring.get("key") or "")
            body_key = ring_key(ring.get("body"), keys_name) or ""
            body_record = by_ring.get(body_key)
            if rules is not None and body_record and body_record.get("signals"):
                body_records[body_key] = (str(ring.get("body") or ""), body_record)
            body = None if entry is not None else body_record
            if body is not None and body.get("signals"):
                # relevé au niveau du corps (Spansh) : ses hotspots sont sur l'un de ses anneaux, sans dire lequel
                if rules is None:
                    spots = (
                        "corps : " + _hotspot_text(body["signals"])
                        if lang is None
                        else lang.tr("corps : {0}").format(_hotspot_text(body["signals"], lang=lang, terms_code=code))
                    )
                else:
                    spots = (
                        tr("signaux du corps : détail ci-dessous")
                        if lang is None
                        else lang.tr("signaux du corps : détail ci-dessous")
                    )
                seen = (
                    f"{fmt_day(body.get('observed_at'))}, {_source(body.get('source'))}"
                    if lang is None
                    else f"{_mining_day(body.get('observed_at'), lang)}, {_mining_source(body.get('source'), lang)}"
                )
            elif entry is None:
                spots, seen = ("non relevé", "-") if lang is None else (lang.tr("non relevé"), "-")
            else:
                signals = entry.get("signals") or {}
                if rules is not None and signals:
                    for commodity in signals:
                        observe(commodity, ring.get("class"))
                    ordered_signals = sorted(
                        signals.items(),
                        key=lambda item: (_ring_method_status(item[0], ring.get("class"), methods, rules)[0], item[0]),
                    )
                    displayed = [
                        (tr("{0} ×{1} ({2})") if lang is None else lang.tr("{0} ×{1} ({2})")).format(
                            _commodity(commodity) if lang is None else marked_term("commodity", commodity, code),
                            count,
                            _ring_method_text(commodity, ring.get("class"), methods, rules, lang=lang),
                        )
                        for commodity, count in ordered_signals
                    ]
                    spots = ", ".join(displayed[:4])
                    if len(displayed) > 4:
                        extra_hotspots.append((_short(ring.get("ring"), system_name), displayed[4:]))
                        remaining = len(displayed) - 4
                        spots += (
                            ntr(" ; {0} autre, détail ci-dessous", " ; {0} autres, détail ci-dessous", remaining)
                            if lang is None
                            else lang.ntr(
                                " ; {0} autre, détail ci-dessous", " ; {0} autres, détail ci-dessous", remaining
                            )
                        ).format(remaining)
                else:
                    missing = (
                        N_("hotspots à vérifier")
                        if entry.get("coverage") in {"partial", "conflicting"}
                        else N_("aucun (relevé)")
                    )
                    spots = (
                        _hotspot_text(signals) or missing
                        if lang is None
                        else _hotspot_text(signals, lang=lang, terms_code=code) or lang.tr(missing)
                    )
                seen = (
                    f"{fmt_day(entry.get('observed_at'))}, {_source(entry.get('source'))}"
                    if lang is None
                    else f"{_mining_day(entry.get('observed_at'), lang)}, {_mining_source(entry.get('source'), lang)}"
                )
            rows.append(
                [
                    _short(ring.get("ring"), system_name),
                    _short(ring.get("body"), system_name),
                    _class_label(ring.get("class"))
                    if lang is None
                    else (
                        marked_term("ring_class", ring.get("class"), code)
                        if ring.get("class")
                        else lang.tr("classe inconnue")
                    ),
                    (
                        marked_term("reserve", ring.get("reserve"))
                        if lang is None
                        else marked_term("reserve", ring.get("reserve"), code)
                    )
                    if ring.get("reserve")
                    else "?",
                    _num(ring.get("distance_ls"), lang=lang),
                    spots,
                    _site_res_text(sites.get(ring.get("key")))
                    if lang is None
                    else _site_res_text(sites.get(ring.get("key")), lang=lang, terms_code=code),
                    seen,
                ]
            )
        best_site = next(
            (
                o.get("site")
                for o in evidence.get("alternatives") or []
                if o.get("commodity") == c.get("best_commodity")
            ),
            None,
        )
        # sans site désigné, les anneaux dont la classe convient à la marchandise et à la méthode retenues
        targets = {best_site} if best_site else set(evidence.get("target_rings") or [])
        mine.table(
            Table(
                ("Anneau", "Corps", "Classe", "Réserves", "Dist. (sl)", "Hotspots", "RES / site", "Relevé")
                if lang is None
                else (
                    lang.tr("Anneau"),
                    lang.tr("Corps"),
                    lang.tr("Classe"),
                    lang.tr("Réserves"),
                    lang.tr("Dist. (sl)"),
                    lang.tr("Hotspots"),
                    lang.tr("RES / site"),
                    lang.pgettext("mining table", "Relevé"),
                ),
                rows,
                numeric=frozenset({4}),
                strong=frozenset({5}),
                highlight=frozenset(i for i, ring in enumerate(ordered) if ring.get("ring") in targets),
            )
        )
        for ring_name, extra in extra_hotspots:
            mine.p(
                (
                    tr("Autres hotspots relevés sur {0} : {1}")
                    if lang is None
                    else lang.tr("Autres hotspots relevés sur {0} : {1}")
                ).format(ring_name, ", ".join(extra))
            )
        for body_name, body_record in body_records.values():
            spots = (
                _hotspot_text(body_record["signals"])
                if lang is None
                else _hotspot_text(body_record["signals"], lang=lang, terms_code=code)
            )
            seen = (
                f"{fmt_day(body_record.get('observed_at'))}, {_source(body_record.get('source'))}"
                if lang is None
                else (
                    f"{_mining_day(body_record.get('observed_at'), lang)}, "
                    f"{_mining_source(body_record.get('source'), lang)}"
                )
            )
            mine.p(
                (
                    tr("Signaux relevés pour le corps {0}, anneau non identifié : {1} ({2})")
                    if lang is None
                    else lang.tr("Signaux relevés pour le corps {0}, anneau non identifié : {1} ({2})")
                ).format(_short(body_name, system_name), spots, seen)
            )
        if rules is not None and (observed or evidence.get("prospecting")):
            mine.note(
                tr("Méthodes évaluées : réglages du calcul, équipement du vaisseau non confirmé.")
                if lang is None
                else lang.tr("Méthodes évaluées : réglages du calcul, équipement du vaisseau non confirmé.")
            )
        for key, measured in (evidence.get("prospecting") or {}).items():
            if not measured.get("asteroids"):
                continue
            matching_ring = next((r for r in rings if r.get("key") == key), {})
            if rules is not None:
                for commodity in measured["materials"]:
                    observe(commodity, matching_ring.get("class"))
            top = sorted(
                measured["materials"].items(),
                key=lambda kv: (-(kv[1].get("hits") if type(kv[1].get("hits")) is int else -1), kv[0]),
            )[:8]
            total = measured["asteroids"]
            where = _short(measured.get("ring"), system_name) or key
            entries = []
            for commodity, sample in top:
                name = _commodity(commodity) if lang is None else marked_term("commodity", commodity, code)
                detail = _prospect_mentions_text(sample, total, lang)
                cores = sample.get("motherlode")
                if isinstance(cores, int) and not isinstance(cores, bool) and 0 < cores <= total:
                    detail += (
                        tr(" ; signalements de cœur non confirmés : {0}")
                        if lang is None
                        else lang.tr(" ; signalements de cœur non confirmés : {0}")
                    ).format(cores)
                elif cores is not None and (
                    not isinstance(cores, int) or isinstance(cores, bool) or cores < 0 or cores > total
                ):
                    detail += (
                        tr(" ; nombre de cœurs inconnu") if lang is None else lang.tr(" ; nombre de cœurs inconnu")
                    )
                if rules is None:
                    entries.append(
                        (tr(N_("{0} : {1}")) if lang is None else lang.tr(N_("{0} : {1}"))).format(name, detail)
                    )
                else:
                    method = _ring_method_text(commodity, matching_ring.get("class"), methods, rules, lang=lang)
                    entries.append(
                        (tr("{0} ({1}) : {2}") if lang is None else lang.tr("{0} ({1}) : {2}")).format(
                            name, method, detail
                        )
                    )
            text = (tr(" ; ") if lang is None else lang.tr(" ; ")).join(entries)
            mine.p(
                (
                    ntr("Relevés sur {0} : {1} prospection ; {2}", "Relevés sur {0} : {1} prospections ; {2}", total)
                    if lang is None
                    else lang.ntr(
                        "Relevés sur {0} : {1} prospection ; {2}", "Relevés sur {0} : {1} prospections ; {2}", total
                    )
                ).format(where, total, text)
            )
            remaining = len(measured["materials"]) - len(top)
            if remaining:
                mine.note(
                    (
                        ntr(
                            "{0} autre minerai relevé non affiché.",
                            "{0} autres minerais relevés non affichés.",
                            remaining,
                        )
                        if lang is None
                        else lang.ntr(
                            "{0} autre minerai relevé non affiché.",
                            "{0} autres minerais relevés non affichés.",
                            remaining,
                        )
                    ).format(remaining)
                )
        quote_time_valid = now is not None and now.tzinfo is not None and now.utcoffset() is not None
        if rules is not None and now is not None and observed and not quote_time_valid:
            mine.note(
                tr("Cotes indisponibles : date et heure du calcul inconnues.")
                if lang is None
                else lang.tr("Cotes indisponibles : date et heure du calcul inconnues.")
            )
        if rules is not None and now is not None and observed and quote_time_valid:
            names = sorted(observed, key=lambda commodity: (observed[commodity], commodity))
            buyers = data.get("buyers") or []
            mine.p(
                (
                    tr(
                        "Prix à {0} : station au relevé le plus récent parmi celles reçues, "
                        "ou exemple si la date est incertaine."
                    )
                    if lang is None
                    else lang.tr(
                        "Prix à {0} : station au relevé le plus récent parmi celles reçues, "
                        "ou exemple si la date est incertaine."
                    )
                ).format(system_name)
            )
            mine.bullets([quote(commodity, buyers) for commodity in names[:6]])
            mine.note(
                (tr("Cotes préparées le {0}.") if lang is None else lang.tr("Cotes préparées le {0}.")).format(
                    quote_capture_time(iso_utc(now), lang=lang)
                )
            )
            mine.note(
                tr("Ces cotes ne changent pas l'acheteur retenu pour le calcul.")
                if lang is None
                else lang.tr("Ces cotes ne changent pas l'acheteur retenu pour le calcul.")
            )
            if len(names) > 6:
                remaining = len(names) - 6
                mine.note(
                    (
                        ntr(
                            "Les relevés de prospection ou les signaux d'anneau nomment {0} autre minerai.",
                            "Les relevés de prospection ou les signaux d'anneau nomment {0} autres minerais.",
                            remaining,
                        )
                        if lang is None
                        else lang.ntr(
                            "Les relevés de prospection ou les signaux d'anneau nomment {0} autre minerai.",
                            "Les relevés de prospection ou les signaux d'anneau nomment {0} autres minerais.",
                            remaining,
                        )
                    ).format(remaining)
                )
                rows: list[str] = []
                if remaining <= MINING_QUOTE_DETAIL_ROWS and remaining * len(buyers) <= MINING_QUOTE_DETAIL_COMPARISONS:
                    characters = 0
                    for commodity in names[6:]:
                        line = quote(commodity, buyers)
                        characters += len(line)
                        if characters > MINING_QUOTE_DETAIL_CHARACTERS:
                            rows.clear()
                            break
                        rows.append(line)
                if len(rows) == remaining:
                    label = (
                        ntr(
                            "Voir {0} autre minerai et son prix, s'il est connu",
                            "Voir {0} autres minerais et leurs prix, s'ils sont connus",
                            remaining,
                        )
                        if lang is None
                        else lang.ntr(
                            "Voir {0} autre minerai et son prix, s'il est connu",
                            "Voir {0} autres minerais et leurs prix, s'ils sont connus",
                            remaining,
                        )
                    ).format(remaining)
                    mine.blocks.append(
                        (
                            "mining_quote_detail",
                            MiningQuoteDetail(
                                tuple(rows),
                                label,
                                iso_utc(now),
                                i18n.current() if lang is None else lang.code,
                                code or terms.current(),
                            ),
                        )
                    )
                else:
                    mine.note(
                        tr("Détail des autres cotes indisponible : limite de taille atteinte.")
                        if lang is None
                        else lang.tr("Détail des autres cotes indisponible : limite de taille atteinte.")
                    )
        overlaps = evidence.get("overlaps") or []
        if overlaps:
            proofs = {"mesuré": N_("mesuré"), "note": N_("noté par toi"), "liste": N_("listé")}
            mine.strong(
                (
                    "Recoupement certain hotspot + RES : "
                    if lang is None
                    else lang.tr("Recoupement certain hotspot + RES : ")
                )
                + (" ; " if lang is None else lang.tr(" ; ")).join(
                    f"{_commodity(o['commodity'])} sur {_short(o.get('ring'), system_name)}"
                    f" ({_res(o['res_class'])},"
                    f" {proofs.get(o.get('proof') or '', '?')})"
                    if lang is None
                    else lang.tr("{0} sur {1} ({2}, {3})").format(
                        marked_term("commodity", o["commodity"], code),
                        _short(o.get("ring"), system_name),
                        f"RES {_mining_res_name(o['res_class'], code)}",
                        lang.tr(proofs[o["proof"]]) if o.get("proof") in proofs else "?",
                    )
                    for o in overlaps[:4]
                )
            )
    else:
        mine.p(
            RINGS_UNKNOWN
            if lang is None
            else Gap(
                lang.tr("Anneaux : inconnus (scan du système sur place, ou `emerit enrich`)"),
                RINGS_UNKNOWN.key,
                RINGS_UNKNOWN.annotations,
            )
        )
    if belts:
        mine.note(
            (
                "Ceintures de l'étoile, jamais un site : "
                if lang is None
                else lang.tr("Ceintures de l'étoile, jamais un site : ")
            )
            + ", ".join(
                f"{_short(b.get('ring'), system_name)} ({_class_label(b.get('class'))})"
                if lang is None
                else lang.tr("{0} ({1})").format(
                    _short(b.get("ring"), system_name),
                    marked_term("ring_class", b.get("class"), code) if b.get("class") else lang.tr("classe inconnue"),
                )
                for b in belts
            )
        )
    res_level = c.get("res_level")
    res_parts: list[str] = []
    if res_level:
        when = (
            (fmt_day(c.get("res_seen_at")) if c.get("res_seen_at") else "non daté")
            if lang is None
            else (_mining_day(c.get("res_seen_at"), lang) if c.get("res_seen_at") else lang.tr("non daté"))
        )
        res_parts.append(
            f"meilleur niveau connu {_res_name(res_level)} ({_source(c.get('res_source'))}, {when})"
            if lang is None
            else lang.tr("meilleur niveau connu {0} ({1}, {2})").format(
                _mining_res_name(res_level, code), _mining_source(c.get("res_source"), lang), when
            )
        )
    else:
        res_parts.append(
            "aucun signal ni liste ne l'atteste" if lang is None else lang.tr("aucun signal ni liste ne l'atteste")
        )
    counts = data.get("res_counts") or {}
    if counts.get("counts"):
        seen = ", ".join(
            f"{counts['counts'][k]} {_res_name(k)}"
            if lang is None
            else f"{counts['counts'][k]} {_mining_res_name(k, code)}"
            for k in RES_ORDER
            if counts["counts"].get(k)
        )
        res_parts.append(
            f"à ton dernier honk ({fmt_day(counts.get('at'))}) : {seen}"
            if lang is None
            else lang.tr("à ton dernier honk ({0}) : {1}").format(_mining_day(counts.get("at"), lang), seen)
        )
    dropped = any(
        source.get("kind") == "drop" for site in evidence.get("sites") or [] for source in site.get("sources") or []
    )
    if c.get("res_source") != "drop" and not dropped:
        res_parts.append(
            "anneau du RES non identifié : le drop depuis la supercroisière l'enregistre"
            if lang is None
            else lang.tr("anneau du RES non identifié : le drop depuis la supercroisière l'enregistre")
        )
    # en acquisition, le RES est celui d'ici (la chasse aux primes) : l'appui a ses sites dans le tableau
    mine.p(
        ("RES d'ici (chasse aux primes) : " if source else "RES : ") + " ; ".join(res_parts)
        if lang is None
        else (lang.tr("RES d'ici (chasse aux primes) : {0}") if source else lang.tr("RES : {0}")).format(
            lang.tr(" ; ").join(res_parts)
        )
    )
    # avec le tableau des anneaux (listes et drops par anneau) et les signaux du dernier honk, les preuves
    # détaillées ne diraient rien de plus
    details = list(evidence.get("res") or [])
    if rings:
        details = [] if counts.get("counts") else [p for p in details if p.get("kind") == "signal"]
    proofs = _res_proofs(details) if lang is None else _res_proofs(details, lang=lang, terms_code=code)
    if proofs:
        mine.note(
            "Preuves : " + " ; ".join(proofs)
            if lang is None
            else lang.tr("Preuves : {0}").format(lang.tr(" ; ").join(proofs))
        )
    bodies = [b for b in evidence.get("bodies") or [] if b.get("landable") or (b.get("mining_locations") or 0) > 0]
    if bodies:
        top_bodies = []
        for body in bodies[:4]:
            klass = (
                _body_class(body.get("class"))
                if lang is None
                else (
                    marked_term("body_class", body.get("class"), code)
                    if body.get("class")
                    else lang.tr("classe inconnue")
                )
            )
            locations = body.get("mining_locations")
            where = (
                (f"{locations} emplacements" if locations is not None else "emplacements inconnus")
                if lang is None
                else (
                    lang.ntr("{0} emplacement", "{0} emplacements", locations).format(locations)
                    if locations is not None
                    else lang.tr("emplacements inconnus")
                )
            )
            gravity = (
                (f", {body['gravity']:.2f} g" if body.get("gravity") is not None else "")
                if lang is None
                else (f", {lang.decimal(body['gravity'], 2)} g" if body.get("gravity") is not None else "")
            )
            top_bodies.append(f"{body.get('short') or body.get('name')} ({klass}, {where}{gravity})")
        mine.p(
            f"Corps posables (Rhino) : {c.get('landable_bodies') or len(bodies)} connus ; " + " ; ".join(top_bodies)
            if lang is None
            else lang.ntr(
                "Corps posables (Rhino) : {0} connu ; {1}",
                "Corps posables (Rhino) : {0} connus ; {1}",
                c.get("landable_bodies") or len(bodies),
            ).format(c.get("landable_bodies") or len(bodies), lang.tr(" ; ").join(top_bodies))
        )
    advice, gain = data.get("mixed_hold"), data.get("mixed_hold_gain")
    if advice and gain is not None and len(advice["best"]["commodities"]) > 1 and advice["gain"] >= float(gain):
        mine.p(
            mixed_hold_text(advice, system_name)
            if lang is None
            else mixed_hold_text(advice, system_name, lang=lang, terms_code=code)
        )
    elif advice is None and rules is not None and evidence.get("prospecting"):
        mine.note(
            tr("Conseil de soute mêlée indisponible : le lien entre prospections et sessions reste à confirmer.")
            if lang is None
            else lang.tr(
                "Conseil de soute mêlée indisponible : le lien entre prospections et sessions reste à confirmer."
            )
        )
    return mine


def mixed_hold_text(
    advice: Mapping[str, Any], system_name: str = "", *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """Compare the best mixed hold with a single mineral, showing prospect count and per-mineral cutoffs."""
    best, single = advice["best"], advice["single"]
    code = terms_code if terms_code is not None else lang.code if lang is not None else None

    def share(value: float | None) -> str:
        # sous un demi-point, tout caillou qui en porte se garde
        if value is None or float(value) < 0.5:
            return "à toute teneur" if lang is None else lang.tr("à toute teneur")
        return (
            "dès " + f"{float(value):.1f} %".replace(".", ",")
            if lang is None
            else lang.tr("dès {0}").format(lang.decimal(float(value), 1) + (" %" if lang.source else "%"))
        )

    keep = ", ".join(
        f"{_commodity(c)} {share(best['thresholds'].get(c))}"
        if lang is None
        else f"{marked_term('commodity', c, code)} {share(best['thresholds'].get(c))}"
        for c in best["commodities"]
    )
    alone = single["commodities"][0]
    trip = (
        (" (trajet non compté)" if advice.get("trip_seconds") is None else "")
        if lang is None
        else (lang.tr(" (trajet non compté)") if advice.get("trip_seconds") is None else "")
    )
    return (
        f"Soute mêlée conseillée sur {_short(advice['ring'], system_name) or advice['ring']} : garde un caillou de"
        f" {keep} (un caillou qui en porte plusieurs se juge sur leur somme) : ≈ {_num(best['merits_per_hour'])}"
        f" mérites/h, soute pleine en {best['mining_seconds'] / 60:.0f} min, boucle de"
        f" {best['loop_seconds'] / 60:.0f} min{trip}, contre ≈ {_num(single['merits_per_hour'])} en"
        f" {_commodity(alone)} seulement ({share(single['thresholds'].get(alone))}) ; estimé d'après tes"
        f" {advice['asteroids']} prospections de l'anneau et la loi de temps de tes sessions (confiance C)"
        if lang is None
        else lang.ntr(
            "Soute mêlée conseillée sur {0} : garde un caillou de {1}"
            " (un caillou qui en porte plusieurs se juge sur leur somme)"
            " : ≈ {2} mérites/h, soute pleine en {3} min, boucle de {4} min{5}"
            ", contre ≈ {6} en {7} seulement ({8})"
            " ; estimé d'après ta {9} prospection de l'anneau et la loi de temps de tes sessions (confiance C)",
            "Soute mêlée conseillée sur {0} : garde un caillou de {1}"
            " (un caillou qui en porte plusieurs se juge sur leur somme)"
            " : ≈ {2} mérites/h, soute pleine en {3} min, boucle de {4} min{5}"
            ", contre ≈ {6} en {7} seulement ({8})"
            " ; estimé d'après tes {9} prospections de l'anneau et la loi de temps de tes sessions (confiance C)",
            advice["asteroids"],
        ).format(
            _short(advice["ring"], system_name) or advice["ring"],
            keep,
            _num(best["merits_per_hour"], lang=lang),
            lang.decimal(best["mining_seconds"] / 60, 0),
            lang.decimal(best["loop_seconds"] / 60, 0),
            trip,
            _num(single["merits_per_hour"], lang=lang),
            marked_term("commodity", alone, code),
            share(single["thresholds"].get(alone)),
            advice["asteroids"],
        )
    )


def _per_ton(evidence: dict[str, Any], retained: tuple[Any, Any] | None = None) -> dict[str, float | None]:
    """Mérites par tonne de chaque marchandise d'après les options de l'évaluation (meilleures options et options
    par anneau) : la meilleure option utilisable ; None quand toutes ses options sont hors critères (demande,
    âge du relevé). La marchandise retenue (`retained`, marchandise et station) vaut ce que paie la vente retenue :
    une station qui rachète les drones sans détour peut passer devant une station mieux payée (minage d'acquisition,
    2 octobre 2026), et la fiche ne contredit pas l'évaluation."""
    out: dict[str, float | None] = {}
    chosen = next(
        (
            o
            for o in evidence.get("alternatives") or []
            if retained is not None
            and (o.get("commodity"), o.get("station")) == retained
            and o.get("usable")
            and o.get("merits_per_ton") is not None
        ),
        None,
    )
    pools = [evidence.get("alternatives") or []]
    pools.extend(entry.get("options") or [] for entry in (evidence.get("ring_options") or {}).values())
    for pool in pools:
        for option in pool:
            name = option.get("commodity")
            if not name:
                continue
            value = option.get("merits_per_ton")
            if option.get("usable") and value is not None:
                current = out.get(name)
                out[name] = float(value) if current is None or float(value) > current else current
            else:
                out.setdefault(name, None)
    if chosen is not None:
        out[str(chosen["commodity"])] = float(chosen["merits_per_ton"])
    return out


def _rejected_note(
    rejected: list[dict[str, Any]], *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    """Explain why the lower-ranked sale option was rejected."""
    groups: dict[str, dict[str, int]] = {}
    received_reasons: dict[str, Any] = {}
    for option in rejected:
        if lang is not None and option.get("reason"):
            received_reasons.setdefault(str(option["reason"]), option["reason"])
        prices = groups.setdefault(str(option.get("reason") or "raison non précisée"), {})
        name = str(option.get("commodity") or "?")
        prices[name] = max(prices.get(name, 0), int(option.get("sell_price") or 0))
    if not groups:
        return None
    parts = []
    for reason, prices in groups.items():
        ordered = sorted(prices.items(), key=lambda kv: -kv[1])
        if lang is None:
            parts.append(f"({reason}) : " + ", ".join(f"{_commodity(n)} {_num(p)} cr/t" for n, p in ordered))
        else:
            code = terms_code if terms_code is not None else lang.code
            why = (
                rank_prose.render(received_reasons.get(reason), rank_prose.RankProseContext(lang, code))
                if rank_prose.is_owned(received_reasons.get(reason))
                else lang.tr("motif (texte reçu) : {0}").format(reason)
                if reason in received_reasons
                else lang.tr("raison non précisée")
            )
            parts.append(
                lang.tr("({0}) : {1}").format(
                    why,
                    ", ".join(
                        lang.tr("{0} {1} cr/t").format(marked_term("commodity", n, code), lang.num(p))
                        for n, p in ordered
                    ),
                )
            )
    return (
        "Écartés " + (" ; " if lang is None else lang.tr(" ; ")).join(parts)
        if lang is None
        else lang.tr("Écartés {0}").format((N_(" ; ") if lang is None else lang.tr(" ; ")).join(parts))
    )


def _hidden_note(
    hidden: dict[str, Any],
    unreachable: list[dict[str, Any]],
    enabled: frozenset[str],
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str | None:
    """Ce que la table ne montre pas, et pourquoi : pad trop petit pour ton vaisseau, méthode non activée.

    Les deux viennent de ce que tu évalues (pad de ton vaisseau, méthodes de minage, dans « Ce que j'évalue » de
    l'écran Destinations) : rien ne disparaît en silence, la note dit ce qu'ils écartent et ce qu'il faudrait changer
    pour le voir.
    """
    parts: list[str] = []
    if hidden.get("pad"):
        floor = hidden.get("required_pad") or "?"
        parts.append(
            f"{hidden['pad']} acheteur(s) au pad trop petit pour ton vaisseau (pad ≥ {floor}, ton profil)"
            if lang is None
            else lang.ntr(
                "{0} acheteur au pad trop petit pour ton vaisseau (pad ≥ {1}, ton profil)",
                "{0} acheteurs au pad trop petit pour ton vaisseau (pad ≥ {1}, ton profil)",
                hidden["pad"],
            ).format(lang.num(hidden["pad"]), floor)
        )
    if hidden.get("fleet"):
        ui = lang or i18n.lang("fr")
        parts.append(
            ui.ntr(
                "{0} offre inaccessible avec les pads et les méthodes des vaisseaux comparés",
                "{0} offres inaccessibles avec les pads et les méthodes des vaisseaux comparés",
                hidden["fleet"],
            ).format(ui.num(hidden["fleet"]))
        )
    if unreachable:
        methods = sorted({m for g in unreachable for m in g["methods"]}, key=lambda m: m)
        names = ", ".join(
            _commodity(g["commodity"])
            if lang is None
            else marked_term("commodity", g["commodity"], terms_code if terms_code is not None else lang.code)
            for g in unreachable[:4]
        )
        rest = (
            (
                f" et {len(unreachable) - 4} autre(s)"
                if lang is None
                else lang.ntr(" et {0} autre", " et {0} autres", len(unreachable) - 4).format(
                    lang.num(len(unreachable) - 4)
                )
            )
            if len(unreachable) > 4
            else ""
        )
        how = ", ".join(
            METHOD_LABELS.get(m, m) if lang is None else lang.tr(METHOD_LABELS.get(m, m)) for m in methods
        ) or ("aucune" if lang is None else lang.tr("aucune"))
        parts.append(
            f"{names}{rest} : il faudrait {how}, méthode non activée"
            if lang is None
            else lang.tr("{0}{1} : il faudrait {2}, méthode non activée").format(names, rest, how)
        )
    if not parts:
        return None
    return (
        "Masqués : " + (" ; " if lang is None else lang.tr(" ; ")).join(parts) + "."
        if lang is None
        else lang.tr("Masqués : {0}.").format((N_(" ; ") if lang is None else lang.tr(" ; ")).join(parts))
    )


def _fleet_ship_name(option: Mapping[str, Any], lang: Lang, *, identify: bool = False) -> str:
    model = ship_name(option.get("model"))
    name = str(option.get("name") or "").strip()
    identity = option.get("ship_key")
    if not name and not identity and option.get("equipment") == "automatic":
        return lang.tr("Profil de référence")
    if not name and not model and option.get("equipment") == "custom":
        return lang.tr("Configuration déclarée")
    label = name or model or lang.tr("modèle inconnu")
    if name and model and name != model:
        label = lang.tr("{0} ({1})").format(name, model)
        if not identify:
            return label
    if option.get("ident"):
        return lang.tr("{0} · {1}").format(label, option["ident"])
    if isinstance(identity, (tuple, list)) and len(identity) == 4:
        return lang.tr("{0} · exemplaire {1}").format(label, identity[2])
    return label


def _ship_fit_text(option: Mapping[str, Any], lang: Lang) -> str:
    facts = []
    equipment = option.get("equipment")
    bay = option.get("equipment_source") == "compatible_hangar"
    if bay:
        facts.append(lang.tr("présence du véhicule à vérifier"))
    elif equipment == "proposed":
        facts.append(lang.tr("équipement à prévoir"))
    elif equipment == "observed":
        facts.append(lang.tr("équipement observé"))
    elif equipment == "pinned":
        facts.append(lang.tr("équipement daté"))
    elif equipment == "follow_latest":
        facts.append(lang.tr("équipement observé"))
    elif equipment == "custom":
        facts.append(lang.tr("configuration déclarée"))
    if option.get("at") and equipment != "proposed":
        facts.append(_mining_day(option["at"], lang))
    if option.get("capacity") is not None:
        cargo = lang.num(option["capacity"])
        if equipment == "proposed" and not bay:
            facts.append(lang.tr("{0} t avant rééquipement").format(cargo))
        else:
            facts.append(lang.tr("{0} t").format(cargo))
    if option.get("pad"):
        facts.append(lang.tr("pad {0}").format(option["pad"]))
    return " · ".join(facts)


def ranked_ship_label(candidate: Mapping[str, Any], *, lang: Lang | None = None, detail: bool = False) -> str | None:
    """Read only the ship attached to the activity that earned the displayed rate."""
    evidence = candidate.get("evidence") or {}
    by_activity = evidence.get("activity_ships")
    activity = candidate.get("best_activity")
    option = by_activity.get(activity) if isinstance(by_activity, Mapping) else None
    if (
        not isinstance(option, Mapping)
        or candidate.get("status") == "exclu"
        or candidate.get("merits_per_hour_est") is None
    ):
        return None
    return activity_ship_label(option, lang or i18n.interface(), detail=detail)


def activity_ship_label(option: Mapping[str, Any], lang: Lang, *, detail: bool) -> str:
    """Name the captured ship and its fit for a single evaluated activity."""
    label = _fleet_ship_name(option, lang, identify=detail)
    if detail:
        return " · ".join(part for part in (label, _ship_fit_text(option, lang)) if part)
    return label


SHIP_RATE_REASONS = {
    "effect_ineligible": N_("La règle ne prévoit pas de mérites pour cette activité dans cet état Powerplay."),
    "method_unavailable": N_("méthode indisponible avec cet équipement"),
    "pad_unknown": N_("pad de la coque inconnu"),
    "useful_capacity_unknown": N_("soute utile inconnue"),
    "useful_capacity_zero": N_("aucune place en soute"),
    "no_accessible_station": N_("aucune station compatible connue"),
    "no_sale": N_("aucune vente compatible connue"),
    "configuration_unavailable": N_("équipement indisponible"),
    "reserves_exceed_capacity": N_("réserves supérieures à la soute"),
    "rate_unavailable": N_("débit non chiffré"),
}
SHIP_RATE_BASES = {
    "model_tools": N_("même modèle et mêmes outils"),
    "same_tools": N_("mêmes outils sur une autre coque"),
    "tool_family": N_("outillage comparable"),
    "sparse_same_tools": N_("peu de mesures avec les mêmes outils"),
    "sparse_tool_family": N_("peu de mesures avec un outillage comparable"),
    "mixed_sessions": N_("sessions avec différents outils"),
    "vehicle_sessions": N_("sessions au sol"),
    "no_sessions": N_("aucune session comparable"),
}


def _combined_cargo_reason(option):
    activities = option["activities"]
    if power_loops.TRANSPORT not in activities or power_loops.FLOOD not in activities:
        return "separate_assignments"
    for key in (power_loops.TRANSPORT, power_loops.FLOOD):
        if reason := activities[key].get("reason"):
            return reason
    transport = activities[power_loops.TRANSPORT].get("plan") or {}
    units, capacity = transport.get("powerplay_units"), option.get("capacity")
    if units is not None and capacity is not None and units >= capacity - 1e-8:
        return "reports_fill_hold"
    return "no_combined_purchase"


def _cargo_fleet_section(evidence, lang: Lang, code: str | None) -> Section | None:
    """Show competing ships' rates and the purchase corresponding to each quoted rotation."""
    reasons = {
        **SHIP_RATE_REASONS,
        "range_unknown": N_("portée à préciser"),
        "loaded_range_reference_missing": N_("charge de référence à préciser"),
        "travel_time_unknown": N_("durée du trajet inconnue"),
        "no_origin": N_("aucun système de départ connu"),
        "no_accessible_origin": N_("aucun départ avec un pad compatible"),
        "route_unknown": N_("durée du trajet inconnue"),
        "quota_unknown": N_("quota de marchandises inconnu"),
        "no_target_quote": N_("aucun bien coté au prix requis à destination"),
        "no_flood_route": N_("achat ou trajet à vérifier"),
        "acquisition_range": N_("aucun système d’appui à portée"),
        "acquisition_conflict": N_("la cible doit être en conflit"),
        "stronghold_carrier": N_("activité annulée dans ce système"),
        "separate_assignments": N_("affectations sur des configurations différentes"),
        "reports_fill_hold": N_("soute remplie par les marchandises Powerplay"),
        "no_combined_purchase": N_("aucun achat chiffré au départ de cette livraison"),
    }
    options = [item for item in evidence.get("cargo_ship_options") or () if isinstance(item, Mapping)]
    keys = [
        key
        for key in (power_loops.TRANSPORT, power_loops.FLOOD, power_loops.COMBINED)
        if any(key in option.get("activities", {}) for option in options)
    ]
    if not keys:
        return None
    rows = []
    for option in options:
        ship = _fleet_ship_name(option, lang, identify=True)
        fit = " · ".join(
            value
            for value in (
                lang.tr("{0} t").format(lang.num(option["capacity"])) if option.get("capacity") is not None else None,
                lang.tr("pad {0}").format(option["pad"]) if option.get("pad") else None,
            )
            if value
        )
        row = [" · ".join(filter(None, (ship, fit)))]
        rates = []
        for key in keys:
            estimate = option.get("activities", {}).get(key) or {}
            rate = estimate.get("merits_per_hour")
            if rate is None:
                reason_key = estimate.get("reason")
                if not estimate and key == power_loops.COMBINED:
                    reason_key = _combined_cargo_reason(option)
                reason = reasons.get(reason_key)
                row.append(lang.tr(reason) if reason else "—")
                continue
            rates.append(rate)
            text = lang.tr("{0} · {1}").format(fmt_merits(rate, lang=lang), estimate.get("confidence") or "?")
            if estimate.get("selected"):
                text = lang.tr("{0} · retenu").format(text)
            elif estimate.get("avoided"):
                text = lang.tr("{0} · écarté").format(text)
            plan = estimate.get("plan") or {}
            if key == power_loops.TRANSPORT and plan.get("powerplay_units") is not None:
                text += " · " + lang.tr("≈ {0} unités Powerplay par rotation").format(lang.num(plan["powerplay_units"]))
                if plan.get("origin_pad_status") == "unknown":
                    text += " · " + lang.tr("pad à confirmer à {0}").format(plan.get("origin_system") or "?")
            if all(
                plan.get(field) is not None
                for field in ("commodity", "buy_station", "sell_station", "goods_tons", "purchase_cost")
            ):
                amount = plan["goods_tons"]
                text += " · " + lang.tr("{1} · {0} t à {2} pour {3} cr par rotation, vente à {4}").format(
                    lang.num(amount) if float(amount).is_integer() else lang.decimal(amount),
                    marked_term("commodity", plan["commodity"], code),
                    plan["buy_station"],
                    lang.num(plan["purchase_cost"]),
                    plan["sell_station"],
                )
                if "buy_stock" in plan and plan["buy_stock"] is None:
                    text += " · " + lang.tr("stock à confirmer")
            row.append(text)
        rows.append((max(rates, default=-1), row))
    section = Section(lang.tr("Transport par vaisseau (mérites/h)"), key="cargo_fleet")
    section.table(
        Table(
            (lang.tr("Vaisseau"), *(marked_term("activity", key, code, short=True) for key in keys)),
            [row for _, row in sorted(rows, key=lambda item: (-item[0], item[1][0]))],
            key="cargo_ship_options",
        )
    )
    return section


def ship_tool_labels(counts: Sequence[Sequence[Any]], lang: Lang, name_of: Callable[[str], str]) -> list[str]:
    """Name and count physical tools, keeping hull measurements and proposed fits comparable."""
    labels = []
    for signature, count in counts:
        for family, size in parse_tool_signature(signature):
            name = name_of(family)
            if size:
                name = lang.tr("{0} ({1})").format(name, lang.tr(TOOL_SIZE_LABELS.get(size, size)))
            labels.append(lang.tr("{0} × {1}").format(count, name) if count is not None else name)
    return labels


def mining_outfit_tools(option: Mapping[str, Any], lang: Lang, code: str | None, *, short: bool = False) -> list[str]:
    """Name the tools recorded for one mining outfit, including older uncounted tools."""
    counts = option.get("tool_counts")
    if not counts:
        tools = option.get("tools")
        counts = [(tool, None) for tool in tools.split("+") if tool] if isinstance(tools, str) else []
    if not isinstance(counts, (list, tuple)) or any(
        not isinstance(item, (tuple, list))
        or len(item) != 2
        or not isinstance(item[0], str)
        or (item[1] is not None and (type(item[1]) is not int or item[1] <= 0))
        for item in counts
    ):
        return []
    return ship_tool_labels(counts, lang, lambda key: marked_term("mining_tool", key, code, short=short))


def mining_rate_basis(option: Mapping[str, Any], lang: Lang) -> str:
    """Describe which measured loadouts supplied the throughput for this estimate."""
    basis = SHIP_RATE_BASES.get(str(option.get("throughput_basis") or ""))
    if not basis:
        return ""
    models = option.get("throughput_donors")
    donors = (
        ", ".join(ship_name(key) for key in models if isinstance(key, str) and key)
        if isinstance(models, (list, tuple))
        else ""
    )
    return lang.tr("{0} ({1})").format(lang.tr(basis), donors) if donors else lang.tr(basis)


def ground_placement_text(value: Any, nominal: float | None, lang: Lang, *, compact: bool = False) -> str:
    """Show the recorded endpoints for this ship and sale. Keep the sorting assumption explicit."""
    data = recorded_ground_placement(value, nominal)
    if data is None:
        return ""
    if data["low_rigs"] == data["high_rigs"]:
        rigs = lang.ntr("{0} foreuse", "{0} foreuses", data["low_rigs"]).format(lang.num(data["low_rigs"]))
    else:
        rigs = lang.tr(N_("{0}–{1} foreuses")).format(lang.num(data["low_rigs"]), lang.num(data["high_rigs"]))
    rates = ""
    if data.get("low_rate") is not None and data["low_rigs"] != data["high_rigs"]:
        rates = lang.tr(N_("{0}–{1}")).format(lang.num(data["low_rate"]), lang.num(data["high_rate"]))
    if compact:
        return rates or rigs
    interval = (
        lang.tr(N_("{0} mérites/h avec {1}")).format(rates, rigs)
        if rates
        else lang.tr(N_("Scénarios de placement avec {0}")).format(rigs)
    )
    rank = data["rank_rigs"]
    if data.get("conditional"):
        return (
            lang.tr(N_("{0}. Le minerai reste à trouver sur ce corps.")).format(interval)
            + " "
            + lang.tr(N_("Le tri retient le scénario bas."))
        )
    if rank == 1:
        return lang.tr(N_("{0}. Le tri suppose une foreuse.")).format(interval)
    number = lang.num(rank) if float(rank).is_integer() else lang.decimal(rank)
    return lang.tr(N_("{0}. Le tri utilise un débit équivalent à {1} foreuses.")).format(interval, number)


def _fleet_comparison(section: Section, evidence: Mapping[str, Any], lang: Lang, code: str | None) -> None:
    options = evidence.get("mining_ship_options") or ()
    if not options:
        return
    rows = []
    highlighted = set()
    winner = (evidence.get("activity_ships") or {}).get(MINING_ACTIVITY) or {}
    for option in options:
        if not isinstance(option, Mapping):
            continue
        rate = option.get("merits_per_hour")
        if rate is not None and winner.get("fingerprint") and winner["fingerprint"] == option.get("fingerprint"):
            highlighted.add(len(rows))
        station = option.get("station")
        commodity = option.get("commodity")
        price = option.get("sell_price")
        quote = option.get("quote") or {}
        quoted_price = _price_text(quote, lang=lang, terms_code=code) if quote else None
        sale = " · ".join(
            value
            for value in (
                marked_term("commodity", commodity, code) if commodity else None,
                quoted_price or (lang.tr("{0} cr/t").format(lang.num(price)) if price is not None else None),
                station,
            )
            if value
        )
        if option.get("source_system"):
            sale = lang.tr("Extraction à {0} · {1}").format(option["source_system"], sale or "—")
        route = [sale] if sale else []
        if quote:
            route.extend(mining_quote_dates(quote, lang))
        trip = option.get("local_trip")
        if isinstance(trip, Mapping) and trip.get("seconds") is not None:
            duration = lang.decimal(trip["seconds"] / 60)
            route.append(lang.tr("Vente et retour ≈ {0} min").format(duration))
            donors = ", ".join(ship_name(key) for key in trip.get("models") or () if key)
            if donors:
                route.append(lang.tr("Trajet de référence · {0}").format(donors))
        if option.get("loop_share") is not None:
            route.append(lang.tr("{0} du temps en minage").format(lang.pct(option["loop_share"])))
        elif rate is not None and option.get("method") in ASTEROID_METHODS:
            route.append(lang.tr("trajet non chiffré"))
        method = option.get("method")
        gear = [lang.tr(METHOD_LABELS[method])] if method in METHOD_LABELS else []
        gear.extend(mining_outfit_tools(option, lang, code, short=True))
        throughput = option.get("throughput")
        if throughput is not None:
            gear.append(lang.tr("{0} t/h").format(lang.num(round(throughput))))
            if basis := mining_rate_basis(option, lang):
                gear.append(basis)
        reason = SHIP_RATE_REASONS.get(option.get("reason")) if isinstance(option.get("reason"), str) else None
        expected = (
            lang.tr("{0} · {1}").format(fmt_merits(rate, lang=lang), option.get("confidence") or "?")
            if rate is not None
            else lang.tr(reason or N_("Estimation indisponible"))
        )
        scenarios = ground_placement_text(option.get("ground_placement"), rate, lang)
        rows.append(
            [
                _fleet_ship_name(option, lang, identify=True),
                " · ".join(part for part in (_ship_fit_text(option, lang), ", ".join(gear)) if part) or "—",
                " · ".join(route) or "—",
                " · ".join(filter(None, (expected, scenarios))),
            ]
        )
    if rows:
        section.strong(lang.tr("Vaisseaux comparés pour le minage"))
        section.table(
            Table(
                (lang.tr("Vaisseau"), lang.tr("Montage et débit"), lang.tr("Vente"), lang.tr("Mérites/h")),
                rows,
                numeric=frozenset({3}),
                highlight=frozenset(highlighted),
                key="mining_ship_options",
            )
        )


def mining_ship_text(
    evidence: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None
) -> str | None:
    """Explain the selected hold and methods, and show a discrepancy when the stored mining outfit differs."""
    if evidence.get("mining_ship_options"):
        return None
    ship = evidence.get("mining_ship")
    if not isinstance(ship, Mapping) or not ship.get("name"):
        return None
    name, tons = str(ship["name"]), ship.get("capacity")
    families = [part.rpartition("_")[0] or part for part in str(ship.get("tools") or "").split("+") if part]
    gear = " + ".join(
        marked_term("mining_tool", family, short=True, inline=True)
        if lang is None
        else marked_term(
            "mining_tool", family, terms_code if terms_code is not None else lang.code, short=True, inline=True
        )
        for family in families
    )
    gear = f", {gear}" if gear else ""
    when = f", {fmt_day(str(ship['at']), lang=lang)}" if ship.get("at") else ""
    who = f"{name}{gear}{when}"
    capacity, source = evidence.get("mining_capacity"), evidence.get("capacity_source")
    parts: list[str] = []
    if source == "réglage" and isinstance(tons, int) and tons and capacity != tons:
        parts.append(
            f"soute de minage réglée à {capacity} t, ton dernier vaisseau de minage ({who}) en emporte {tons}"
            if lang is None
            else lang.tr("soute de minage réglée à {0} t, ton dernier vaisseau de minage ({1}) en emporte {2}").format(
                lang.num(capacity), who, lang.num(tons)
            )
        )
    elif source == "minage" and isinstance(tons, int) and tons:
        parts.append(
            f"soute de {tons} t de ton dernier vaisseau de minage ({who}), rien n'étant réglé"
            if lang is None
            else lang.tr("soute de {0} t de ton dernier vaisseau de minage ({1}), rien n'étant réglé").format(
                lang.num(tons), who
            )
        )
    allowed = [str(m) for m in ship.get("methods") or []]
    wanted = [str(m) for m in evidence.get("mining_methods") or [] if m in ASTEROID_METHODS]
    if allowed:
        missing = [m for m in wanted if m not in allowed]
        extra = [m for m in allowed if m not in wanted]
        if missing:
            parts.append(
                f"{', '.join(METHOD_LABELS.get(m, m) for m in missing)} réglé(s), que l'outillage de ce vaisseau ne"
                " permet pas"
                if lang is None
                else lang.tr("méthodes réglées non permises par l'outillage de ce vaisseau : {0}").format(
                    ", ".join(lang.tr(METHOD_LABELS.get(m, m)) for m in missing)
                )
            )
        if extra:
            parts.append(
                f"son outillage permet aussi : {', '.join(METHOD_LABELS.get(m, m) for m in extra)}"
                if lang is None
                else lang.tr("son outillage permet aussi : {0}").format(
                    ", ".join(lang.tr(METHOD_LABELS.get(m, m)) for m in extra)
                )
            )
    if not parts:
        return None
    text = (" ; " if lang is None else lang.tr(" ; ")).join(parts)
    tail = (
        (
            " Ton réglage reste celui du calcul (« Modifier ▾ » de l'écran Destinations)."
            if lang is None
            else lang.tr(" Ton réglage reste celui du calcul (« Modifier ▾ » de l'écran Destinations).")
        )
        if source == "réglage"
        else ""
    )
    return text[0].upper() + text[1:] + "." + tail


def market_selection_words(facts: Mapping[str, Any] | None, *, lang: Lang | None = None) -> dict[str, str] | None:
    """Compose local choice provenance from structured facts, without exposing technical identifiers."""
    ui = lang or i18n.interface()
    facts = facts or {}
    ids = facts.get("ids") or []
    count = len(ids)
    if not count:
        return None
    text = ui.ntr("sans {0} marché", "sans {0} marchés", count).format(count)
    names = [str(name) for name in facts.get("names") or [] if name]
    unknown = facts.get("unknown_count")
    details = []
    if names:
        details.append(ui.tr("Marchés écartés : {0}.").format(", ".join(names)))
    if isinstance(unknown, int) and unknown > 0:
        details.append(
            ui.ntr("{0} marché écarté sans nom connu.", "{0} marchés écartés sans nom connu.", unknown).format(unknown)
        )
    details.append(
        ui.tr("Ce choix s'applique aux prix proposés et au classement local. Les ventes passées restent inchangées.")
    )
    return {"text": text, "tip": "\n".join(details)}


def activity_market_selection_words(score: Mapping[str, Any], *, lang: Lang | None = None) -> dict[str, str] | None:
    """Identify excluded offers at relevant loop origins, separately from the sale target."""
    ui = lang or i18n.interface()
    origins = {
        facts.get("system_address"): facts
        for facts in score.get("market_selections") or []
        if isinstance(facts, Mapping) and facts.get("role") == "origin" and facts.get("ids")
    }
    count = sum(len(facts["ids"]) for facts in origins.values())
    if not count:
        return None
    details = []
    for facts in origins.values():
        words = market_selection_words(facts, lang=lang)
        if words:
            details.append(
                ui.tr("Au départ {0} : {1}").format(facts.get("system_name") or ui.tr("nom inconnu"), words["tip"])
            )
    return {
        "text": ui.ntr("sans {0} marché au départ", "sans {0} marchés au départ", count).format(count),
        "tip": "\n".join(details),
    }


def activity_detail(score: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Keep full loop provenance local and compose it at display time."""
    value = score.get("detail") or ""
    detail = (
        rank_prose.render(value, rank_prose.RankProseContext(lang, terms_code or terms.current()))
        if lang is not None and rank_prose.is_owned(value)
        else str(value)
    )
    restriction = activity_market_selection_words(score, lang=lang)
    return detail + "\n" + restriction["tip"] if restriction else detail


def _selling_heading(excluded: bool, blocked: bool, lang: Lang) -> str:
    """Qualify the retained quote without changing the evaluation's conditions."""
    if excluded:
        return lang.tr("Meilleur ordre connu, pour mémoire (système écarté, aucun mérite compté) : ")
    if blocked:
        return lang.tr("Meilleur ordre connu, pour mémoire (minage sans mérite ici, aucun mérite compté) : ")
    return lang.tr("Retenue par l'évaluation : ")


def _selling_adjusted_price_text(info: Mapping[str, Any], *, lang: Lang, terms_code: str) -> str:
    """Keep a partial received decay card unknown without changing the price owner."""
    if not info.get("state") and info.get("age_hours") is None:
        return _price_text({"sell_price": info.get("price"), "price_decay": info}, lang=lang, terms_code=terms_code)
    return expected_price_text(info, ui_lang=lang, terms_code=terms_code)


def sale_quote_is_indicative(candidate: Mapping[str, Any], evidence: Mapping[str, Any]) -> bool:
    """Qualify a received sale quote without treating it as an admitted loop."""
    if "mining_basket_receipt" not in evidence:
        return True
    merit = candidate.get("merit_score") or {}
    activities = candidate.get("activity_scores") or []
    if not isinstance(merit, Mapping) or not isinstance(activities, (list, tuple)):
        return True
    if any(not isinstance(activity, Mapping) for activity in activities):
        return True
    if not _mining_receipt_is_well_formed(
        evidence, mining_receipt_reference_rate(activities, merit), allow_partial=True
    ):
        return True
    receipt = evidence["mining_basket_receipt"]
    return (
        receipt.get("score_merits_per_hour") is None
        or not all(mining_decision_available(activity) for activity in activities)
        or receipt.get("branch") == "historical"
    )


def _selling_section(
    data: dict[str, Any],
    c: dict[str, Any],
    evidence: dict[str, Any],
    system_name: str,
    now: datetime,
    rules: GameRules | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Section:
    """Ce qui se vend ici : la vente retenue par l'évaluation en tête, puis chaque marchandise présente avec ses
    mérites par tonne et ses acheteurs (une seule table : les options de l'évaluation sont les mêmes ordres)."""
    acquisition = bool(evidence.get("acquisition_source"))
    translate = lang.tr if lang is not None else lambda text: text
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    sell = Section(
        translate(N_("Où vendre ici le minerai de l'appui"))
        if acquisition
        else translate(N_("Où vendre ce qui est ici")),
        key="selling",
    )
    restriction = (
        market_selection_words(data.get("market_selection"))
        if lang is None
        else market_selection_words(data.get("market_selection"), lang=lang)
    )
    if restriction:
        sell.strong(BlockText(restriction["text"], "selling_restriction"))
        sell.note(BlockText(restriction["tip"], "selling_restriction_detail"))
    options = evidence.get("alternatives") or []
    unresolved = [o for o in options if o.get("method_unknown") and (o.get("sell_price") or 0) > 0]
    # The options inherit the penalty level of the calibrated law. Apply the system's score multiplier
    # to report its local payout.
    scale = float(((c.get("merit_score") or {}).get("penalty") or {}).get("value") or 1.0)
    # un système exclu ne paie rien qu'Emerit puisse compter : ses ordres restent, pour mémoire, sans mérites ; de
    # même quand le minage est annulé ici (carrier forteresse, acquisition) sans que le système soit écarté
    excluded = c.get("status") == "exclu"
    blocked = mining_block(c)
    retained = (c.get("best_commodity"), c.get("best_station")) if c.get("best_station") else None
    per_ton = (
        {}
        if excluded or blocked
        else {k: None if v is None else v * scale for k, v in _per_ton(evidence, retained).items()}
    )
    if excluded:
        heading = "Meilleur ordre connu, pour mémoire (système écarté, aucun mérite compté) : "
    elif blocked:
        heading = "Meilleur ordre connu, pour mémoire (minage sans mérite ici, aucun mérite compté) : "
    else:
        heading = "Retenue par l'évaluation : "
    if not excluded and not blocked and sale_quote_is_indicative(c, evidence):
        heading = N_("Option de vente indicative : ")
    best = next(
        (o for o in options if retained is not None and (o.get("commodity"), o.get("station")) == retained),
        next((o for o in options if o.get("commodity") == c.get("best_commodity")), None),
    )
    by_name = {s.get("station_name"): s for s in evidence.get("stations") or []}
    if c.get("best_commodity") and best is not None:
        line = (
            _option_line(best, now, system_name, by_name.get(best.get("station")))
            if lang is None
            else _option_line(best, now, system_name, by_name.get(best.get("station")), lang=lang, terms_code=code)
        )
        value = per_ton.get(best["commodity"])
        if value is not None:
            line += (
                f" ; ≈ {value:.0f} mérites/t" if lang is None else lang.tr(" ; ≈ {0} mérites/t").format(lang.num(value))
            )
        sell.strong(
            BlockText(
                (
                    heading
                    if lang is None
                    else lang.tr(heading)
                    if heading == "Option de vente indicative : "
                    else _selling_heading(excluded, bool(blocked), lang)
                )
                + line,
                "selling_retained",
            )
        )
    elif c.get("best_commodity"):
        sell.strong(
            BlockText(
                f"{heading}{_commodity(c['best_commodity'])} {_num(c['best_sell_price'])} cr/t,"
                f" {c['best_station']} ({c['best_station_pad']}),"
                f" {_age(now, c.get('best_price_observed_at'), future_unknown=True)}"
                if lang is None
                else lang.tr("{0}{1} {2} cr/t, {3} ({4}), {5}").format(
                    lang.tr(heading)
                    if heading == "Option de vente indicative : "
                    else _selling_heading(excluded, bool(blocked), lang),
                    marked_term("commodity", c["best_commodity"], code),
                    lang.num(c.get("best_sell_price")),
                    c.get("best_station") or lang.tr("station inconnue"),
                    c.get("best_station_pad") or "?",
                    _age(now, c.get("best_price_observed_at"), lang=lang, future_unknown=True),
                ),
                "selling_retained",
            )
        )
    elif not unresolved:
        sell.p(
            NO_ORDER
            if lang is None
            else Gap(
                lang.tr("Aucun ordre exploitable connu : rien à retenir pour l'évaluation."),
                NO_ORDER.key,
                NO_ORDER.annotations,
            )
        )
    enabled = frozenset(str(m) for m in evidence.get("mining_methods") or [])
    # la soute de l'évaluation (réglage « Soute de minage », sinon ton dernier vaisseau de minage, sinon le
    # vaisseau courant) : ce que paie ta soute ordonne les acheteurs ; elle se vend entière au prix affiché tant que
    # le fichier de règles ne dit pas que la demande borne la vente (`[market] demand_limits_sale`)
    capacity = next(
        (evidence[k] for k in ("mining_capacity", "cargo_capacity") if isinstance(evidence.get(k), int)), None
    )
    limits = rules.state_prices.demand_limits_sale if rules is not None else False
    groups = buyer_groups(data.get("buyers") or [], capacity, retained, limits)
    # les marchandises évaluées et les hotspots toujours ; les autres (teneurs anecdotiques, a priori) par prix,
    # jusqu'à MAX_SALE_ROWS lignes, le reste en une note
    # ce qu'aucune méthode activée n'atteint ici n'a rien à faire dans la table : les cases de
    # l'onglet candidats tiennent lieu de filtre, et la note dit ce qu'elles écartent
    # la marchandise retenue reste en table, surlignée, même si la fiche ne voit pas comment l'atteindre :
    # l'évaluation l'a retenue avec une méthode activée, la masquer contredirait la ligne ci-dessus
    unreachable = [
        g
        for g in groups
        if enabled
        and not (set(g["methods"]) & enabled)
        and not any(f.get("method_unknown") for f in g["presence"])
        and g["commodity"] != c.get("best_commodity")
    ]
    groups = [g for g in groups if g not in unreachable]
    shown = [
        g for g in groups if g["commodity"] in per_ton or g["tier"] == 1 or g["commodity"] == c.get("best_commodity")
    ]
    others = sorted((g for g in groups if g not in shown), key=lambda g: -hold_value(g["buyers"][0], capacity, limits))
    while others and len(shown) < MAX_SALE_ROWS:
        shown.append(others.pop(0))
    groups = sorted(shown, key=lambda g: (g["tier"], -hold_value(g["buyers"][0], capacity, limits), g["commodity"]))
    represented = {(g["commodity"], buyer.get("station")) for g in groups for buyer in g["buyers"]}
    unresolved = [o for o in unresolved if (o.get("commodity"), o.get("station")) not in represented]
    if groups:
        rows = []
        for group in groups:
            name = group["commodity"]
            if name in per_ton:
                merits = (
                    translate(N_("hors critères"))
                    if per_ton[name] is None
                    else f"{per_ton[name]:.0f}"
                    if lang is None
                    else lang.num(per_ton[name])
                )
            else:
                merits = "-"
            first = (
                _buyer_text(group["buyers"][0], now)
                if lang is None
                else _buyer_text(group["buyers"][0], now, lang=lang, terms_code=code)
            )
            rows.append(
                [
                    _commodity(name) if lang is None else marked_term("commodity", name, code),
                    merits,
                    _presence_text(group["presence"], system_name, enabled)
                    if lang is None
                    else _presence_text(group["presence"], system_name, enabled, lang=lang, terms_code=code),
                    _methods_text(
                        group["methods"],
                        enabled,
                        unknown=any(f.get("method_unknown") for f in group["presence"]),
                        unverified=group.get("unverified_methods", ()),
                        **({"lang": lang} if lang is not None else {}),
                    ),
                    first,
                    _others_text(group["buyers"][1:], now)
                    if lang is None
                    else _others_text(group["buyers"][1:], now, lang=lang, terms_code=code),
                ]
            )
        sell.table(
            Table(
                (
                    translate(N_("Marchandise")),
                    translate(N_("Mérites/t")),
                    translate(N_("Présence à l'appui")) if acquisition else translate(N_("Présence ici")),
                    translate(N_("Méthode")),
                    translate(N_("Meilleur acheteur")),
                    translate(N_("Autres acheteurs")),
                ),
                rows,
                numeric=frozenset({1}),
                strong=frozenset({4}),
                highlight=frozenset(
                    i for i, group in enumerate(groups) if group["commodity"] == c.get("best_commodity")
                ),
                key="selling_commodities",
            )
        )
        if scale != 1.0 and not excluded and not blocked and not penalties_apply(c):
            # hors sape, le multiplicateur n'est pas une pénalité du système : la loi, calée sur tes ventes de
            # sape, revient au niveau sans pénalité
            factor = f"×{scale:.2f}".replace(".", ",")
            sell.note(
                "Mérites/t : pénalités de déstabilisation sans objet ici, loi ramenée au niveau sans pénalité"
                f" ({factor},"
                " comme dans le score)."
                if lang is None
                else lang.tr(
                    "Mérites/t : loi ramenée au niveau sans pénalité pour cette évaluation (×{0}, comme dans le score)."
                ).format(lang.decimal(scale, digits=2))
            )
        elif scale != 1.0 and not excluded and not blocked:
            sell.note(
                f"Mérites/t : pénalités SSP/BFP de ce système comprises (×{scale:.2f}".replace(".", ",")
                + ", comme dans le score)."
                if lang is None
                else lang.tr("Mérites/t : facteur retenu dans cette évaluation (×{0}, comme dans le score).").format(
                    lang.decimal(scale, digits=2)
                )
            )
    elif evidence.get("stations") and not unresolved:
        sell.p(
            NO_BUY_ORDER
            if lang is None
            else Gap(
                lang.tr("Aucun ordre d'achat connu ici pour ce qui est présent dans le système (`emerit markets`)."),
                NO_BUY_ORDER.key,
                NO_BUY_ORDER.annotations,
            )
        )
    if unresolved:
        sell.note(translate(N_("Exemples d'ordres relevés ; site ou méthode de minage à confirmer :")))
        for option in unresolved[:3]:
            name = (
                _commodity(option["commodity"]) if lang is None else marked_term("commodity", option["commodity"], code)
            )
            price = _price_text(option, now) if lang is None else _price_text(option, now, lang=lang, terms_code=code)
            station = option.get("station") or ("station inconnue" if lang is None else lang.tr("station inconnue"))
            age = (
                _age(now, option.get("confirmed_at") or option.get("observed_at"), future_unknown=True)
                if lang is None
                else _age(now, option.get("confirmed_at") or option.get("observed_at"), lang=lang, future_unknown=True)
            )
            status = (
                ""
                if option.get("market_usable")
                else " (hors critères)"
                if lang is None
                else lang.tr(" (hors critères)")
            )
            line = (
                f"{name} — {price}, {station}, {age}{status}"
                if lang is None
                else lang.tr("{0} — {1}, {2}, {3}{4}").format(name, price, station, age, status)
            )
            sell.note(line)
        if len(unresolved) > 3:
            sell.note(
                f"… et {len(unresolved) - 3} autre(s) ordre(s)"
                if lang is None
                else lang.tr("… et {0} autre(s) ordre(s)").format(lang.num(len(unresolved) - 3))
            )
    if others:
        more = (
            (
                f" … ({len(others) - MAX_FOLDED} de plus)"
                if lang is None
                else lang.tr(" … ({0} de plus)").format(lang.num(len(others) - MAX_FOLDED))
            )
            if len(others) > MAX_FOLDED
            else ""
        )
        others = others[:MAX_FOLDED]
        sell.note(
            "Aussi présents et achetés ici : "
            + ", ".join(f"{_commodity(g['commodity'])} {_num(g['buyers'][0].get('sell_price'))} cr/t" for g in others)
            + more
            if lang is None
            else lang.tr("Aussi présents et achetés ici : {0}{1}").format(
                ", ".join(
                    lang.tr("{0} {1} cr/t").format(
                        marked_term("commodity", g["commodity"], code), lang.num(g["buyers"][0].get("sell_price"))
                    )
                    for g in others
                ),
                more,
            )
        )
    adjusted = evidence.get("state_prices") or []
    if adjusted:
        price_note = N_("Prix de vente estimés et relevés utilisés : {0}{1}")
        if lang is None:
            details = " ; ".join(
                f"{a['station']}, {_commodity(a['commodity'])} : {expected_price_text(a)}" for a in adjusted[:3]
            )
            extra = f" ; et {len(adjusted) - 3} autre(s)" if len(adjusted) > 3 else ""
            sell.note(price_note.format(details, extra))
        else:
            details = lang.tr(" ; ").join(
                lang.tr("{0}, {1} : {2}").format(
                    a.get("station") or lang.tr("station inconnue"),
                    marked_term("commodity", a["commodity"], code),
                    _selling_adjusted_price_text(a, lang=lang, terms_code=code),
                )
                for a in adjusted[:3]
            )
            extra = (
                lang.ntr(" ; et {0} autre", " ; et {0} autres", len(adjusted) - 3).format(lang.num(len(adjusted) - 3))
                if len(adjusted) > 3
                else ""
            )
            sell.note(lang.tr(price_note).format(details, extra))
    if any(s.get("is_carrier") for s in evidence.get("stations") or []):
        ui = lang or i18n.lang("fr")
        sell.note(
            ui.tr(
                "Un porte-vaisseaux est signalé ici. Selon le fichier de règles chargé, le minerai "
                "déposé dans sa cale puis repris reste admissible aux mérites."
            )
            if rules is not None and rules.mining_rules.carrier_transfer_keeps_merits
            else ui.tr(
                "Un porte-vaisseaux est signalé ici. Vends le minerai depuis le vaisseau qui l’a "
                "extrait. Lors d’une vente observée, le minerai déposé dans la cale du porte-vaisseaux "
                "puis repris n’a rapporté aucun mérite."
            )
        )
    masked = (
        _hidden_note(data.get("hidden_buyers") or {}, unreachable, enabled)
        if lang is None
        else _hidden_note(data.get("hidden_buyers") or {}, unreachable, enabled, lang=lang, terms_code=code)
    )
    if masked:
        sell.note(masked)
    ship = mining_ship_text(evidence) if lang is None else mining_ship_text(evidence, lang=lang, terms_code=code)
    if ship:
        sell.note(ship)
    rejected = (
        _rejected_note(evidence.get("rejected") or [])
        if lang is None
        else _rejected_note(evidence.get("rejected") or [], lang=lang, terms_code=code)
    )
    if rejected:
        sell.note(rejected)
    goal = c.get("community_goal")
    if goal:
        sell.note(
            f"* objectif communautaire « {goal.get('title') or '?'} » à {goal.get('market_name')} jusqu'au"
            f" {trials.fmt_stamp(goal.get('expiry'))} UTC : prix probablement dopé ; l'effet sur les mérites"
            " n'est pas connu, à mesurer sur une petite vente"
            if lang is None
            else lang.tr(
                "* objectif communautaire « {0} » à {1} jusqu'au {2} UTC : prix probablement dopé ; l'effet sur les"
                " mérites n'est pas connu, à mesurer sur une petite vente"
            ).format(
                goal.get("title") or "?",
                goal.get("market_name") or lang.tr("station inconnue"),
                trials.fmt_stamp(goal.get("expiry")),
            )
        )
    stations = [
        s for s in evidence.get("stations") or [] if not s.get("is_carrier") and not s.get("is_stronghold_carrier")
    ]
    if stations:
        stations.sort(key=lambda s: (-PAD_RANK.get(s.get("max_pad") or "", 0), s.get("dist_from_star_ls") or 1e12))
        # le pad qui s'applique aux acheteurs de la fiche, comme à l'évaluation : celui de ton vaisseau, jamais un
        # filtre de l'écran Destinations
        pads = data.get("mining_pads") or ()
        ui = lang or i18n.interface()
        pad_note = ""
        if len(pads) > 1:
            pad_note = ui.tr(N_("Pads des vaisseaux comparés · {0}.")).format(ui.names(pads))
        elif data.get("pad"):
            pad_note = ui.tr("Pad de ton vaisseau : {0} (ton profil).").format(data["pad"])
        pad = " " + pad_note if pad_note else ""
        station_annotations = ((BlockText(pad_note, "selling_profile_pad"),) if pad_note else ()) + (
            BlockText(
                tr("Les carriers n'entrent pas dans le calcul des mérites.")
                if lang is None
                else lang.tr("Les carriers n'entrent pas dans le calcul des mérites."),
                "selling_carrier_scope",
            ),
        )
        sell.note(
            BlockText(
                "Stations du système : "
                + (" ; " if lang is None else lang.tr(" ; ")).join(
                    _station_text(s, system_name) for s in stations[:MAX_STATIONS]
                )
                + "."
                + pad
                + " Les carriers n'entrent pas dans le calcul des mérites."
                if lang is None
                else lang.tr(
                    "Stations du système : {0}.{1} Les carriers n'entrent pas dans le calcul des mérites."
                ).format(
                    (N_(" ; ") if lang is None else lang.tr(" ; ")).join(
                        _station_text(s, system_name, lang=lang, terms_code=code) for s in stations[:MAX_STATIONS]
                    ),
                    pad,
                ),
                "stations",
                station_annotations,
            )
        )
    else:
        sell.p(
            NO_STATION
            if lang is None
            else Gap(lang.tr("Aucune station connue (`emerit enrich`)."), NO_STATION.key, NO_STATION.annotations)
        )
    return sell


def _hold_section(plan: dict[str, Any], now: datetime) -> Section:
    section = Section("Vendre ta soute, pour le plus de mérites", key="hold")
    rows: list[list[str]] = []
    for item in plan.get("items") or []:
        best = item.get("best")
        if not best:
            rows.append([_commodity(item["commodity"]), str(item["tons"]), "aucun acheteur accessible", "", "", "", ""])
            continue
        rows.append(
            [
                _commodity(item["commodity"]),
                str(item["tons"]),
                f"{best['station']} ({best.get('pad') or '?'})",
                quote_mark(best) + _num(best.get("sell_price")),
                _num(best.get("demand")),
                str(best.get("sellable")) + (f" (reste {item['leftover']})" if item.get("leftover") else ""),
                _num(best.get("merits")) + ("" if best.get("fresh") else " (prix ancien)"),
            ]
        )
    section.table(
        Table(
            ("Marchandise", "Soute (t)", "Station", "Prix (cr/t)", "Demande", "Vendable (t)", "Mérites ≈"),
            rows,
            numeric=frozenset({1, 3, 4, 5, 6}),
            strong=frozenset({2}),
        )
    )
    stations = plan.get("stations") or []
    text = f"Total ≈ {_num(plan.get('total_merits'))} mérites pour {plan.get('total_tons')} t"
    if len(stations) > 1:
        text += f", en {len(stations)} stations : {', '.join(stations)}"
    section.strong(text + f" ({plan.get('source')}, bonus et vulnérabilité compris, pénalités non comptées).")
    return section


def _factor_value(factor: dict[str, Any], unit: str, *, lang: Lang | None = None) -> str:
    value = factor.get("value")
    return (
        ("inconnu" if value is None else f"{float(value):g} {unit}")
        if lang is None
        else lang.tr("inconnu")
        if value is None
        else lang.tr("{0} {1}").format(
            lang.significant(value if type(value) is int else float(value)),
            lang.tr("mérites/t") if unit == "mérites/t" else unit,
        )
    )


def _factor_source(factor: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    source = (
        SOURCE_LABELS.get(str(factor.get("source")), None)
        if lang is None
        else source_label(factor.get("source"), lang=lang)
    )
    detail = (
        str(factor.get("detail") or "")
        if lang is None
        else rank_prose.render(
            factor.get("detail") or "",
            rank_prose.RankProseContext(lang, terms_code if terms_code is not None else lang.code),
        )
        if rank_prose.is_owned(factor.get("detail") or "")
        else str(factor.get("detail") or "")
    )
    return (" ; " if lang is None else lang.tr(" ; ")).join(p for p in (source, detail) if p) or "-"


def _applied_followed_warning(
    evidence: Mapping[str, Any] | None,
    pp_activity: str | None,
    power: str | None,
    rules: GameRules,
    key: str,
    *,
    lang: Lang,
    terms_code: str,
) -> str | None:
    """Render the owner's sole conduct guard after restoring structured composition."""
    with rank_prose.structured():
        message = followed_warning(evidence, pp_activity, power, rules, key)
    return None if message is None else message.render(lang, terms_code)


def _applied_law_text(
    rules: GameRules,
    activity: str | None,
    *,
    lang: Lang,
    terms_code: str,
) -> str:
    """Render the existing formula message without duplicating its law or date."""
    with rank_prose.structured():
        message = law_text(rules.score, activity)
    return rank_prose.render(message, rank_prose.RankProseContext(lang, terms_code))


def _applied_stale_sales_text(count: int, *, lang: Lang, terms_code: str) -> str:
    """Render the existing stale-sale factory with its original count semantics."""
    with rank_prose.structured():
        message = stale_sales_text(count)
    return rank_prose.render(message, rank_prose.RankProseContext(lang, terms_code))


def _applied_section(
    c: dict[str, Any],
    evidence: dict[str, Any],
    rules: GameRules,
    settings: Settings,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Section:
    """Les règles réellement retenues pour ce système : valeur et provenance, ligne à ligne.

    Le score dit combien ; cette section dit POURQUOI, et d'où vient chaque chiffre — mesuré chez toi, lu dans le
    panneau du jeu, ou pris au fichier de règles faute de mieux. C'est elle qui permet de contester un score au
    lieu de le croire."""
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    section = Section("Règles retenues ici" if lang is None else lang.tr("Règles retenues ici"), key="applied")
    merit = evidence.get("merit_score") or {}
    rows: list[list[str]] = []
    ticked = c.get("chosen_activities")
    scores = c.get("activity_scores") or []
    reference_rate = mining_receipt_reference_rate(scores, merit)
    receipt_refused = "mining_basket_receipt" in evidence and not _mining_receipt_admits_decision(
        evidence, reference_rate
    )
    activities = [
        a
        for a in scores
        if is_chosen(a, ticked)
        and mining_decision_available(a)
        and not (receipt_refused and a.get("key") == MINING_ACTIVITY)
    ]
    # l'activité retenue est la meilleure cochée qui paie ici : une activité annulée (⊘) ou écartée par la règle de la
    # faction suivie n'est jamais retenue
    best = next(
        (
            a
            for a in activities
            if not a.get("blocked")
            and not a.get("avoided")
            and ("best_activity" not in c or a.get("key") == c["best_activity"])
        ),
        None,
    )
    if best:
        value = (
            (
                f"{fmt_merits(best['merits_per_hour'])} mérites/h"
                if lang is None
                else lang.tr("{0} mérites/h").format(fmt_merits(best["merits_per_hour"], lang=lang))
            )
            if best.get("merits_per_hour") is not None
            else ("non chiffrée" if lang is None else lang.tr("non chiffrée"))
        )
        rows.append(
            [
                BlockText(
                    "Activité retenue" if lang is None else lang.tr("Activité retenue"),
                    "applied_best:" + str(best.get("key") or ""),
                ),
                f"{activity_name(best)} : {value}"
                if lang is None
                else lang.tr("{0} : {1}").format(activity_name(best, lang=lang, terms_code=code), value),
                activity_detail(best) if lang is None else activity_detail(best, lang=lang, terms_code=code),
            ]
        )
    for other in activities:
        if other is best:
            continue
        value = (
            (
                f"{fmt_merits(other['merits_per_hour'])} mérites/h"
                if lang is None
                else lang.tr("{0} mérites/h").format(fmt_merits(other["merits_per_hour"], lang=lang))
            )
            if other.get("merits_per_hour") is not None
            else ("non chiffrée" if lang is None else lang.tr("non chiffrée"))
        )
        rows.append(
            [
                BlockText(
                    "Autre activité cochée" if lang is None else lang.tr("Autre activité cochée"), "applied_other"
                ),
                f"{activity_name(other)} : {value}"
                if lang is None
                else lang.tr("{0} : {1}").format(activity_name(other, lang=lang, terms_code=code), value),
                activity_detail(other) if lang is None else activity_detail(other, lang=lang, terms_code=code),
            ]
        )

    # les facteurs sont ceux de l'activité retenue, et d'elle seule : ceux du minage ne s'affichent que pour lui
    # (une ligne d'avant les activités chiffrées n'a que le minage)
    legacy_mining = (
        not scores
        and "mining_basket_receipt" not in evidence
        and ("best_activity" not in c or c["best_activity"] == MINING_ACTIVITY)
    )
    key = str(best.get("key") or "") if best else (MINING_ACTIVITY if legacy_mining else "")
    activity = c.get("pp_activity")
    in_measure = (
        (_in_measure(best) if lang is None else _in_measure(best, lang=lang))
        if best and key != MINING_ACTIVITY
        else None
    )
    if activity:
        bonus = float(c.get("bonus") or 0.0)
        label = _effect(activity) if lang is None else marked_term("effect", activity, code)
        detail = (
            ("fichier de règles" if lang is None else lang.tr("fichier de règles"))
            if bonus
            else ("aucun bonus pour cet effet" if lang is None else lang.tr("aucun bonus pour cet effet"))
        )
        if activity == "reinforcement":
            detail = (
                "fichier de règles (fiche SOTL), jamais mesuré chez toi"
                if lang is None
                else lang.tr("fichier de règles (fiche SOTL), jamais mesuré chez toi")
            )
        elif activity == "undermining" and c.get("focused"):
            detail = (
                "fichier de règles, ⌖ cible Powerplay de ta puissance aujourd'hui, relevée par toi"
                if lang is None
                else lang.tr("fichier de règles, ⌖ cible Powerplay de ta puissance aujourd'hui, relevée par toi")
            )
        if bonus and in_measure:
            detail += f" ; {in_measure}" if lang is None else lang.tr(" ; {0}").format(in_measure)
        rows.append(
            [
                "Effet Powerplay" if lang is None else lang.tr("Effet Powerplay"),
                (
                    f"{label} {bonus:+.0%}"
                    if lang is None
                    else lang.tr("{0} {1}").format(label, lang.pct(bonus, digits=0, signed=True))
                )
                if bonus
                else label,
                detail,
            ]
        )
    if key == MINING_ACTIVITY:
        rows.extend(
            _mining_rule_rows(c, evidence, merit, rules, settings)
            if lang is None
            else _mining_rule_rows(c, evidence, merit, rules, settings, lang=lang, terms_code=code)
        )
    elif best is not None:
        rows.extend(
            _activity_rule_rows(best, c, rules, settings, in_measure)
            if lang is None
            else _activity_rule_rows(best, c, rules, settings, in_measure, lang=lang, terms_code=code)
        )
    # chez la faction suivie (décision 6) : l'activité retenue gardée avec l'avertissement le porte en tête, et la règle
    # a sa ligne, avec ses sources et sa réserve
    warning = (
        (
            followed_warning(evidence, activity, c.get("controlling_power"), rules, key)
            if lang is None
            else _applied_followed_warning(
                evidence, activity, c.get("controlling_power"), rules, key, lang=lang, terms_code=code
            )
        )
        if key
        else None
    )
    if warning:
        section.strong(warning)
    rows.extend(
        _jurisdiction_rows(c, evidence, rules)
        if lang is None
        else _jurisdiction_rows(c, evidence, rules, lang=lang, terms_code=code)
    )
    section.table(
        Table(
            ("Règle", "Valeur retenue", "D'où elle vient")
            if lang is None
            else (lang.tr("Règle"), lang.tr("Valeur retenue"), lang.tr("D'où elle vient")),
            rows,
        )
    )
    section.note(
        "Les facteurs cités sont ceux de l'activité retenue ; le détail complet des activités et des modificateurs"
        " est dans l'écran Règles."
        if lang is None
        else lang.tr(
            "Les facteurs cités sont ceux de l'activité retenue ; le détail complet des activités et des modificateurs"
            " est dans l'écran Règles."
        )
    )
    return section


def _jurisdiction_rows(
    c: dict[str, Any],
    evidence: dict[str, Any],
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[list[str]]:
    """La ligne « Faction suivie » quand elle contrôle le système et que la règle y touche une activité (déstabilisation
    ou acquisition, décision 6) : son avertissement, puis ses sources et sa réserve, lues dans le fichier de règles."""
    faction, conduct = followed_conduct(evidence, c.get("pp_activity"), rules)
    if faction is None or not conduct or not (evidence.get("jurisdiction") or {}).get("system"):
        return []
    sources = [
        rules.activities[key].followed_faction_source
        for key in sorted(conduct, key=lambda k: conduct[k] != "warn")
        if rules.activities[key].followed_faction_source
    ]
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    origin = (
        " ; ".join(dict.fromkeys(sources))
        if lang is None
        else lang.tr(" ; ").join(
            rank_prose.render(value, rank_prose.RankProseContext(lang, code))
            if rank_prose.is_owned(value)
            else str(value)
            for value in dict.fromkeys(sources)
        )
    )
    if rules.followed_faction_note:
        if lang is not None:
            note = (
                rank_prose.render(rules.followed_faction_note, rank_prose.RankProseContext(lang, code))
                if rank_prose.is_owned(rules.followed_faction_note)
                else str(rules.followed_faction_note)
            )
        origin = (
            (f"{origin} ; {rules.followed_faction_note}" if lang is None else lang.tr("{0} ; {1}").format(origin, note))
            if origin
            else (rules.followed_faction_note if lang is None else note)
        )
    return [
        [
            "Faction suivie" if lang is None else lang.tr("Faction suivie"),
            jurisdiction_warning(faction, c.get("controlling_power"))
            if lang is None
            else jurisdiction_msg(faction, c.get("controlling_power")).render(lang, code),
            origin or "-",
        ]
    ]


def _in_measure(score: Mapping[str, Any], *, lang: Lang | None = None) -> str | None:
    """Ce qu'une mesure porte déjà d'une activité autre que le minage : « ici » (confiance A), « ailleurs » (tes
    mesures du même effet) ; None quand le chiffre part du taux du fichier de règles, que le score ajuste lui-même."""
    if score.get("source") != "measured":
        return None
    if score.get("confidence") == "A":
        return "déjà compris dans ta mesure ici" if lang is None else lang.tr("déjà compris dans ta mesure ici")
    return (
        "déjà compris dans tes mesures du même effet, ailleurs"
        if lang is None
        else lang.tr("déjà compris dans tes mesures du même effet, ailleurs")
    )


def _activity_rule_rows(
    best: Mapping[str, Any],
    c: dict[str, Any],
    rules: GameRules,
    settings: Settings,
    in_measure: str | None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[list[str]]:
    """Éthos et vulnérabilité de l'activité retenue quand ce n'est pas le minage, sous leur vrai nom, et ce que la
    mesure en porte déjà."""
    key, activity = str(best.get("key") or ""), c.get("pp_activity")
    rows: list[list[str]] = []
    ethos = rules.ethos(settings.power, activity, key) if activity else 1.0
    if ethos != 1.0:
        where = in_measure or (
            "non compté : le taux du fichier de règles ne le porte pas"
            if lang is None
            else lang.tr("non compté : le taux du fichier de règles ne le porte pas")
        )
        rows.append(
            [
                "Éthos de ta puissance" if lang is None else lang.tr("Éthos de ta puissance"),
                f"×{ethos:g}".replace(".", ",")
                if lang is None
                else f"×{ethos:g}".replace(".", "," if lang.source else "."),
                f"liste communautaire ; {where}"
                if lang is None
                else lang.tr("liste communautaire ; {0}").format(where),
            ]
        )
    vulnerability = rules.vulnerability(c.get("controlling_power"), key) if activity == "undermining" else 1.0
    if vulnerability != 1.0:
        target = c.get("controlling_power") or ("la puissance visée" if lang is None else lang.tr("la puissance visée"))
        if in_measure is None:
            where = (
                "appliquée au taux du fichier de règles"
                if lang is None
                else lang.tr("appliquée au taux du fichier de règles")
            )
        elif best.get("confidence") == "A":
            where = in_measure
        else:
            where = (
                "non appliquée : ta mesure vient d'autres systèmes"
                if lang is None
                else lang.tr("non appliquée : ta mesure vient d'autres systèmes")
            )
        rows.append(
            [
                "Vulnérabilité de la cible" if lang is None else lang.tr("Vulnérabilité de la cible"),
                f"×{vulnerability:g}".replace(".", ",")
                if lang is None
                else f"×{vulnerability:g}".replace(".", "," if lang.source else "."),
                f"{target} est vulnérable à cette activité (liste communautaire) ; {where}"
                if lang is None
                else lang.tr("{0} est vulnérable à cette activité (liste communautaire) ; {1}").format(target, where),
            ]
        )
    if key == "bounty_hunting":
        rows.append(
            [
                "Primes" if lang is None else lang.tr("Primes"),
                "mérites à la destruction, pas à l'encaissement"
                if lang is None
                else lang.tr("mérites à la destruction, pas à l'encaissement"),
                (lang or i18n.lang("fr")).tr(
                    "Fil « Powerplay 2.0 Activities » et vérification sur 752 primes dans les journaux du jeu."
                ),
            ]
        )
    return rows


def mining_vulnerability_evidence(target: str, lang: Lang | None) -> str:
    return (
        (lang or i18n.lang("fr"))
        .tr(
            "La liste communautaire indique que {0} est vulnérable à la vente de minerai. Des ventes "
            "observées confirment le facteur."
        )
        .format(target)
    )


def mining_origin_rule(effect: str, same_system: bool, lang: Lang, terms_code: str | None = None) -> str:
    sentence = (
        lang.tr("En {0}, la règle demande d’extraire et de vendre dans le même système.")
        if same_system
        else lang.tr("En {0}, le fichier chargé autorise un autre système d’extraction.")
    )
    return sentence.format(marked_term("effect", effect, terms_code, inline=True))


def mining_tonne_rules(rules: GameRules, lang: Lang) -> dict[str, list[str]]:
    """Index the loaded eligibility rules by the corresponding local sales summary field."""
    mining = rules.mining_rules
    retained = lang.tr("Les tonnes restent admissibles")
    unpaid = lang.tr("Aucun mérite attendu pour ces tonnes")
    return {
        "carrier_tons": [
            lang.tr("Repris dans la cale d’un porte-vaisseaux"),
            retained if mining.carrier_transfer_keeps_merits else unpaid,
        ],
        "quay_tons": [
            lang.tr("Sorti de la raffinerie à quai"),
            retained if mining.station_refined_keeps_merits else unpaid,
        ],
        "backlog_tons": [
            lang.tr("Rendu par la raffinerie après libération d’une soute pleine"),
            retained if mining.full_hold_refined_keeps_merits else unpaid,
        ],
    }


def _mining_rule_rows(
    c: dict[str, Any],
    evidence: dict[str, Any],
    merit: dict[str, Any],
    rules: GameRules,
    settings: Settings,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[list[str]]:
    """Les facteurs de la vente de minerai : vulnérabilité, éthos, pénalités de déstabilisation, rendement mesuré,
    escadron."""
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    rows: list[list[str]] = []
    activity = c.get("pp_activity")
    vulnerability = float(c.get("vulnerability") or 1.0)
    if vulnerability != 1.0:
        target = c.get("controlling_power") or ("la puissance visée" if lang is None else lang.tr("la puissance visée"))
        rows.append(
            [
                "Vulnérabilité de la cible" if lang is None else lang.tr("Vulnérabilité de la cible"),
                f"×{vulnerability:g}".replace(".", ",")
                if lang is None
                else f"×{vulnerability:g}".replace(".", "," if lang.source else "."),
                mining_vulnerability_evidence(target, lang),
            ]
        )
    # l'éthos a son propre champ (jamais la vulnérabilité) ; une ligne d'avant ce champ le relit dans les règles
    if c.get("ethos") is not None:
        ethos = float(c["ethos"])
    else:
        ethos = rules.ethos(settings.power, activity, MINING_ACTIVITY) if activity else 1.0
    if ethos != 1.0:
        rows.append(
            [
                "Éthos de ta puissance" if lang is None else lang.tr("Éthos de ta puissance"),
                f"×{ethos:g}".replace(".", ",")
                if lang is None
                else f"×{ethos:g}".replace(".", "," if lang.source else "."),
                "activité favorisée par ta puissance"
                if lang is None
                else lang.tr("activité favorisée par ta puissance"),
            ]
        )

    penalty = merit.get("penalty") or {}
    if not penalties_apply(c):
        value = float(penalty.get("value") or 1.0)
        text = ("sans objet ici" if lang is None else lang.tr("sans objet ici")) + (
            (
                f" ; loi ramenée au niveau sans pénalité ×{value:g}"
                if lang is None
                else lang.tr(" ; loi ramenée au niveau sans pénalité ×{0}").format(
                    f"{value:g}".replace(".", "," if lang.source else ".")
                )
            )
            if value != 1.0
            else ""
        )
        rows.append(
            [
                "Pénalités de déstabilisation"
                if lang is None
                else lang.tr("Pénalités de {0}").format(marked_term("effect", "undermining", code)),
                text.replace(".", ",") if lang is None else text,
                _factor_source(penalty) if lang is None else _factor_source(penalty, lang=lang, terms_code=code),
            ]
        )
    elif penalty.get("value") is not None:
        rows.append(
            [
                "Pénalités du système" if lang is None else lang.tr("Pénalités du système"),
                f"×{float(penalty['value']):g}".replace(".", ",")
                if lang is None
                else f"×{float(penalty['value']):g}".replace(".", "," if lang.source else "."),
                _factor_source(penalty) if lang is None else _factor_source(penalty, lang=lang, terms_code=code),
            ]
        )
    stale = int(c.get("sales_stale") or 0)
    if penalties_apply(c) and c.get("sales_ratio") and c.get("sales_samples"):
        source = (
            f"{c['sales_samples']} vente(s) appariée(s) dans ce système : il porte tout ce que le jeu y applique"
            if lang is None
            else lang.ntr(
                "{0} vente appariée dans ce système : elle porte tout ce que le jeu y applique",
                "{0} ventes appariées dans ce système : elles portent tout ce que le jeu y applique",
                c["sales_samples"],
            ).format(c["sales_samples"])
        )
        if stale:
            source += (
                f" ; {stale_sales_text(stale)}"
                if lang is None
                else lang.tr(" ; {0}").format(_applied_stale_sales_text(stale, lang=lang, terms_code=code))
            )
        rows.append(
            [
                "Rendement mesuré ici" if lang is None else lang.tr("Rendement mesuré ici"),
                f"×{float(c['sales_ratio']):g}".replace(".", ",")
                if lang is None
                else f"×{float(c['sales_ratio']):g}".replace(".", "," if lang.source else "."),
                source,
            ]
        )
    elif penalties_apply(c) and stale:
        # le système a changé d'état Powerplay depuis tes ventes : la SSP suit l'état, elles ne disent plus ce
        # qu'il paie
        rows.append(
            [
                "Rendement mesuré ici" if lang is None else lang.tr("Rendement mesuré ici"),
                "à mesurer" if lang is None else lang.tr("à mesurer"),
                f"{stale_sales_text(stale)} : le système a changé d'état Powerplay depuis"
                if lang is None
                else lang.tr("{0} : le système a changé d'état Powerplay depuis").format(
                    _applied_stale_sales_text(stale, lang=lang, terms_code=code)
                ),
            ]
        )
    squadron = evidence.get("squadron") or {}
    for note in squadron.get("notes") or []:
        rows.append(
            [
                "Avantage d'escadron" if lang is None else lang.tr("Avantage d'escadron"),
                str(note)
                if lang is None
                else rank_prose.render(note, rank_prose.RankProseContext(lang, code))
                if rank_prose.is_owned(note)
                else str(note),
                "déclaré dans les réglages" if lang is None else lang.tr("déclaré dans les réglages"),
            ]
        )
    source = evidence.get("acquisition_source")
    advice = acquisition_mining_advice(c)
    if c.get("best_activity") == MINING_ACTIVITY and advice is not None and advice.copy_name is None:
        rows.append(
            [
                "Minerai" if lang is None else lang.tr("Minerai"),
                acquisition_advice_text(advice) if lang is None else acquisition_advice_text(advice, lang=lang),
                tr("lieu de minage non établi par l'évaluation")
                if lang is None
                else lang.tr("lieu de minage non établi par l'évaluation"),
            ]
        )
    elif c.get("best_activity") == MINING_ACTIVITY and isinstance(source, Mapping) and source and advice is not None:
        # Keep the observed support sale separate from the ranges and the local extraction rule.
        mining = rules.mining_rules
        reach = (" et " if lang is None else lang.tr(" et ")).join(
            f"{mining.acquisition_range_ly[state]:g} AL ({terms.term('pp_state', state)})"
            if lang is None
            else lang.tr("{0} AL ({1})").format(
                f"{mining.acquisition_range_ly[state]:g}", marked_term("pp_state", state, code)
            )
            for state in mining.acquisition_source_states
            if state in mining.acquisition_range_ly
        )
        rows.append(
            [
                "Minerai" if lang is None else lang.tr("Minerai"),
                (
                    tr("extrait à {0} (appui : {1}), vendu ici ; celui d'ici ne paierait rien")
                    if lang is None
                    else lang.tr("extrait à {0} (appui : {1}), vendu ici ; celui d'ici ne paierait rien")
                ).format(
                    advice.source_name,
                    acquisition_distance_text(advice) if lang is None else acquisition_distance_text(advice, lang=lang),
                ),
                (lang or i18n.lang("fr"))
                .tr(
                    "Une vente depuis un appui {0} a été observée. Les portées ({1}) et l’absence de "
                    "gain pour le minerai extrait ici viennent des guides communautaires et restent à "
                    "vérifier."
                )
                .format(
                    terms.term("pp_state", "Fortified") if lang is None else marked_term("pp_state", "Fortified", code),
                    reach or "?",
                ),
            ]
        )
        rows.append(
            [
                "Loi de la vente" if lang is None else lang.tr("Loi de la vente"),
                law_text(rules.score, activity)
                if lang is None
                else _applied_law_text(rules, activity, lang=lang, terms_code=code),
                rules.score.acquisition_source or "-",
            ]
        )
    elif c.get("best_activity") == MINING_ACTIVITY:
        ui = lang or i18n.lang("fr")
        mining = rules.mining_rules
        same_system = {
            "undermining": mining.undermining_same_system,
            "reinforcement": mining.reinforcement_same_system,
        }.get(activity)
        if same_system is False:
            rows.append([ui.tr("Minerai"), mining_origin_rule(activity, False, ui, code), ui.tr("fichier de règles")])
        elif same_system:
            rows.append(
                [
                    ui.tr("Minerai"),
                    ui.tr("extrait et vendu dans ce système"),
                    ui.tr("Règle du jeu vérifiée sur des ventes de minerai."),
                ]
            )
        if (
            mining.carrier_transfer_keeps_merits
            or mining.station_refined_keeps_merits
            or mining.full_hold_refined_keeps_merits
        ):
            rows.extend([*rule, ui.tr("fichier de règles")] for rule in mining_tonne_rules(rules, ui).values())
        else:
            rows.append(
                [
                    ui.tr("Tonnes sans mérite"),
                    ui.tr("raffinage à quai, soute pleine, reprise de porte-vaisseaux"),
                    ui.tr("Mesure issue de ventes de minerai."),
                ]
            )
    return rows


def _basket_price_provenance(option: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Describe the timestamp and owner of the observation actually used."""
    translate = lang.tr if lang is not None else lambda value: value
    sibling = option.get("sibling_price")
    if isinstance(sibling, Mapping) and sibling:
        label = (
            translate(N_("Prix estimé d’après une station sœur"))
            if _finite_number(option.get("sell_price"))
            else translate(N_("Prix inconnu"))
        )
        station = sibling.get("station")
        stamp = sibling.get("seen_at")
        source = sibling.get("source")
    else:
        station = None
        stamp = option.get("confirmed_at") or option.get("observed_at")
        source = option.get("source")
        if not _finite_number(option.get("sell_price")):
            label = translate(N_("Prix inconnu"))
        elif option.get("state_price"):
            label = translate(N_("Prix estimé d’après l’état de la faction de la station"))
        elif option.get("price_decay"):
            label = translate(N_("Prix estimé selon l’âge du relevé"))
        else:
            label = translate(N_("Prix relevé"))
    try:
        observed = parse_timestamp(stamp) if isinstance(stamp, str) else None
    except (ValueError, TypeError, OverflowError):
        observed = None
    date = observed.isoformat(sep=" ") if observed is not None else translate(N_("Date inconnue"))
    source_name = SOURCE_NAMES.get(str(source or ""))
    origin = translate(source_name) if source_name else translate(N_("Source inconnue"))
    parts = [str(part) for part in (label, station, date, origin) if part]
    if isinstance(sibling, Mapping) and sibling.get("price_decay") and sibling.get("direct_price") is not None:
        parts.append(_price_text(option, lang=lang))
    state = option.get("state_price")
    if isinstance(state, Mapping) and state:
        stamp = state.get("state_at")
        try:
            state_at = parse_timestamp(stamp) if isinstance(stamp, str) else None
        except (ValueError, TypeError, OverflowError):
            state_at = None
        parts.append(
            translate(N_("État daté du {0}")).format(state_at.isoformat(sep=" "))
            if state_at is not None
            else translate(N_("Date de l’état inconnue"))
        )
    return " · ".join(parts)


def _basket_price_provenance_incomplete(option: Mapping[str, Any]) -> bool:
    if not _finite_number(option.get("sell_price")):
        return True
    sibling = option.get("sibling_price")
    from_sibling = isinstance(sibling, Mapping) and bool(sibling)
    state = option.get("state_price")
    if isinstance(state, Mapping) and state:
        stamp = state.get("state_at")
        try:
            state_at = parse_timestamp(stamp) if isinstance(stamp, str) else None
        except (ValueError, TypeError, OverflowError):
            state_at = None
        if state_at is None:
            return True
    stamp = sibling.get("seen_at") if from_sibling else option.get("confirmed_at") or option.get("observed_at")
    try:
        observed = parse_timestamp(stamp) if isinstance(stamp, str) else None
    except (ValueError, TypeError, OverflowError):
        observed = None
    source = sibling.get("source") if from_sibling else option.get("source")
    return observed is None or str(source or "") not in SOURCE_NAMES


def _historical_basket_section(
    section: Section,
    candidate: Mapping[str, Any] | None,
    merit: Mapping[str, Any],
    *,
    lang: Lang | None,
    code: str | None,
    mining_unavailable: bool,
    reference_rate: Any,
) -> None:
    """Render a bounded view of the validated, local owner receipt."""
    if not isinstance(candidate, Mapping):
        return
    evidence = candidate.get("evidence")
    if not isinstance(evidence, Mapping):
        return
    receipt = evidence.get("mining_basket_receipt")
    if not isinstance(receipt, Mapping) or receipt.get("branch") != "historical":
        receipt = evidence.get("unvalued_mining_history")
    if isinstance(receipt, Mapping) and receipt.get("branch") == "historical" and receipt.get("state") == "unlinked":
        items = receipt.get("rows")
        total = receipt.get("total_tons")
        valued = receipt.get("valued_tons")
        if (
            not isinstance(items, list)
            or not 0 < len(items) <= 256
            or type(total) is not int
            or not 0 < total <= 2**31 - 1
            or type(valued) is not int
            or not 0 <= valued <= total
        ):
            return
        valid = all(
            isinstance(item, Mapping)
            and type(item.get("commodity")) is str
            and 0 < len(item["commodity"]) <= 128
            and type(item.get("tons")) is int
            and 0 < item["tons"] <= 2**31 - 1
            and type(item.get("valued")) is bool
            and (
                (
                    item.get("option") is None
                    or (
                        isinstance(item.get("option"), Mapping)
                        and item["option"].get("commodity") in (None, item["commodity"])
                    )
                )
                if item["valued"]
                else item.get("option") is None
            )
            for item in items
        )
        if (
            not valid
            or len({item["commodity"] for item in items}) != len(items)
            or sum(item["tons"] for item in items) != total
            or sum(item["tons"] for item in items if item["valued"]) != valued
        ):
            return
        translate = lang.tr if lang is not None else lambda value: value
        number = lang.num if lang is not None else _num
        ranked_history = receipt is evidence.get("mining_basket_receipt") and not mining_unavailable
        section.strong(translate(N_("Panier historique") if ranked_history else N_("Panier historique non classé")))
        section.note(translate(N_("Lien avec le site et la méthode choisis non établi.")))
        source = evidence.get("acquisition_source")
        address = receipt.get("source_address")
        source_name = (
            candidate.get("system_name") if address is not None and candidate.get("system_address") == address else None
        )
        if address is not None and isinstance(source, Mapping) and source.get("address") == address:
            source_name = source.get("name") or source_name
        if source_name:
            section.note(translate(N_("Système des sessions historiques : {0}.")).format(source_name))
        else:
            section.note(translate(N_("Système des sessions historiques non conservé.")))
        scope = receipt.get("summary_scope")
        if scope == "commodity":
            section.note(translate(N_("Portée : sessions du minerai visé.")))
        elif scope == "family":
            section.note(translate(N_("Portée : sessions de la famille de véhicule.")))
        elif scope == "system":
            section.note(translate(N_("Portée : sessions du système.")))
        section.note(translate(N_("Période des sessions non documentée")))
        rows = [
            [
                _commodity(item["commodity"]) if lang is None else marked_term("commodity", item["commodity"], code),
                number(item["tons"]),
            ]
            for item in items
        ]
        section.table(Table([translate(N_("Composition historique")), translate(N_("Tonnes"))], rows))
        return
    if (
        not isinstance(receipt, Mapping)
        or receipt.get("branch") != "historical"
        or not _mining_receipt_is_well_formed(evidence, reference_rate, allow_partial=True)
    ):
        return
    translate = lang.tr if lang is not None else lambda value: value
    number = lang.num if lang is not None else _num
    decimal = lang.decimal if lang is not None else lambda value, digits=1: f"{value:.{digits}f}".replace(".", ",")
    title = translate(N_("Estimation sur ton panier historique"))
    rate = receipt.get("score_merits_per_hour")
    if receipt["state"] == "complete" and rate is not None and not mining_unavailable:
        title += translate(N_(" : ≈ {0} mérites/h estimés")).format(number(rate))
    elif receipt["state"] == "partial":
        title += " · " + translate(N_("Estimation partielle"))
    section.strong(title)
    if mining_unavailable:
        section.note(translate(N_("Ce panier historique n'est pas utilisé pour le classement.")))
    source = evidence.get("acquisition_source")
    address = receipt["source_address"]
    source_name = candidate.get("system_name") if candidate.get("system_address") == address else None
    if isinstance(source, Mapping) and source.get("address") == address:
        source_name = source.get("name") or source_name
    if source_name:
        section.note(
            translate(
                N_(
                    "Cette estimation reprend la composition de tes sessions à {0} ;"
                    " son lien avec le site et la méthode choisis n’est pas établi."
                )
            ).format(source_name)
        )
    else:
        section.note(translate(N_("Lien avec le site et la méthode choisis non établi.")))
    scope = receipt["summary_scope"]
    if scope == "family":
        section.note(translate(N_("Historique regroupé par famille de véhicule")))
    if scope in {"family", "system"}:
        section.note(translate(N_("Aucune composition propre au minerai visé n'est utilisée.")))
    section.note(translate(N_("Période des sessions non documentée")))
    rows = []
    all_rows = receipt["rows"]
    for row in all_rows:
        commodity = _commodity(row["commodity"]) if lang is None else marked_term("commodity", row["commodity"], code)
        composition = translate(N_("{0} · {1} t")).format(commodity, number(row["tons"]))
        option = row["option"]
        if not row["valued"]:
            rows.append([composition, "-", translate(N_("non valorisé dans ce calcul")), "-"])
            continue
        value = option.get("merits_per_ton")
        price = option.get("sell_price") if _finite_number(option.get("sell_price")) else None
        inputs = translate(N_("{0} cr/t · {1} mérites/t")).format(number(price), decimal(value))
        rows.append([composition, option.get("station") or "-", inputs, _basket_price_provenance(option, lang=lang)])
    section.table(
        Table(
            [
                translate(N_("Composition historique")),
                translate(N_("Acheteur du calcul")),
                translate(N_("Entrées du calcul, avant pénalité")),
                translate(N_("Prix : date et source")),
            ],
            rows,
            key="mining_basket",
        )
    )
    section.note(
        translate(N_("Composition valorisée : {0} t sur {1} t ; moyenne : {2} mérites/t du panier.")).format(
            number(receipt["valued_tons"]), number(receipt["total_tons"]), decimal(receipt["score_merits_per_ton"], 2)
        )
    )
    if receipt["state"] == "partial":
        section.note(
            translate(N_("Les composantes non valorisées comptent pour zéro ; leur valeur de vente reste inconnue."))
        )
    if any(row["valued"] and _basket_price_provenance_incomplete(row["option"]) for row in all_rows):
        section.note(translate(N_("Certaines dates ou sources de prix sont inconnues.")))
    rearm = receipt.get("rearm")
    rebuy = rearm.get("rebuy") if isinstance(rearm, Mapping) else None
    selected = receipt.get("selected")
    if (
        isinstance(rebuy, Mapping)
        and rebuy.get("station")
        and rebuy.get("rearm") is True
        and isinstance(selected, Mapping)
        and selected.get("method") != "planetary"
    ):
        section.note(
            translate(N_("Point de réapprovisionnement retenu ({0}) : {1}")).format(
                marked_term("item", "drones", code), rebuy["station"]
            )
        )


def _score_section(
    merit: dict[str, Any],
    exclusion: str | None = None,
    activities: list[dict[str, Any]] | None = None,
    ticked: Sequence[str] | None = None,
    candidate: Mapping[str, Any] | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Section:
    """Le score en une ligne, puis ses facteurs en table : valeur et provenance de chacun ; rien pour un système
    exclu, dont le score ne serait qu'une promesse fausse. `candidate` : le système, dont la vente retenue dit pourquoi
    elle l'est quand une autre station paie plus (son réarmement)."""
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    evidence = candidate.get("evidence") if isinstance(candidate, Mapping) else None
    reference_rate = mining_receipt_reference_rate(activities, merit)
    receipt_refused = bool(
        isinstance(evidence, Mapping)
        and "mining_basket_receipt" in evidence
        and not _mining_receipt_admits_decision(evidence, reference_rate)
    )

    def activity_available(activity: Mapping[str, Any]) -> bool:
        return mining_decision_available(activity) and not (
            receipt_refused and activity.get("key") == "sell_mined_resources"
        )

    section = Section(
        "Score : mérites par heure" if lang is None else lang.tr("Score : mérites par heure"), key="score"
    )
    if exclusion:
        section.p(
            f"pas de score : système écarté ({exclusion})"
            if lang is None
            else lang.tr("pas de score : système écarté ({0})").format(
                rank_prose.render(exclusion, rank_prose.RankProseContext(lang, code))
                if rank_prose.is_owned(exclusion)
                else str(exclusion)
            )
        )
        return section
    # les cochées d'abord, la meilleure en tête ; les autres suivent, pour dire ce qu'elles vaudraient. Une activité
    # écartée par la règle de la faction suivie garde son rendement, grisée, après celles qui comptent (décision 6)
    chosen = sorted(
        activities or [],
        key=lambda a: (
            is_chosen(a, ticked) and activity_available(a),
            is_chosen(a, ticked),
            not a.get("avoided"),
            a.get("merits_per_hour") is not None,
            a.get("merits_per_hour") or 0.0,
        ),
        reverse=True,
    )
    if chosen:
        # ce que chaque activité rapporte ici : c'est la première ligne cochée qui donne le score du système
        rows = [
            [
                activity_name(a) + tick_suffix(a, ticked)
                if lang is None
                else activity_name(a, lang=lang, terms_code=code) + tick_suffix(a, ticked, lang=lang, terms_code=code),
                (
                    f"{fmt_merits(a['merits_per_hour'])} mérites/h"
                    if lang is None
                    else lang.tr("{0} mérites/h").format(fmt_merits(a["merits_per_hour"], lang=lang))
                )
                if a.get("merits_per_hour") is not None and activity_available(a)
                else "-",
                str(a.get("confidence") or "-") if activity_available(a) else "-",
                (activity_detail(a) if lang is None else activity_detail(a, lang=lang, terms_code=code))
                if activity_available(a)
                else N_("estimation du minage indisponible")
                if lang is None
                else lang.tr("estimation du minage indisponible"),
            ]
            for a in chosen
        ]
        muted = frozenset(i for i, a in enumerate(chosen) if a.get("avoided") or not activity_available(a))
        section.table(
            Table(
                ["Activité", "Mérites/h", "Conf.", "D'où vient le chiffre"]
                if lang is None
                else [lang.tr("Activité"), lang.tr("Mérites/h"), lang.tr("Conf."), lang.tr("D'où vient le chiffre")],
                rows,
                muted=muted,
                key=ACTIVITIES_TABLE,
            )
        )
        if len(chosen) > 1 and all(activity_available(item) for item in chosen):
            section.note(
                FIRST_ROW_NOTE
                if lang is None
                else BlockText(
                    lang.tr(
                        "Le score du système est celui de la première ligne, la meilleure de tes activités cochées ;"
                        " les activités non cochées sont là pour dire ce qu'elles vaudraient."
                    ),
                    FIRST_ROW_NOTE.key,
                    FIRST_ROW_NOTE.annotations,
                )
            )
        if str(chosen[0].get("key") or "") != "sell_mined_resources":
            section.note(
                "Les facteurs ci-dessous sont ceux du minage : ils n'expliquent pas le score retenu ici."
                if lang is None
                else lang.tr("Les facteurs ci-dessous sont ceux du minage : ils n'expliquent pas le score retenu ici.")
            )
    value = merit.get("merits_per_hour")
    confidence = merit.get("confidence")
    mining = merit.get("merits_per_hour_mining")
    mining_activities = [item for item in activities or [] if item.get("key") == "sell_mined_resources"]
    mining_activity = mining_activities[0] if len(mining_activities) == 1 else None
    mining_unavailable = receipt_refused or bool(mining_activity and not activity_available(mining_activity))
    if mining_unavailable:
        value = mining = None
    blocked_activity = next((item for item in mining_activities if item.get("blocked")), None)
    mining_blocked = blocked_activity is not None
    mining_ambiguous = len(mining_activities) > 1
    mining_avoided = bool(mining_activity and mining_activity.get("avoided") and not mining_blocked)
    if not (mining_unavailable or mining_blocked or mining_ambiguous or mining_avoided):
        placement = ground_placement_text(merit.get("ground_placement"), value, lang or i18n.lang("fr"))
        if placement:
            section.note(placement)
    if isinstance(evidence, Mapping):
        options = evidence.get("mining_ship_options") or ()
        only_refusals = options and all(
            isinstance(option, Mapping) and option.get("merits_per_hour") is None for option in options
        )
        if only_refusals or not (mining_unavailable or mining_blocked or mining_ambiguous):
            _fleet_comparison(section, evidence, lang or i18n.lang("fr"), code)
    if value is not None:
        line = (
            f"≈ {fmt_merits(value)} mérites/h, confiance {confidence or '?'}"
            if lang is None
            else lang.tr("≈ {0} mérites/h, confiance {1}").format(fmt_merits(value, lang=lang), confidence or "?")
        )
        if mining is not None and abs(float(mining) - float(value)) > 1.0:
            line += (
                f" ; ≈ {fmt_merits(mining)} mérites/h au minage seul, hors trajet et vente"
                if lang is None
                else lang.tr(" ; ≈ {0} mérites/h au minage seul, hors trajet et vente").format(
                    fmt_merits(mining, lang=lang)
                )
            )
        section.strong(line)
        if confidence in CONFIDENCE_HELP:
            section.note(
                CONFIDENCE_HELP[confidence] if lang is None else confidence_help(confidence, lang=lang, terms_code=code)
            )
    elif mining is not None and not mining_blocked and not mining_ambiguous:
        mining_line = BlockText(
            f"≈ {fmt_merits(mining)} mérites/h au minage seul, hors trajet et vente"
            if lang is None
            else lang.tr("≈ {0} mérites/h au minage seul, hors trajet et vente").format(fmt_merits(mining, lang=lang)),
            "score_mining_only",
        )
        if mining_avoided:
            section.note(mining_line)
            reason = (
                activity_detail(mining_activity)
                if lang is None
                else activity_detail(mining_activity, lang=lang, terms_code=code)
            )
            section.note(
                BlockText(
                    f"Activité écartée du classement : {reason}"
                    if lang is None
                    else lang.tr("Activité écartée du classement : {0}").format(reason),
                    "score_mining_avoidance",
                )
            )
        else:
            section.strong(mining_line)
        section.p(
            Gap(
                "aucun score de boucle retenu" if lang is None else lang.tr("aucun score de boucle retenu"),
                "score",
            )
        )
    elif mining_unavailable:
        section.p(
            Gap(
                N_("estimation du minage indisponible")
                if lang is None
                else lang.tr("estimation du minage indisponible"),
                "score",
            )
        )
    elif mining_blocked or mining_ambiguous:
        section.p(
            Gap("aucun score de boucle retenu" if lang is None else lang.tr("aucun score de boucle retenu"), "score")
        )
    elif merit.get("method_unknown"):
        section.p(
            "site ou méthode de minage à confirmer"
            if lang is None
            else lang.tr("site ou méthode de minage à confirmer")
        )
    else:
        section.p(
            NO_SCORE
            if lang is None
            else Gap(
                lang.tr("pas de score : il faut un prix retenu et un débit mesuré ou une règle de débit"),
                NO_SCORE.key,
                NO_SCORE.annotations,
            )
        )
    rows: list[list[str]] = []
    _historical_basket_section(
        section,
        candidate,
        merit,
        lang=lang,
        code=code,
        mining_unavailable=mining_unavailable,
        reference_rate=reference_rate,
    )
    receipt = evidence.get("mining_basket_receipt") if isinstance(evidence, Mapping) else None
    history_unlinked = isinstance(receipt, Mapping) and receipt.get("branch") in ("historical", "ratio")
    for label, key, unit in ((N_("débit"), "tons_per_hour", "t/h"), (N_("valeur"), "merits_per_ton", "mérites/t")):
        factor = merit.get(key) or {}
        if factor:
            if (key == "merits_per_ton" and (mining_blocked or mining_unavailable)) or (
                key == "tons_per_hour" and history_unlinked and mining_unavailable
            ):
                factor = {**factor, "value": None, "source": None, "detail": ""}
            elif lang is not None and key == "merits_per_ton" and merit.get("method_unknown"):
                factor = {**factor, "detail": lang.tr("site ou méthode de minage à confirmer")}
            elif key == "merits_per_ton" and candidate is not None:
                evidence = candidate.get("evidence")
                if not isinstance(evidence, Mapping) or "mining_basket_receipt" not in evidence:
                    factor = {
                        **factor,
                        "detail": N_("Détail de ce calcul antérieur indisponible.")
                        if lang is None
                        else lang.tr("Détail de ce calcul antérieur indisponible."),
                    }
            rows.append(
                [
                    label if lang is None else lang.tr(label),
                    _factor_value(factor, unit) if lang is None else _factor_value(factor, unit, lang=lang),
                    _factor_source(factor) if lang is None else _factor_source(factor, lang=lang, terms_code=code),
                ]
            )
    if merit.get("activity"):
        bonus = float(merit.get("bonus") or 0.0)
        rows.append(
            [
                "effet" if lang is None else lang.tr("effet"),
                _effect(merit["activity"]) if lang is None else marked_term("effect", merit["activity"], code),
                (f"bonus {bonus:+.0%} de ta puissance" if bonus else "sans bonus")
                if lang is None
                else lang.tr("bonus {0} de ta puissance").format(lang.pct(bonus, digits=0, signed=True))
                if bonus
                else lang.tr("sans bonus"),
            ]
        )
    vulnerability = float(merit.get("vulnerability") or 1.0)
    if vulnerability != 1.0:
        rows.append(
            [
                "vulnérabilité" if lang is None else lang.tr("vulnérabilité"),
                f"×{vulnerability:g}".replace(".", ",")
                if lang is None
                else f"×{vulnerability:g}".replace(".", "," if lang.source else "."),
                mining_vulnerability_evidence(
                    merit.get("target_power") or (lang or i18n.lang("fr")).tr("puissance visée"), lang
                ),
            ]
        )
    ethos = float(merit.get("ethos") or 1.0)
    if ethos != 1.0:
        rows.append(
            [
                "éthos" if lang is None else lang.tr("éthos"),
                f"×{ethos:g}".replace(".", ",")
                if lang is None
                else f"×{ethos:g}".replace(".", "," if lang.source else "."),
                "ta puissance favorise la vente de minerai dans cet effet"
                if lang is None
                else lang.tr("ta puissance favorise la vente de minerai dans cet effet"),
            ]
        )
    penalty = merit.get("penalty") or {}
    if penalty.get("value") is not None:
        rows.append(
            [
                "pénalités" if lang is None else lang.tr("pénalités"),
                f"×{float(penalty['value']):g}"
                if lang is None
                else f"×{float(penalty['value']):g}".replace(".", "," if lang.source else "."),
                _factor_source(penalty) if lang is None else _factor_source(penalty, lang=lang, terms_code=code),
            ]
        )
    elif penalty.get("detail"):
        rows.append(
            [
                "pénalités" if lang is None else lang.tr("pénalités"),
                "-",
                str(penalty["detail"])
                if lang is None
                else rank_prose.render(penalty["detail"], rank_prose.RankProseContext(lang, code))
                if rank_prose.is_owned(penalty["detail"])
                else str(penalty["detail"]),
            ]
        )
    hold = hold_text(merit) if lang is None else hold_text(merit, lang=lang, terms_code=code)
    if hold:
        # la part de la soute que la station retenue absorbe : le score en est multiplié
        share = float(merit.get("demand_share") or 0.0)
        rows.append(
            [
                "soute" if lang is None else lang.tr("soute"),
                f"×{min(1.0, share):.2f}".replace(".", ",")
                if lang is None
                else f"×{min(1.0, share):.2f}".replace(".", "," if lang.source else "."),
                hold.removeprefix("soute : ") if lang is None else hold,
            ]
        )
    if merit.get("price") is not None:
        why = "vente indicative" if lang is None else lang.tr("vente indicative")
        rows.append(
            [
                "prix retenu" if lang is None else lang.tr("prix retenu"),
                f"{_num(merit['price'])} cr/t"
                if lang is None
                else lang.tr("{0} cr/t").format(_num(merit["price"], lang=lang)),
                why,
            ]
        )
    if rows:
        section.table(
            Table(
                ("Facteur", "Valeur", "Source")
                if lang is None
                else (lang.tr("Facteur"), lang.tr("Valeur"), lang.tr("Source")),
                rows,
                strong=frozenset({1}),
            )
        )
    measured = (
        measured_text(merit.get("measured"))
        if lang is None
        else measured_text(merit.get("measured"), lang=lang, terms_code=code)
    )
    if measured:
        section.note(measured[0].upper() + measured[1:] + ".")
    notes_seen: set[str] = set()
    visible_notes, loop_note_hidden = project_mining_notes(merit, evidence)
    for note in visible_notes:
        if str(note) != str(penalty.get("detail") or ""):
            rendered_note = (
                str(note)
                if lang is None
                else rank_prose.render(note, rank_prose.RankProseContext(lang, code))
                if rank_prose.is_owned(note)
                else str(note)
            )
            section.note(rendered_note)
            notes_seen.add(rendered_note)
    if loop_note_hidden:
        section.note(
            N_("Certains détails du calcul sont indisponibles.")
            if lang is None
            else lang.tr("Certains détails du calcul sont indisponibles.")
        )
    if blocked_activity is not None:
        reason = (
            activity_detail(blocked_activity)
            if lang is None
            else activity_detail(blocked_activity, lang=lang, terms_code=code)
        ) or str(blocked_activity.get("blocked") or "")
        if reason and reason not in notes_seen:
            section.note(reason)
    return section


def tools_text(signature: str, rules: GameRules, *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Render session tools with the captured prose and native-client context when supplied."""
    if lang is None:
        return rules.tool_label(
            signature, short=True, name_of=lambda family: marked_term("mining_tool", family, short=True)
        )
    code = terms_code if terms_code is not None else lang.code
    with rank_prose.structured():
        message = rules.tool_label(
            signature,
            code,
            short=True,
            name_of=lambda family: marked_term("mining_tool", family, code, short=True),
        )
    return rank_prose.render(message, rank_prose.RankProseContext(lang, code))


def session_tool_text(
    row: Mapping[str, Any], rules: GameRules | None, *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """Describe the observed ship tools or Rhino rigs and harvests without changing their guards."""
    if row.get("vehicle"):
        rigs = row.get("rigs")
        collections = int(row.get("collections") or 0)
        if lang is None:
            what = f"{rigs} foreuse{'s' if int(rigs) > 1 else ''}" if rigs else "essai"
            return f"Rhino, {what} ({collections} récolte{'s' if collections > 1 else ''})"
        what = lang.ntr(*Nn_("{0} foreuse", "{0} foreuses"), int(rigs)).format(rigs) if rigs else lang.tr(N_("essai"))
        harvests = lang.ntr(*Nn_("{0} récolte", "{0} récoltes"), collections).format(collections)
        return lang.tr(N_("{0}, {1} ({2})")).format("Rhino", what, harvests)
    if rules is not None and row.get("tools"):
        return (
            tools_text(row["tools"], rules)
            if lang is None
            else tools_text(row["tools"], rules, lang=lang, terms_code=terms_code)
        )
    return "-"


def _recorded_count(value: Any, lang: Lang | None) -> str:
    """Group integer journal counts and preserve other representations from older rows."""
    return lang.quantity(value) if lang is not None and type(value) is int else str(value)


def _session_row(
    row: dict[str, Any],
    system_name: str,
    rules: GameRules | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[str]:
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    refined = json.loads(row["refined"]) if row.get("refined") else {}
    goods = ", ".join(
        "{} {}".format(
            _commodity(k, short=True)
            if lang is None
            else (marked_term("commodity", k, code, short=True) if k else "-"),
            _recorded_count(v, lang),
        )
        for k, v in sorted(refined.items(), key=lambda kv: -kv[1])
    )
    try:
        ejected = json.loads(row["ejected"]) if row.get("ejected") else {}
    except ValueError:
        ejected = {}
    thrown = sum(v for v in ejected.values() if isinstance(v, int)) if isinstance(ejected, dict) else 0
    if thrown:
        goods += (
            f" ; {thrown} t larguées"
            if lang is None
            else lang.tr(N_(" ; {0} t larguées")).format(lang.quantity(thrown))
        )
    res = (
        (
            _res_name(row["res_class"])
            if lang is None
            else marked_term("site", row["res_class"], code, short=True)
            if terms.canonical("site", row["res_class"])
            else str(row["res_class"] or "?")
        )
        if row.get("res_class")
        else "-"
    )
    rate = row.get("tons_per_hour")
    rate_text = "-" if not rate else f"{rate:.0f}" if lang is None else lang.grouped_decimal(rate, 0)
    return [
        trials.fmt_stamp(row["started_at"], lang=lang),
        _short(row["body_name"], system_name)
        if row.get("body_name")
        else "anneau inconnu"
        if lang is None
        else lang.tr(N_("anneau inconnu")),
        res,
        session_tool_text(row, rules)
        if lang is None
        else session_tool_text(row, rules, lang=lang, terms_code=terms_code),
        trials.fmt_duration(row["duration_s"]),
        _recorded_count(row["tons"], lang),
        rate_text,
        _recorded_count(row.get("prospected") or 0, lang),
        goods,
    ]


def _sale_row(row: dict[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> list[str]:
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    gain, per_ton = row.get("merits"), row.get("merits_per_ton")
    gain_text = "-" if gain is None else _recorded_count(gain, lang)
    rate_text = "-" if per_ton is None else f"{per_ton:.1f}" if lang is None else lang.grouped_decimal(per_ton, 1)
    return [
        trials.fmt_stamp(row["sold_at"], lang=lang),
        _commodity(row["commodity"])
        if lang is None
        else marked_term("commodity", row["commodity"], code)
        if row["commodity"]
        else "-",
        _recorded_count(row["tons"], lang),
        _num(row.get("sell_price"), lang=lang),
        row.get("station_name") or ("station inconnue" if lang is None else lang.tr(N_("station inconnue"))),
        gain_text,
        rate_text,
        sale_control(row) if lang is None else sale_control(row, lang=lang, terms_code=terms_code),
    ]


def _ledger_row(row: dict[str, Any], system_name: str, *, lang: Lang | None = None) -> list[str]:
    predicted, ratio = ("Indisponible" if lang is None else lang.tr(N_("Indisponible"))), "-"
    if comparison := trials.tracked_prediction(row, lang or i18n.interface()):
        predicted, ratio = comparison
    measured = (
        f"{fmt_merits(row['measured_per_hour'])} ({row['merits']} mérites en {trials.fmt_duration(row['loop_s'])})"
        if lang is None
        else lang.tr(N_("{0} ({1} mérites en {2})")).format(
            fmt_merits(row["measured_per_hour"], lang=lang),
            _recorded_count(row["merits"], lang),
            trials.fmt_duration(row["loop_s"]),
        )
    )
    return [
        trials.fmt_stamp(row["started_at"], lang=lang),
        _short(row["body_name"], system_name) if row.get("body_name") else "?",
        predicted,
        measured,
        mining_cell(row) if lang is None else mining_cell(row, lang=lang),
        ratio,
    ]


def mining_cell(row: dict[str, Any], *, lang: Lang | None = None) -> str:
    """Describe the existing merit rate per hour spent mining and its optional details."""
    if row.get("mining_per_hour") is None:
        return "-"
    text = fmt_merits(row["mining_per_hour"], lang=lang)
    details = (
        [
            (
                f"{trials.fmt_duration(row['duration_s'])} minées"
                if lang is None
                else lang.tr(N_("{0} minées")).format(trials.fmt_duration(row["duration_s"]))
            )
        ]
        if row.get("duration_s")
        else []
    )
    if row.get("mined_share") is not None:
        details.append(
            f"{float(row['mined_share']):.0%} de la boucle"
            if lang is None
            else lang.tr(N_("{0} de la boucle")).format(lang.pct(float(row["mined_share"]), digits=0))
        )
    return text + (f" ({', '.join(details)})" if details else "")


def _trials_rows(
    summary: dict[str, Any],
    rules: GameRules | None,
    donations: list[dict[str, Any]] | None = None,
    candidate: dict[str, Any] | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[list[str]]:
    """Ce que tes essais ici disent, ligne par ligne : mérites, rendement, vendu, miné, taux, dons.

    La phrase fourre-tout d'avant mélangeait tout ; ce qu'on veut lire, c'est combien de mérites pour combien de
    tonnes, de quoi, à quel prix.
    """
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    rows: list[list[str]] = []
    gift = (
        _donations_text(donations or [], candidate)
        if lang is None
        else _donations_text(donations or [], candidate, lang=lang, terms_code=terms_code)
    )
    if not (summary.get("sessions") or summary.get("sales")):
        return [["Dons" if lang is None else lang.tr(N_("Dons")), gift]] if gift else []
    if summary.get("merits"):
        text = (
            f"{_num(summary['merits'])} sur {summary.get('paired_sales') or 0} vente(s) appariée(s)"
            if lang is None
            else lang.ntr(
                *Nn_("{0} sur {1} vente appariée", "{0} sur {1} ventes appariées"), summary.get("paired_sales") or 0
            ).format(_num(summary["merits"], lang=lang), lang.quantity(summary.get("paired_sales") or 0))
        )
        # des points de sape dans un système sapé seulement, au taux de la sape du fichier de règles, vente par
        # vente : la somme des parties entières, comme le jeu ; ailleurs le taux n'est pas le même. L'avantage
        # d'escadron et la cible du jour relevée, qui majoraient la vente sans majorer les points, en sont retirés
        values = summary.get("merit_values") or []
        boosts = summary.get("merit_boosts") or [[0.0, 0.0]] * len(values)
        sapped = (candidate or {}).get("pp_activity") == "undermining"
        points = (
            sum(
                rules.control_points(value, squadron=float(boost[0]), focus=float(boost[1])) or 0
                for value, boost in zip(values, boosts, strict=False)
            )
            if rules and sapped
            else None
        )
        if points and rules:
            rates: list[str] = []
            for boost in boosts[: len(values)]:
                value = rules.merits_per_cp("undermining", squadron=float(boost[0]), focus=float(boost[1]))
                rate = tracking.rate_text(value) if lang is None else tracking.rate_text(value, form=lang)
                if rate not in rates:
                    rates.append(rate)
            text += (
                f", soit {_num(points)} points de déstabilisation ({' / '.join(rates)} mérites par point)"
                if lang is None
                else lang.tr(N_(", soit {0} points de contrôle en {1} ({2} mérites par point)")).format(
                    _num(points, lang=lang), marked_term("effect", "undermining", code), " / ".join(rates)
                )
            )
        rows.append(["Mérites" if lang is None else lang.tr(N_("Mérites")), text])
    # le contrôle de tes ventes, pas un rendement : les mérites attendus portent déjà les pénalités du système (le
    # rendement mesuré ici se lit une seule fois, dans « Règles retenues ici »), la cible relevée et l'escadron
    ratio = summary.get("control_ratio")
    if ratio:
        expected = summary.get("expected_merits") or 0.0
        rows.append(
            [
                "Reçu / attendu" if lang is None else lang.tr(N_("Reçu / attendu")),
                (
                    f"{_num(summary.get('expected_paid') or 0)} mérites reçus pour {_num(round(expected))} attendus"
                    f" ({float(ratio) - 1.0:+.0%}), pénalités du système, cible relevée et avantage d'escadron compris"
                )
                if lang is None
                else lang.tr(
                    N_(
                        "{0} mérites reçus pour {1} attendus ({2}), "
                        "pénalités du système, cible relevée et avantage d'escadron compris"
                    )
                ).format(
                    _num(summary.get("expected_paid") or 0, lang=lang),
                    _num(round(expected), lang=lang),
                    lang.pct(float(ratio) - 1.0, digits=0, signed=True),
                ),
            ]
        )
    sold = summary.get("sold_by") or {}
    if sold:
        parts = []
        for commodity, entry in sorted(sold.items(), key=lambda kv: -float(kv[1].get("tons") or 0))[:4]:
            tons = float(entry.get("tons") or 0)
            price = float(entry.get("credits") or 0) / tons if tons else 0.0
            item = (
                f"{_commodity(commodity)} {_num(round(tons))} t à {_num(round(price))} cr/t"
                if lang is None
                else lang.tr(N_("{0} {1} t à {2} cr/t")).format(
                    marked_term("commodity", commodity, code) if commodity else "-",
                    _num(round(tons), lang=lang),
                    _num(round(price), lang=lang),
                )
            )
            if entry.get("merits"):
                item += (
                    f" ({_num(round(float(entry['merits'])))} mérites)"
                    if lang is None
                    else lang.tr(N_(" ({0} mérites)")).format(_num(entry["merits"], lang=lang))
                )
            parts.append(item)
        rows.append(
            [
                "Vendu" if lang is None else lang.tr(N_("Vendu")),
                f"{_num(summary.get('sold_tons'))} t en {summary.get('sales')} vente(s) : " + " ; ".join(parts)
                if lang is None
                else lang.ntr(
                    *Nn_("{0} t en {1} vente : {2}", "{0} t en {1} ventes : {2}"), summary.get("sales")
                ).format(
                    _num(summary.get("sold_tons"), lang=lang),
                    lang.quantity(summary.get("sales")),
                    lang.tr(" ; ").join(parts),
                ),
            ]
        )
    # ce que ta façon de miner a coûté, à part de ce que le système paie (le rendement ne les compte plus)
    lost = []
    if summary.get("backlog_tons"):
        lost.append(
            f"≈ {_num(summary['backlog_tons'])} t rendues par la raffinerie après soute pleine"
            if lang is None
            else lang.tr(N_("≈ {0} t rendues par la raffinerie après soute pleine")).format(
                _num(summary["backlog_tons"], lang=lang)
            )
        )
    if summary.get("quay_tons"):
        lost.append(
            f"{_num(summary['quay_tons'])} t sorties de la raffinerie à quai"
            if lang is None
            else lang.tr(N_("{0} t sorties de la raffinerie à quai")).format(_num(summary["quay_tons"], lang=lang))
        )
    if summary.get("carrier_tons"):
        lost.append(
            f"{_num(summary['carrier_tons'])} t reprises du carrier"
            if lang is None
            else lang.tr(N_("{0} t reprises du carrier")).format(_num(summary["carrier_tons"], lang=lang))
        )
    if lost:
        rows.append(
            [
                "Sans mérite" if lang is None else lang.tr(N_("Sans mérite")),
                " ; ".join(lost) if lang is None else lang.tr(" ; ").join(lost),
            ]
        )
    if summary.get("sessions"):
        mined = (
            f"{_num(summary.get('tons'))} t en {trials.fmt_duration(summary.get('mining_seconds'))}"
            if lang is None
            else lang.tr(N_("{0} t en {1}")).format(
                _num(summary.get("tons"), lang=lang), trials.fmt_duration(summary.get("mining_seconds"))
            )
        )
        if summary.get("tons_per_hour"):
            mined += (
                f", {summary['tons_per_hour']:.0f} t/h"
                if lang is None
                else lang.tr(N_(", {0} t/h")).format(fmt_merits(summary["tons_per_hour"], lang=lang))
            )
        mined += (
            f", {summary['sessions']} session(s)"
            if lang is None
            else lang.ntr(*Nn_(", {0} session", ", {0} sessions"), summary["sessions"]).format(
                lang.quantity(summary["sessions"])
            )
        )
        rows.append(["Miné" if lang is None else lang.tr(N_("Miné")), mined])
    rates = []
    if summary.get("merits_per_ton") is not None:
        rates.append(
            f"{summary['merits_per_ton']:.1f} mérites/t"
            if lang is None
            else lang.tr(N_("{0} mérites/t")).format(lang.grouped_decimal(summary["merits_per_ton"], 1))
        )
    if summary.get("merits_per_hour_mining") is not None:
        rates.append(
            f"{fmt_merits(summary['merits_per_hour_mining'])} mérites/h au minage"
            if lang is None
            else lang.tr(N_("{0} mérites/h au minage")).format(fmt_merits(summary["merits_per_hour_mining"], lang=lang))
        )
    if summary.get("merits_per_hour") is not None:
        rates.append(
            f"{fmt_merits(summary['merits_per_hour'])} mérites/h en boucle ({summary.get('loops') or 0} mesurée(s))"
            if lang is None
            else lang.ntr(
                *Nn_("{0} mérites/h en boucle ({1} boucle mesurée)", "{0} mérites/h en boucle ({1} boucles mesurées)"),
                summary.get("loops") or 0,
            ).format(fmt_merits(summary["merits_per_hour"], lang=lang), lang.quantity(summary.get("loops") or 0))
        )
    if rates:
        rows.append(
            [
                "Taux" if lang is None else lang.tr(N_("Taux")),
                " ; ".join(rates) if lang is None else lang.tr(" ; ").join(rates),
            ]
        )
    if gift:
        rows.append(["Dons" if lang is None else lang.tr(N_("Dons")), gift])
    return rows


def _donations_text(
    donations: list[dict[str, Any]],
    candidate: dict[str, Any] | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> str | None:
    """« 3 dons payés sur 3 : 29 à 30 mérites par million donné (Undermining) » : le taux du système que sondent tes
    dons de crédits, sans la vulnérabilité à la vente de minerai (un don ne la porte pas). Avec la table, le rendement
    qu'ils annoncent, recoupé avec celui de tes ventes ici quand il y en a : deux mesures indépendantes du même taux,
    qui doivent s'accorder (dans un système de Zemina Torval, c'est ce qui prouve la vulnérabilité)."""
    paid = [d for d in donations if d.get("merits") and d.get("amount")]
    if not donations:
        return None
    if not paid:
        return (
            f"{len(donations)} don(s), aucun mérite apparié"
            if lang is None
            else lang.ntr(
                *Nn_("{0} don, aucun mérite apparié", "{0} dons, aucun mérite apparié"), len(donations)
            ).format(lang.num(len(donations)))
        )
    low = max(float(d["merits"]) / float(d["amount"]) for d in paid) * 1e6
    high = min(float(d["merits"] + 1) / float(d["amount"]) for d in paid) * 1e6
    ui = lang or i18n.lang("fr")
    if low < high:
        rate = ui.tr(N_("{0} à {1} mérites par million donné")).format(ui.decimal(low, 1), ui.decimal(high, 1))
    else:
        rate = (
            "taux variable d'un don à l'autre (cycles différents ?)"
            if lang is None
            else lang.tr(N_("taux variable d'un don à l'autre (cycles différents ?)"))
        )
    activities = sorted({str(d.get("pp_activity")) for d in paid if d.get("pp_activity")})
    where = (
        " ("
        + ", ".join(
            _effect(a)
            if lang is None
            else marked_term("effect", a, terms_code if terms_code is not None else lang.code)
            for a in activities
        )
        + ")"
        if activities
        else ""
    )
    if lang is None:
        text = f"{len(paid)} don(s) payé(s) sur {len(donations)} : {rate}{where}"
    else:
        paid_text = lang.ntr(*Nn_("{0} don payé", "{0} dons payés"), len(paid)).format(lang.num(len(paid)))
        total_text = lang.ntr(*Nn_("{0} don", "{0} dons"), len(donations)).format(lang.num(len(donations)))
        text = lang.tr(N_("{0} sur {1} : {2}{3}")).format(paid_text, total_text, rate, where)
    announced = (candidate or {}).get("donation_ratio")
    if announced is not None:
        reference = float(announced)
        text += ui.tr(N_(" ; pénalités annoncées ×{0}")).format(ui.decimal(reference, 2))
        sales = (candidate or {}).get("sales_ratio")
        if sales is not None:
            if reference:
                gap = float(sales) / reference - 1.0
                difference = f"{gap:+.0%}" if lang is None else lang.pct(gap, digits=0, signed=True)
            else:
                difference = ui.tr(N_("écart relatif indéterminé"))
            text += ui.tr(N_(", tes ventes ici ×{0} ({1})")).format(ui.decimal(float(sales), 2), difference)
    return text


def _trials_section(
    data: dict[str, Any],
    system_name: str,
    rules: GameRules | None = None,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> Section:
    """Tes sessions ici : synthèse, sessions, ventes (avec leur contrôle), prédictions contre réalité, passages."""
    section = Section("Tes sessions ici" if lang is None else lang.tr(N_("Tes sessions ici")), key="trials")
    summary = data.get("trials") or {}
    rows = (
        _trials_rows(summary, rules, data.get("donations"), data.get("candidate"))
        if lang is None
        else _trials_rows(
            summary, rules, data.get("donations"), data.get("candidate"), lang=lang, terms_code=terms_code
        )
    )
    if rows:
        section.table(
            Table(
                ("Mesure", "Valeur") if lang is None else (lang.tr(N_("Mesure")), lang.tr(N_("Valeur"))),
                rows,
                highlight=frozenset({0}),
            )
        )
    else:
        section.p(NO_TRIALS)
    sessions = data.get("sessions") or []
    if sessions:
        section.table(
            Table(
                ("Début (UTC)", "Site", "RES", "Outil", "Durée", "t", "t/h", "Prosp.", "Raffiné")
                if lang is None
                else tuple(
                    lang.tr(column)
                    for column in (
                        N_("Début (UTC)"),
                        N_("Site"),
                        N_("RES"),
                        N_("Outil"),
                        N_("Durée"),
                        N_("t"),
                        N_("t/h"),
                        N_("Prosp."),
                        N_("Raffiné"),
                    )
                ),
                [
                    _session_row(row, system_name, rules)
                    if lang is None
                    else _session_row(row, system_name, rules, lang=lang, terms_code=terms_code)
                    for row in sessions
                ],
                numeric=frozenset({5, 6, 7}),
            )
        )
    sales = data.get("sales") or []
    if sales:
        section.table(
            Table(
                ("Vente (UTC)", "Marchandise", "t", "cr/t", "Station", "Mérites", "Mérites/t", "Contrôle")
                if lang is None
                else tuple(
                    lang.tr(column)
                    for column in (
                        N_("Vente (UTC)"),
                        N_("Marchandise"),
                        N_("t"),
                        N_("cr/t"),
                        N_("Station"),
                        N_("Mérites"),
                        N_("Mérites/t"),
                        N_("Contrôle"),
                    )
                ),
                [_sale_row(row) if lang is None else _sale_row(row, lang=lang, terms_code=terms_code) for row in sales],
                numeric=frozenset({2, 3, 5, 6}),
                strong=frozenset({6}),
            )
        )
    ledger = data.get("ledger") or []
    if ledger:
        section.p(
            "Prédictions contre réalité, une ligne par boucle mesurée :"
            if lang is None
            else lang.tr(N_("Prédictions contre réalité, une ligne par boucle mesurée :"))
        )
        note = N_("Comparaison indisponible : chronologie des prédictions non confirmée.")
        if any(row.get("prediction_status") in {"tracked_outing", "changed_outing"} for row in ledger):
            note = N_("Les prévisions datent du choix de la sortie dans l’écran Destinations.")
        section.note(note if lang is None else lang.tr(note))
        section.table(
            Table(
                (
                    "Début (UTC)",
                    "Anneau",
                    "Prévu (mérites/h)",
                    "Boucle (mérites/h)",
                    "Minage (mérites/h)",
                    "Rapport",
                )
                if lang is None
                else tuple(
                    lang.tr(column)
                    for column in (
                        N_("Début (UTC)"),
                        N_("Anneau"),
                        N_("Prévu (mérites/h)"),
                        N_("Boucle (mérites/h)"),
                        N_("Minage (mérites/h)"),
                    )
                )
                + (lang.pgettext("mining loop ratio", "Rapport"),),
                [
                    _ledger_row(row, system_name) if lang is None else _ledger_row(row, system_name, lang=lang)
                    for row in ledger
                ],
                numeric=frozenset({2, 5}),
            )
        )
    overall = data.get("overall_undermining") or {}
    if overall.get("sessions") or overall.get("sales"):
        section.note(
            f"Référence, toutes cibles confondues en {_effect('undermining')} : " + trials.summary_line(overall)
            if lang is None
            else lang.tr(N_("Référence, toutes cibles confondues en {0} : {1}")).format(
                marked_term("effect", "undermining", terms_code if terms_code is not None else lang.code),
                trials.summary_line(overall, lang=lang),
            )
        )
    visits = data.get("visits") or []
    if visits:
        last = visits[0]
        honk = N_("honk") if last.get("honk_at") else N_("sans honk")
        seen = N_("carrier vu") if last.get("carrier_seen_at") else N_("pas de carrier vu")
        if lang is None:
            section.p(f"Passages : {len(visits)} récent(s), dernier le {fmt_day(last['arrived_at'])} ({honk}, {seen})")
        else:
            section.p(
                lang.ntr(
                    *Nn_(
                        "Passages : {0} récent, dernier le {1} ({2}, {3})",
                        "Passages : {0} récents, dernier le {1} ({2}, {3})",
                    ),
                    len(visits),
                ).format(
                    lang.quantity(len(visits)), fmt_day(last["arrived_at"], lang=lang), lang.tr(honk), lang.tr(seen)
                )
            )
    return section


def _rearm_retained(c: Mapping[str, Any], *, lang: Lang | None = None) -> str | None:
    """La station qui paie plus la marchandise retenue quand l'évaluation a retenu une station qui a le réarmement
    (les drones s'y rachètent sans détour, `candidates._rearm_sale`) ; None quand la vente retenue est la mieux
    payée."""
    price = c.get("best_sell_price")
    if price is None:
        return None
    better = [
        o
        for o in (c.get("evidence") or {}).get("alternatives") or c.get("alternatives") or []
        if o.get("usable")
        and o.get("commodity") == c.get("best_commodity")
        and o.get("station") != c.get("best_station")
        and int(o.get("sell_price") or 0) > int(price)
    ]
    if not better:
        return None
    top = max(better, key=lambda o: int(o.get("sell_price") or 0))
    return (
        f"{top.get('station') or '?'} ({_num(top.get('sell_price'))} cr/t)"
        if lang is None
        else lang.tr("{0} ({1} cr/t)").format(top.get("station") or "?", lang.num(top.get("sell_price")))
    )


def _dropped_on(site: str | None, sites: list[dict[str, Any]], system_name: str) -> bool:
    """Un drop de supercroisière est-il déjà enregistré sur cet anneau ?"""
    if not site:
        return False
    key = ring_key(site, system_name)
    for entry in sites:
        if ring_key(entry.get("ring"), system_name) != key:
            continue
        if any(source.get("kind") == "drop" for source in entry.get("sources") or []):
            return True
    return False


def ground_task_body(c: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the full body selected for the existing planetary prospecting task."""
    if c.get("site_kind") != "body":
        return {}
    best = next(
        (
            option
            for option in (c.get("evidence") or {}).get("alternatives") or []
            if option.get("commodity") == c.get("best_commodity") and option.get("method") == "planetary"
        ),
        None,
    )
    return (best or {}).get("body") or {}


def ground_task(c: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> str | None:
    """Describe the existing planetary task, optionally in captured UI/client languages."""
    if c.get("site_kind") != "body":
        return None
    body = ground_task_body(c)
    if (body.get("refined") or {}).get(c.get("best_commodity")) or c.get("best_commodity") in (body.get("noted") or ()):
        return None
    if lang is None:
        target = _commodity(c["best_commodity"]) if c.get("best_commodity") else "la marchandise visée"
        where = _short(body.get("name"), str(c.get("system_name") or "")) if body.get("name") else "le corps retenu"
        return f"repérer au Rhino les gisements de {target} sur {where} et noter leurs emplacements (« Au sol »)"
    code = terms_code if terms_code is not None else lang.code
    target = (
        marked_term("commodity", c["best_commodity"], code)
        if c.get("best_commodity")
        else lang.tr(N_("la marchandise visée"))
    )
    where = (
        _short(body.get("name"), str(c.get("system_name") or ""))
        if body.get("name")
        else lang.tr(N_("le corps retenu"))
    )
    return lang.tr(N_("repérer au Rhino les gisements de {0} sur {1} et noter leurs emplacements (« {2} »)")).format(
        target, where, lang.tr(N_("Au sol"))
    )


def routine_items(
    data: Mapping[str, Any],
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    routine_drop_advice: Msg | Arg | None = None,
) -> list[tuple[str, str]]:
    """Keep native task selection and order, opting only owned shells into captured languages.

    Only an exact producer-owned advice node may cross the document's canonical boundary.
    Received strings remain opaque, and the canonical path ignores the transient argument.
    """
    c = data.get("candidate") or {}
    evidence = c.get("evidence") or {}
    if exclusion_reason(c):
        return []
    code = terms_code if terms_code is not None else lang.code if lang is not None else None
    routine: list[tuple[str, str]] = []
    if c.get("carrier_status") not in ("absent", "présent", "sans objet"):
        minutes = rules.verification.carrier_absence_min_dwell_seconds // 60
        routine.append(
            (
                "honk",
                f"honk FSS à l'arrivée et rester au moins {minutes} min dans le système"
                if lang is None
                else lang.tr(N_("honk FSS à l'arrivée et rester au moins {0} min dans le système")).format(minutes),
            )
        )
    system_name = str(c.get("system_name") or "")
    # là où l'on mine : l'appui d'une acquisition, sinon ici
    mining_name = str((evidence.get("acquisition_source") or {}).get("name") or system_name)
    best = next((o for o in evidence.get("alternatives") or [] if o.get("commodity") == c.get("best_commodity")), None)
    site = best.get("site") if best else None
    if (
        (c.get("res_source") != "drop" or mining_name != system_name)
        and c.get("site_kind") != "body"
        and not _dropped_on(site, evidence.get("sites") or [], mining_name)
    ):
        advice = evidence.get("drop_advice")
        if lang is not None and rank_prose.is_owned(routine_drop_advice):
            advice = rank_prose.render(routine_drop_advice, rank_prose.RankProseContext(lang, code))
        routine.append(
            (
                "drop",
                (
                    f"rejoindre le RES depuis la supercroisière : {advice}"
                    if advice
                    else "rejoindre le RES depuis la supercroisière (le drop enregistre le niveau et l'anneau)"
                )
                if lang is None
                else (
                    lang.tr(N_("rejoindre le RES depuis la supercroisière : {0}")).format(advice)
                    if advice
                    else lang.tr(
                        N_("rejoindre le RES depuis la supercroisière (le drop enregistre le niveau et l'anneau)")
                    )
                ),
            )
        )
    site_keys = [s.get("key") for s in evidence.get("sites") or []]
    # Include the selected support ring's recorded prospecting even when its sites and RES are unknown.
    measured_ring = site or ((best or {}).get("prospect") or {}).get("ring")
    if measured_ring:
        site_keys.append(ring_key(measured_ring, mining_name))
    ground = c.get("site_kind") == "body"
    if ground:
        task = ground_task(c) if lang is None else ground_task(c, lang=lang, terms_code=code)
        if task:
            routine.append(("ground", task))
    elif c.get("best_method") in {"abrasion", "subsurface", "core"}:
        instruction = N_("Mesurer le débit d’extraction avec l’outil choisi.")
        routine.append(("prospect", tr(instruction) if lang is None else lang.tr(instruction)))
    elif not any((evidence.get("prospecting") or {}).get(k or "") for k in site_keys):
        target = (
            (_commodity(c["best_commodity"]) if c.get("best_commodity") else "la marchandise visée")
            if lang is None
            else (
                marked_term("commodity", c["best_commodity"], code)
                if c.get("best_commodity")
                else lang.tr(N_("la marchandise visée"))
            )
        )
        routine.append(
            (
                "prospect",
                f"prospecter et noter la teneur en {target}"
                if lang is None
                else (
                    lang.tr(N_("prospecter et noter la teneur en {0}")).format(target)
                    if c.get("best_commodity")
                    else lang.tr(N_("prospecter et noter la teneur en la marchandise visée"))
                ),
            )
        )
    if (data.get("trials") or {}).get("merits_per_ton") is None:
        station = c.get("best_station") or ("la station retenue" if lang is None else lang.tr(N_("la station retenue")))
        routine.append(
            (
                "sell",
                f"vendre à {station} ; les mérites lus après la vente donnent les mérites par tonne"
                if lang is None
                else lang.tr(N_("vendre à {0} ; les mérites lus après la vente donnent les mérites par tonne")).format(
                    station
                ),
            )
        )
    # optionnel : un RES dans la zone du hotspot visé ajoute des fragments, mais rien n'en dépend ; jamais au sol
    if site and not ground and not _dropped_on(site, evidence.get("sites") or [], mining_name):
        known = {ring_key(o.get("ring"), mining_name) for o in evidence.get("overlaps") or []}
        if ring_key(site, mining_name) not in known:
            routine.append(
                (
                    "res_note",
                    (
                        f"facultatif : si {_short(site, mining_name)} porte un RES, le noter dans l'écran Ici"
                        " (recoupement hotspot + RES : plus de fragments par astéroïde)"
                    )
                    if lang is None
                    else lang.tr(
                        N_(
                            "facultatif : si {0} porte un RES, le noter dans l'écran Ici"
                            " (recoupement hotspot + RES : plus de fragments par astéroïde)"
                        )
                    ).format(_short(site, mining_name)),
                )
            )
    return routine


def _todo_section(
    data: dict[str, Any],
    c: dict[str, Any],
    evidence: dict[str, Any],
    rules: GameRules,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    routine_drop_advice: Msg | Arg | None = None,
) -> Section:
    """Keep source checks opaque while rendering the owned routine section shells."""
    todo = Section(TODO_TITLE if lang is None else lang.tr(N_("À faire sur place")), key="todo")
    exclusion = exclusion_reason(c)
    if exclusion:
        todo.p(
            f"rien à faire ici pour tes mérites : système écarté ({exclusion})"
            if lang is None
            else lang.tr(N_("rien à faire ici pour tes mérites : système écarté ({0})")).format(exclusion)
        )
        return todo
    blocking = [str(item) for item in c.get("checklist") or []]
    if blocking:
        confirmation_status = "à vérifier"
        todo.strong(
            f"Pour lever « {status_label(confirmation_status)} » :"
            if lang is None
            else lang.tr(N_("Pour lever « {0} » :")).format(status_label(confirmation_status, ui_lang=lang))
        )
        todo.checks(blocking)
    routine = [
        text
        for _key, text in (
            routine_items(data, rules)
            if lang is None
            else routine_items(data, rules, lang=lang, terms_code=terms_code, routine_drop_advice=routine_drop_advice)
        )
    ]
    if routine:
        if blocking:
            todo.p("Routine :" if lang is None else lang.tr(N_("Routine :")))
        todo.checks(routine)
    elif not blocking:
        todo.p("rien : tout est vérifié" if lang is None else lang.tr(N_("rien : tout est vérifié")))
    verified = evidence.get("verified") or []
    if verified:
        todo.note(
            "Vérifié par toi : " + " ; ".join(verified)
            if lang is None
            else lang.tr(N_("Vérifié par toi :")) + " " + lang.tr(N_(" ; ")).join(verified)
        )
    return todo


def document(
    data: dict[str, Any],
    settings: Settings,
    rules: GameRules,
    now: datetime,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
    routine_drop_advice: Msg | Arg | None = None,
) -> Document:
    """Build canonical data, opting the system fact and routine into captured presentation context."""
    c = data["candidate"]
    evidence = c.get("evidence") or {}
    system_name = c.get("system_name") or ""
    sections: list[Section] = [
        _mining_section(data, c, evidence, system_name, mining_place(c), rules=rules, now=now)
        if lang is None
        else _mining_section(
            data, c, evidence, system_name, mining_place(c), lang=lang, terms_code=terms_code, rules=rules, now=now
        ),
        _selling_section(data, c, evidence, system_name, now, rules)
        if lang is None
        else _selling_section(data, c, evidence, system_name, now, rules, lang=lang, terms_code=terms_code),
    ]
    plan = data.get("sale_plan") or {}
    if plan.get("items"):
        sections.append(_hold_section(plan, now))
    sections.append(
        _score_section(
            evidence.get("merit_score") or {},
            exclusion_reason(c),
            c.get("activity_scores"),
            c.get("chosen_activities"),
            c,
        )
        if lang is None
        else _score_section(
            evidence.get("merit_score") or {},
            exclusion_reason(c),
            c.get("activity_scores"),
            c.get("chosen_activities"),
            c,
            lang=lang,
            terms_code=terms_code,
        )
    )
    if not exclusion_reason(c):  # un exclu n'a pas de règles retenues : il n'a pas de score
        cargo = _cargo_fleet_section(evidence, lang or i18n.lang("fr"), terms_code or (lang.code if lang else None))
        if cargo is not None:
            sections.append(cargo)
        sections.append(
            _applied_section(c, evidence, rules, settings)
            if lang is None
            else _applied_section(c, evidence, rules, settings, lang=lang, terms_code=terms_code)
        )
    sections.append(
        _trials_section(data, system_name, rules)
        if lang is None
        else _trials_section(data, system_name, rules, lang=lang, terms_code=terms_code)
    )
    sections.append(
        _todo_section(data, c, evidence, rules)
        if lang is None
        else _todo_section(
            data, c, evidence, rules, lang=lang, terms_code=terms_code, routine_drop_advice=routine_drop_advice
        )
    )
    return Document(
        name=system_name,
        status=str(c.get("status") or "?"),
        facts=(
            _facts(data, c, evidence, settings, rules, now)
            if lang is None
            else _facts(data, c, evidence, settings, rules, now, lang=lang, terms_code=terms_code)
        ),
        sections=sections,
        kind="sheet",
    )


def _verdict_key(data: dict[str, Any]) -> str | None:
    """Clé du verdict d'anneau de la fiche (« NEXT », « RESTE ») ; None sans verdict."""
    ring = data.get("verdict")
    if not ring:
        return None
    return ring.get("key") or RING_VERDICT_KEYS.get(str(ring.get("state") or ""))


# --- rendus ---------------------------------------------------------------------------------------------------


def bold(text: str) -> str:
    """Met ce fragment en gras dans une cellule de table (rendu HTML ; transparent en texte brut)."""
    return f"{BOLD_OPEN}{text}{BOLD_CLOSE}"


def plain(text: str) -> str:
    """Le texte brut d'un fragment de document : sans le gras ni les marques des termes du jeu."""
    text = _QUOTE_AGE_MARK.sub(r"\2", str(text))
    return _TERM_MARK.sub(r"\2", text).replace(BOLD_OPEN, "").replace(BOLD_CLOSE, "")


_plain = plain


def _text_table(table: Table) -> list[str]:
    rows = [[_plain(cell) for cell in row] for row in table.rows]
    headers = tuple(plain(column) for column in table.columns)
    widths = [len(col) for col in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def line(cells: list[str] | tuple[str, ...]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            parts.append(cell.rjust(widths[i]) if i in table.numeric else cell.ljust(widths[i]))
        return "  ".join(parts).rstrip()

    return [line(headers), line(["-" * w for w in widths]), *(line(row) for row in rows)]


def render_text(doc: Document, heading: str = "FICHE D'ESSAI", *, lang: Lang | None = None) -> str:
    status = ""
    if heading != "FICHE D'ESSAI" and doc.status:
        shown_status = status_label(doc.status) if lang is None else status_label(doc.status, ui_lang=lang)
        status = f" ({shown_status})"
    lines = [
        f"{heading} : {doc.name}{status}"
        if lang is None
        else lang.tr(N_("{0} : {1}{2}")).format(heading, doc.name, status)
    ]
    lines.extend(
        f"{label} : {plain(value)}" if lang is None else lang.tr(N_("{0} : {1}")).format(label, plain(value))
        for label, value in doc.facts
    )
    for section in doc.sections:
        lines.append("")
        lines.append(section.title)
        for kind, payload in section.blocks:
            if kind in ("p", "note", "strong"):
                lines.append("  " + plain(payload))
            elif kind == "table":
                lines.extend("  " + line for line in _text_table(payload))
            elif kind == "section_link" and isinstance(payload, Section):
                lines.append("  " + plain(payload.title))
            elif kind == "facet" and isinstance(payload, FacetReference):
                lines.append("  " + plain(payload.label))
            elif kind == "mining_quote_detail" and isinstance(payload, MiningQuoteDetail):
                lines.extend(f"  - {plain(item)}" for item in payload.rows)
            elif kind == "bullets":
                lines.extend(f"  - {plain(item)}" for item in payload)
            elif kind == "checks":
                lines.extend(f"  [ ] {plain(item)}" for item in payload)
    return "\n".join(lines)


def _term_span(match: re.Match[str], *, lang: Lang | None = None) -> str:
    """Un terme marqué (`marked_term`) dans le HTML échappé : son mot, dans un <span> qui porte son infobulle (dans la
    langue de l'interface) ; le mot nu quand le terme n'en a pas."""
    family, key, code = match.group(1).split(TERM_FIELD)
    word = match.group(2)
    tip = (
        terms.tip(family, key, code.removesuffix(SHORT_FLAG), short=code.endswith(SHORT_FLAG))
        if lang is None
        else terms.tip(family, key, code.removesuffix(SHORT_FLAG), translate=lang.tr, short=code.endswith(SHORT_FLAG))
    )
    if not tip:
        return word
    # le retour à la ligne de l'infobulle survit à l'analyseur HTML de Qt sous sa forme d'entité
    return f'<span title="{html_lib.escape(tip, quote=True).replace(chr(10), "&#10;")}">{word}</span>'


def tipped(text: str, *, lang: Lang | None = None) -> str:
    """Les termes marqués d'un fragment HTML échappé, chacun avec son infobulle."""
    return (
        _TERM_MARK.sub(_term_span, text)
        if lang is None
        else _TERM_MARK.sub(lambda match: _term_span(match, lang=lang), text)
    )


def term_tips(text: str, *, lang: Lang | None = None) -> str:
    """Les infobulles des termes marqués d'un fragment, une fois chacune, l'une sous l'autre : celle d'une cellule de
    tableau faite de ce fragment (l'outil d'une session, ce qu'elle a raffiné), dont le texte est `plain(text)`."""
    seen: list[str] = []
    for match in _TERM_MARK.finditer(str(text)):
        family, key, code = match.group(1).split(TERM_FIELD)
        tip = (
            terms.tip(family, key, code.removesuffix(SHORT_FLAG), short=code.endswith(SHORT_FLAG))
            if lang is None
            else terms.tip(
                family, key, code.removesuffix(SHORT_FLAG), translate=lang.tr, short=code.endswith(SHORT_FLAG)
            )
        )
        if tip and tip not in seen:
            seen.append(tip)
    return "\n\n".join(seen)


def _html_table(table: Table, colors: Mapping[str, str], *, lang: Lang | None = None) -> str:
    e = html_lib.escape
    headers = (tipped(e(column), lang=lang) for column in table.columns)
    head = "".join(
        f'<th align="{"right" if i in table.numeric else "left"}" bgcolor="{colors["table_head"]}"'
        f' style="color:{colors["text"]}; padding:3px 6px">{col}</th>'
        for i, col in enumerate(headers)
    )
    body: list[str] = []
    for r, row in enumerate(table.rows):
        marked = r in table.highlight
        bg = colors["highlight"] if marked else (colors["stripe"] if r % 2 else colors["row"])
        ink = colors["muted"] if r in table.muted else colors["text"]
        cells = []
        for i, cell in enumerate(row):
            text = (
                (tipped(e(cell)) if lang is None else tipped(e(cell), lang=lang))
                .replace(BOLD_OPEN, "<b>")
                .replace(BOLD_CLOSE, "</b>")
            )
            text = _QUOTE_AGE_MARK.sub(
                lambda m: f'<span style="color:{colors[QUOTE_AGE_TONES[m[1]]]}">{m[2]}</span>', text
            )
            if text.startswith(FOCUS_MARK + " "):
                text = f"<span style=\"font-family:'Segoe UI Symbol'\">{FOCUS_MARK}</span>" + text[len(FOCUS_MARK) :]
            if marked or i in table.strong:
                text = f"<b>{text}</b>"
            if destination := table.section_links.get((r, i)):
                text = f'<a href="#{e(destination, quote=True)}" style="color:{colors["heading"]}">{text}</a>'
            anchor = table.cell_anchors.get((r, i))
            if anchor:
                text = f'<a name="{e(anchor)}"></a>{text}'
            cells.append(
                f'<td align="{"right" if i in table.numeric else "left"}" bgcolor="{bg}"'
                f' style="color:{ink}; padding:2px 6px">{text}</td>'
            )
        body.append(f"<tr>{''.join(cells)}</tr>")
    return f'<table border="1" cellspacing="0" cellpadding="3"><tr>{head}</tr>{"".join(body)}</table>'


def render_html_doc(
    doc: Document,
    *,
    header: bool = True,
    colors: Mapping[str, str] | None = None,
    lang: Lang | None = None,
    interactive_quotes: bool = False,
) -> str:
    """HTML restreint (sous-ensemble de Qt) : titre et statut coloré, faits, sections ; `header=False` sans titre ;
    `colors` remplace la palette par défaut (`HTML_COLORS`). Le statut s'affiche par son mot (`status_label`),
    coloré d'après sa clé, comme les faits de `Fact.status_key`. Les termes du jeu marqués (`marked_term`) portent leur
    infobulle en `title`."""
    e = html_lib.escape

    def marked(fragment: str) -> str:
        return tipped(fragment) if lang is None else tipped(fragment, lang=lang)

    colors = {**HTML_COLORS, **(colors or {})}
    color = status_color(doc.status, colors)
    out: list[str] = []
    if header:
        shown_status = status_label(doc.status) if lang is None else status_label(doc.status, ui_lang=lang)
        status = f' <span style="color:{color}">{e(shown_status)}</span>' if doc.status else ""
        out.append(f'<h2 style="margin:0 0 4px 0">{e(doc.name)}{status}</h2>')
    if doc.facts:
        out.append('<table cellspacing="0" cellpadding="2">')
        for fact in doc.facts:
            label, value = fact
            shown = f"<b>{marked(e(value))}</b>" if fact.strong else marked(e(value))
            if fact.status_key:
                shown = f'<span style="color:{status_color(fact.status_key, colors)}">{shown}</span>'
            elif fact.tone:
                shown = f'<span style="color:{colors[fact.tone]}">{shown}</span>'
            out.append(
                f'<tr><td valign="top" style="color:{colors["muted"]}"><b>{e(label)}</b>&nbsp;&nbsp;</td>'
                f"<td>{shown}</td></tr>"
            )
        out.append("</table>")
    for section in doc.sections:
        # une ancre par section nommée, dans son titre (hors d'un bloc, elle ferait une ligne vide) : le sommaire d'une
        # facette y mène
        anchor = f'<a name="{e(section.key)}"></a>' if section.key else ""
        out.append(f'<h3 style="margin:14px 0 4px 0; color:{colors["heading"]}">{anchor}{e(section.title)}</h3>')
        for kind, payload in section.blocks:
            if kind == "p":
                out.append(f'<p style="margin:2px 0">{marked(e(str(payload)))}</p>')
            elif kind == "strong":
                out.append(f'<p style="margin:2px 0"><b>{marked(e(str(payload)))}</b></p>')
            elif kind == "note":
                out.append(f'<p style="margin:2px 0; color:{colors["muted"]}">{marked(e(str(payload)))}</p>')
            elif kind == "table":
                out.append(_html_table(payload, colors) if lang is None else _html_table(payload, colors, lang=lang))
            elif kind == "section_link" and isinstance(payload, Section):
                out.append(
                    f'<p style="margin:2px 0"><a href="#{e(payload.key, quote=True)}"'
                    f' style="color:{colors["heading"]}">{e(payload.title)}</a></p>'
                )
            elif kind == "facet" and isinstance(payload, FacetReference):
                out.append(
                    f'<p style="margin:2px 0"><a href="{e(payload.href, quote=True)}"'
                    f' style="color:{colors["heading"]}; text-decoration:underline">{e(payload.label)}</a></p>'
                )
            elif kind == "mining_quote_detail" and isinstance(payload, MiningQuoteDetail):
                if interactive_quotes:
                    out.append(
                        f'<p style="margin:2px 0"><a href="{MINING_QUOTE_PENDING_HREF}"'
                        f' style="color:{colors["heading"]}; text-decoration:underline">{e(payload.label)}</a></p>'
                    )
                else:
                    out.append(
                        '<ul style="margin:2px 0 2px 18px">'
                        + "".join(f"<li>{marked(e(item))}</li>" for item in payload.rows)
                        + "</ul>"
                    )
            elif kind == "bullets":
                out.append(
                    '<ul style="margin:2px 0 2px 18px">'
                    + "".join(f"<li>{marked(e(i))}</li>" for i in payload)
                    + "</ul>"
                )
            elif kind == "checks":
                out.append('<p style="margin:2px 0">' + "<br>".join(f"☐ {marked(e(i))}" for i in payload) + "</p>")
    return "\n".join(out)


def render(data: dict[str, Any], settings: Settings, rules: GameRules, now: datetime) -> str:
    """Fiche en texte, pour le terminal."""
    return render_text(document(data, settings, rules, now))


def render_html(data: dict[str, Any], settings: Settings, rules: GameRules, now: datetime) -> str:
    """Fiche en HTML restreint (sous-ensemble de Qt), pour le panneau du guide."""
    return render_html_doc(document(data, settings, rules, now))
