# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Mining-session tiles and four tables, independent of Qt.

Optional language/client arguments present a captured request. Calls without a
language retain their historical formats, scalar protocols and sorting keys.
Business data and detailed-loop calculations remain with their native owners.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from emerit import i18n, mining_loops, sheet, terms, trials
from emerit.app.present import amount_text, integer_text, ship_label, tool_text
from emerit.candidates import body_short
from emerit.i18n import N_, Nn_, tr
from emerit.msg import Ctx
from emerit.powerplay import cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.rules import GameRules

PERIODS: dict[str, str] = {
    "all": N_("tout l'historique"),
    "30d": N_("30 derniers jours"),
    "7d": N_("7 derniers jours"),
    "tick": N_("depuis le tick"),
}
DEFAULT_PERIOD = "all"
LIMITS = (30, 100, 300, 0)  # lignes de chaque tableau ; 0 : toutes
DEFAULT_LIMIT = 30
VIEWS: dict[str, str] = {
    "sessions": N_("Sessions"),
    "sales": N_("Ventes"),
    "loops": N_("Boucles"),
    "ledger": N_("Prévu contre réel"),
}
UTC_TIP = N_("{0} UTC")

# These are Emerit's persisted end reasons, not game-client term keys.
END_REASONS = {
    "arrêt": Ctx("mining session end", "arrêt"),
    "mort": Ctx("mining session end", "mort"),
    "supercroisière": Ctx("mining session end", "supercroisière"),
    "amarrage": Ctx("mining session end", "amarrage"),
    "sortie": Ctx("mining session end", "sortie"),
    "en cours": Ctx("mining session end", "en cours"),
    "reconnexion": Ctx("mining session end", "reconnexion"),
    "saut": Ctx("mining session end", "saut"),
    "véhicule": Ctx("mining session end", "véhicule"),
    "inactivité": Ctx("mining session end", "inactivité"),
    "retour à bord": Ctx("mining session end", "retour à bord"),
    "véhicule détruit": Ctx("mining session end", "véhicule détruit"),
}
SALES_PAIRED_WORDS = Nn_("{0} appariée à des mérites", "{0} appariées à des mérites")
SALES_PER_HOUR_WORDS = Nn_(
    "{0} mérites/h sur {1} boucle du score (de chaque session à la dernière vente de son minerai)",
    "{0} mérites/h sur {1} boucles du score (de chaque session à la dernière vente de son minerai)",
)
LOOPS_VALUE_WORDS = Nn_("{0} détaillée", "{0} détaillées")
LOOPS_RECONNECT_WORDS = Nn_(
    "{0} reconnexion en pleine session (temps perdu : {1})",
    "{0} reconnexions en pleine session (temps perdu : {1})",
)


# les tuiles : les quatre faits de l'ancien document, mêmes mots
SESSIONS_TITLE = N_("Sessions")
SESSIONS_LINE = N_("{0} t en {1}")
SESSIONS_RATE = N_("{0} t/h")
SALES_TITLE = N_("Ventes")
SALES_PAIRED = N_("{0} appariée(s) à des mérites")
SALES_PER_TON = N_("{0} mérites/t")
SALES_PER_HOUR = N_("{0} mérites/h sur {1} boucle(s) du score (de chaque session à la dernière vente de son minerai)")
LOOPS_TITLE = N_("Boucles")
LOOPS_VALUE = N_("{0} détaillée(s)")
LOOPS_LINE = N_("drones et temps, de l'anneau à la vente")
LOOPS_DRONES = N_("{0} drone par tonne en médiane")
LOOPS_RECONNECTS = N_("{0} reconnexion(s) en pleine session ({1} perdues)")
BEST_TITLE = N_("Meilleure vente")
BEST_VALUE = N_("{0} mérites/t")
BEST_WHERE = N_("{0} à {1}, le {2}")
BEST_HOW = N_("{0} t, {1} mérites")
NOTHING = N_("aucune session de minage ni vente de minerai sur cette sélection")

COLUMNS: dict[str, tuple[str, ...]] = {
    "sessions": (
        N_("Début"),
        N_("Système"),
        N_("Site"),
        N_("RES"),
        N_("Vaisseau"),
        N_("Outil"),
        N_("Durée"),
        N_("t"),
        N_("t/h"),
        N_("Prosp."),
        N_("Raffiné"),
        N_("Fin"),
    ),
    "sales": (
        N_("Vente"),
        N_("Système"),
        N_("Station"),
        N_("Marchandise"),
        N_("t"),
        N_("cr/t"),
        N_("Mérites"),
        N_("Mérites/t"),
        N_("Effet"),
        N_("Boucle"),
        N_("Contrôle"),
    ),
    "loops": (
        N_("Début"),
        N_("Minage → vente"),
        N_("t"),
        N_("Drones"),
        N_("Drones/t"),
        N_("Temps compté"),
        N_("Exclu"),
        N_("Mérites"),
        N_("Soute pleine"),
    ),
    "ledger": (
        N_("Début"),
        N_("Système"),
        N_("Anneau"),
        N_("Prévu (mérites/h)"),
        N_("Boucle (mérites/h)"),
        N_("Minage (mérites/h)"),
        N_("Rapport"),
    ),
}
NUMERIC: dict[str, frozenset[int]] = {
    "sessions": frozenset({6, 7, 8, 9}),
    "sales": frozenset({4, 5, 6, 7, 9}),
    "loops": frozenset({2, 4}),
    "ledger": frozenset({3, 4, 5, 6}),
}
# Column help follows COLUMNS and explains the value and its source.
LOCAL_TIME_HELP = N_("L'heure où la session a commencé, à ton heure ; l'heure UTC en infobulle de la cellule.")
SYSTEM_HELP = N_(
    "Le système. Clic ou Entrée : sa fiche, sur ce que tu y as mesuré ; Ctrl+C : copier son nom ; clic droit : le menu"
    " du système."
)
HELP: dict[str, tuple[str, ...]] = {
    "sessions": (
        LOCAL_TIME_HELP,
        SYSTEM_HELP,
        N_("L'anneau ou le corps où tu as miné, nommé sans le système."),
        N_(
            "Le site de ressources où tu t'es largué de supercroisière (sa forme courte, le nom du client en"
            " infobulle) ; « - » : hors d'un RES."
        ),
        N_("Le vaisseau de la session."),
        N_(
            "Tes outils de minage pendant la session (au sol, le Rhino et ses foreuses), dans leur forme courte ; le"
            " nom du client en infobulle."
        ),
        N_(
            "De ta sortie de supercroisière sur l'anneau (ou de ta sortie du Rhino) à ton dernier geste de minage"
            " (ou à ton retour à bord)."
        ),
        N_("Les tonnes que la raffinerie a produites pendant la session (MiningRefined de tes journaux)."),
        N_("Les tonnes raffinées par heure de session : t ÷ durée."),
        N_("Les astéroïdes prospectés pendant la session (un drone prospecteur posé sur chacun)."),
        N_(
            "Ce que la session a raffiné, la marchandise la plus raffinée d'abord, puis ce que tu en as largué ; le nom"
            " du client en infobulle."
        ),
        N_(
            "Ce qui a clos la session : supercroisière, amarrage, saut, inactivité, reconnexion, retour à bord du"
            " Rhino, mort, arrêt du jeu ; « en cours » : elle n'est pas finie."
        ),
    ),
    "sales": (
        N_("L'heure de la vente, à ton heure ; l'heure UTC en infobulle de la cellule."),
        SYSTEM_HELP,
        N_("La station où tu as vendu."),
        N_(
            "Le minerai vendu : une marchandise minable vendue à un prix d'achat moyen nul (ce que tu as extrait, pas"
            " ce que tu as acheté)."
        ),
        N_("Les tonnes vendues."),
        N_("Le prix payé, en crédits par tonne."),
        N_(
            "Les mérites lus dans le PowerplayMerits qui suit la vente ; « - » : aucun n'a pu lui être apparié (jamais"
            " supposés)."
        ),
        N_("Les mérites reçus par tonne vendue."),
        N_("L'effet Powerplay de la vente dans ce système (déstabilisation, renforcement ou acquisition)."),
        N_("Du début de la session de minage qui a extrait ce minerai à la vente."),
        N_(
            "L'écart entre les mérites reçus et ceux qu'attend la loi du score (pénalités du système, cible Powerplay"
            " relevée et avantage d'escadron compris), ou ce qui explique une vente sans mérite (reliquat sorti à quai,"
            " minerai repris d'un porte-vaisseaux, extrait dans un autre système)."
        ),
    ),
    "loops": (
        N_("L'heure où la boucle a commencé (sa première session de minage), à ton heure ; l'heure UTC en infobulle."),
        N_(
            "Le système où tu as miné, celui où tu as vendu, puis les stations de la vente. Clic ou Entrée : la fiche"
            " du système de la vente."
        ),
        N_("Les tonnes de la boucle, et celles que tu as larguées."),
        N_(
            "Les drones de la boucle : achetés, synthétisés, lancés par sorte, largués, et l'écart avec la soute que le"
            " jeu a relue."
        ),
        N_("Les drones lancés par tonne raffinée."),
        N_(
            "Le temps de l'estimation, phase par phase : retour à l'anneau, détour aux drones, minage, entre sessions,"
            " trajet jusqu'à la vente, vente."
        ),
        N_(
            "Ce que le temps compté laisse de côté : la recherche des prix, une reconnexion, le début de partie, les"
            " pauses."
        ),
        N_("Les mérites de la boucle, et les points de contrôle qu'ils valent."),
        N_(
            "La boucle refaite partie la soute pleine de drones, au même débit, avec tes synthèses ; au Rhino, arrêtée"
            " quand le vaisseau et le Rhino portaient ensemble ce que la soute du vaisseau peut prendre."
        ),
    ),
    "ledger": (
        LOCAL_TIME_HELP,
        SYSTEM_HELP,
        N_("L'anneau où tu as miné, nommé sans le système."),
        N_("Prédiction indisponible : chronologie des prédictions non confirmée."),
        N_(
            "Les mérites de la boucle par heure, de la session à sa dernière vente ; entre parenthèses, ses mérites et"
            " sa durée."
        ),
        N_("Les mérites de la boucle par heure passée à miner."),
        N_("Rapport indisponible : chronologie des prédictions non confirmée."),
    ),
}
assert all(len(HELP[key]) == len(COLUMNS[key]) for key in COLUMNS)
EMPTY: dict[str, str] = {
    "sessions": N_("aucune session de minage sur cette sélection"),
    "sales": N_("aucune vente de minerai sur cette sélection (marchandise minable, prix d'achat moyen nul)"),
    "loops": N_("aucune boucle détaillée sur cette sélection"),
    "ledger": N_("aucune boucle mesurée sur cette sélection"),
}
SALES_NOTE = N_(
    "Mérites lus dans le PowerplayMerits qui suit la vente ; boucle : du début de la session de minage à la vente. Les"
    " mérites par heure d'une boucle sont dans le tableau « Prévu contre réel »."
)
LOOPS_NOTE = N_(
    "Une boucle détaillée : tes sessions jusqu'à la vente de leur minerai, escale par escale (les mérites par heure de"
    " la tuile Ventes comptent, eux, de chaque session à la dernière vente de son minerai). Les drones prennent une"
    " tonne de soute chacun ; au-delà d'un drone par tonne raffinée, une soute partie pleine de drones ne se remplit"
    " pas sans synthèse{0}. Le temps compté est celui de l'estimation : la vente compte ses escales et les trajets"
    " entre elles, une seconde escale comprise quand elle vendait mieux que la principale ; la recherche des prix (un"
    " marché consulté sans y vendre, ou une vente que la station principale payait autant), une reconnexion, le début"
    " de partie et les pauses en sont exclus. Après une reconnexion, la soute relue par le jeu a montré plus de drones"
    " que le compte, pas moins. La dernière colonne refait la boucle partie pleine de drones, au même débit, avec tes"
    " synthèses, les drones rachetés à une escale de vente qui a le réarmement ; le retour à l'anneau, quand il n'est"
    " pas mesuré, compte comme l'aller. Une boucle au Rhino ne prend pas de drones : la dernière colonne la refait"
    " arrêtée quand le vaisseau et le Rhino portaient ensemble ce que la soute du vaisseau peut prendre (le Rhino ne"
    " s'amarre qu'avec ce qui y tient : le reste est largué), mêmes mérites, sans le minage d'au-delà."
)
RECIPE_WORDS = N_(" ({0} drones par synthèse pour {1})")
LEDGER_NOTE = N_(
    "Comparaison indisponible : chronologie des prédictions non confirmée. Boucle : mérites par heure, de la session"
    " à sa dernière vente ; minage : par heure passée à miner."
)
NO_PREDICTION = N_("Indisponible")


def since(period: str, now: datetime) -> str | None:
    """La borne de la période (UTC ISO), None pour tout l'historique ; une clé inconnue vaut tout l'historique."""
    if period == "30d":
        return iso_utc(now - timedelta(days=30))
    if period == "7d":
        return iso_utc(now - timedelta(days=7))
    if period == "tick":
        return iso_utc(cycle_start(cycle_id(now)))
    return None


def parse_period(value: str | None) -> str:
    return value if value in PERIODS else DEFAULT_PERIOD


def parse_limit(value: str | None) -> int:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return number if number in LIMITS else DEFAULT_LIMIT


def next_limit(limit: int) -> int:
    """« Afficher plus » : le palier suivant, jusqu'à toutes les lignes (0)."""
    if limit == 0:
        return 0
    index = LIMITS.index(limit) if limit in LIMITS else 0
    return LIMITS[min(index + 1, len(LIMITS) - 1)]


def _date_time_text(moment: datetime, lang: i18n.Lang) -> str:
    """Compose a short UI date from the caller's already selected local or UTC moment."""
    return lang.day_month(moment) + f" {moment:%H:%M}"


def _str_count_text(value: Any, *, lang: i18n.Lang | None = None) -> str:
    """Group native integers while preserving every other value's historical str protocol."""
    return (
        (integer_text(value) if lang is None else integer_text(value, lang=lang)) if type(value) is int else str(value)
    )


def _format_count_text(value: Any, *, lang: i18n.Lang | None = None) -> str:
    """Group native integers while preserving every other value's empty-format protocol."""
    return (
        (integer_text(value) if lang is None else integer_text(value, lang=lang)) if type(value) is int else f"{value}"
    )


def _stamp(stamp: Any, *, lang: i18n.Lang | None = None) -> list[Any]:
    """Une heure à ton heure, triée sur l'horodatage, l'UTC en infobulle."""
    if not stamp:
        return ["?", "", None]
    try:
        moment = parse_timestamp(str(stamp))
    except ValueError:
        return ["?", "", None]
    local_moment = moment.astimezone()
    explicit = lang is not None
    lang = i18n.interface() if lang is None else lang
    local_text = _date_time_text(local_moment, lang)
    key = str(stamp)
    utc_words = lang.tr(UTC_TIP) if explicit else tr(UTC_TIP)
    utc_stamp = str(stamp)
    if not utc_stamp:
        utc_text = "?"
    else:
        try:
            utc_text = _date_time_text(trials.parse_timestamp(utc_stamp), lang)
        except ValueError:
            utc_text = "?"
    return [local_text, key, utc_words.format(utc_text)]


def _decimal(value: float, digits: int, *, lang: i18n.Lang | None = None) -> str:
    """« 128,7 » dans l'interface française, « 128.7 » en anglais (le document d'avant écrivait le point partout)."""
    return (i18n.interface() if lang is None else lang).decimal(float(value), digits)


def _count(value: Any, *, lang: i18n.Lang | None = None) -> str:
    """Un entier avec ses milliers : « 10 693 » en français, « 10,693 » en anglais."""
    return (i18n.interface() if lang is None else lang).num(value)


def _number(value: Any, text: str | None = None) -> list[Any]:
    if value is None:
        return ["-", None, None]
    return [text if text is not None else str(value), float(value), None]


def _term(
    family: str, key: Any, *, short: bool = False, lang: i18n.Lang | None = None, terms_code: str | None = None
) -> list[Any]:
    if not key:
        return ["-", "", None]
    if lang is None:
        word = terms.term(family, key, short=short)
        return [word, word.casefold(), terms.tip(family, key, short=short) or None]
    code = terms_code if terms_code is not None else lang.code
    word = terms.term(family, key, code, short=short)
    return [word, word.casefold(), terms.tip(family, key, code, short=short, translate=lang.tr) or None]


def _duration(seconds: Any) -> list[Any]:
    if seconds is None:
        return ["-", None, None]
    return [trials.fmt_duration(int(seconds)), int(seconds), None]


def _marked(fragment: str, *, sort_fragment: str | None = None, lang: i18n.Lang | None = None) -> list[Any]:
    """Keep displayed terms and tips separate from their received sort fragment."""
    text = sheet.plain(fragment)
    key = text.casefold() if sort_fragment is None else sheet.plain(sort_fragment).casefold()
    tips = sheet.term_tips(fragment) if lang is None else sheet.term_tips(fragment, lang=lang)
    return [text, key, tips or None]


def _counts(value: Any) -> dict[str, int]:
    try:
        counts = json.loads(value) if isinstance(value, str) else dict(value or {})
    except ValueError:
        return {}
    return {str(k): int(v) for k, v in counts.items() if isinstance(v, int) and not isinstance(v, bool)}


def _goods(
    refined: Any,
    ejected: Any = None,
    *,
    with_sort: bool = False,
    lang: i18n.Lang | None = None,
    terms_code: str | None = None,
) -> str | tuple[str, str]:
    """Compose grouped quantities and their distinct historical sorting fragment."""
    translate = tr if lang is None else lang.tr
    ui = {} if lang is None else {"lang": lang}
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    ordered = sorted(_counts(refined).items(), key=lambda item: -int(item[1]))
    display_parts = []
    sort_parts = []
    for name, count in ordered:
        prefix = (
            sheet.marked_term("commodity", name, short=True)
            if lang is None
            else sheet.marked_term("commodity", name, code, short=True)
        )
        display_parts.append(f"{prefix} {integer_text(count, **ui)}")
        sort_parts.append(f"{prefix} {count}")
    text = ", ".join(display_parts) or translate(N_("rien"))
    sort_text = ", ".join(sort_parts) if sort_parts else text
    thrown = sum(_counts(ejected).values())
    if thrown:
        template = translate(N_("{0} t larguées"))
        text += " · " + template.format(integer_text(thrown, **ui))
        sort_text += " · " + template.format(thrown)
    return (text, sort_text) if with_sort else text


def tiles(
    view: Mapping[str, Any], *, lang: i18n.Lang | None = None, terms_code: str | None = None
) -> list[tuple[str, str, list[str]]]:
    """Present the four received facts without changing their guards or quantities."""
    translate = tr if lang is None else lang.tr
    ui = {} if lang is None else {"lang": lang}
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    summary = view.get("summary") or {}
    out: list[tuple[str, str, list[str]]] = []
    if summary.get("sessions"):
        lines = [
            translate(SESSIONS_LINE).format(
                _count(summary["tons"], **ui), trials.fmt_duration(summary["mining_seconds"])
            )
        ]
        if summary.get("tons_per_hour"):
            lines.append(
                translate(SESSIONS_RATE).format(
                    amount_text(rate, **ui)
                    if type(rate := summary["tons_per_hour"]) is int or type(rate) is float
                    else f"{rate:.0f}"
                )
            )
        out.append((translate(SESSIONS_TITLE), _str_count_text(summary["sessions"], **ui), lines))
    if summary.get("sales"):
        paired_words = (
            translate(SALES_PAIRED) if lang is None else lang.ntr(*SALES_PAIRED_WORDS, summary["paired_sales"])
        )
        lines = [paired_words.format(_format_count_text(summary["paired_sales"], **ui))]
        if summary.get("merits_per_ton") is not None:
            lines.append(translate(SALES_PER_TON).format(_decimal(summary["merits_per_ton"], 1, **ui)))
        if summary.get("merits_per_hour") is not None:
            hour_words = (
                translate(SALES_PER_HOUR) if lang is None else lang.ntr(*SALES_PER_HOUR_WORDS, summary["loops"])
            )
            lines.append(
                hour_words.format(
                    amount_text(summary["merits_per_hour"], **ui), _format_count_text(summary["loops"], **ui)
                )
            )
        out.append((translate(SALES_TITLE), _str_count_text(summary["sales"], **ui), lines))
    loops = view.get("loops_summary") or {}
    if loops.get("loops"):
        lines = [translate(LOOPS_LINE)]
        if loops.get("drones_per_ton") is not None:
            lines.append(translate(LOOPS_DRONES).format(_decimal(loops["drones_per_ton"], 2, **ui)))
        if loops.get("reconnects"):
            reconnect_words = (
                translate(LOOPS_RECONNECTS) if lang is None else lang.ntr(*LOOPS_RECONNECT_WORDS, loops["reconnects"])
            )
            lines.append(
                reconnect_words.format(
                    _format_count_text(
                        (reconnect_parts := (loops["reconnects"], trials.fmt_duration(loops.get("reconnect_s"))))[0],
                        **ui,
                    ),
                    reconnect_parts[1],
                )
            )
        loop_words = translate(LOOPS_VALUE) if lang is None else lang.ntr(*LOOPS_VALUE_WORDS, loops["loops"])
        out.append((translate(LOOPS_TITLE), loop_words.format(_format_count_text(loops["loops"], **ui)), lines))
    best = summary.get("best_sale") or {}
    if best:
        out.append(
            (
                translate(BEST_TITLE),
                translate(BEST_VALUE).format(_decimal(best["merits_per_ton"], 1, **ui)),
                [
                    translate(BEST_WHERE).format(
                        terms.term("commodity", best["commodity"])
                        if lang is None
                        else terms.term("commodity", best["commodity"], code),
                        best.get("station_name") or "?",
                        _stamp(best.get("sold_at"), **ui)[0],
                    ),
                    translate(BEST_HOW).format(_count(best["tons"], **ui), _count(best["merits"], **ui)),
                ],
            )
        )
    return out


def _sessions(
    view: Mapping[str, Any], rules: GameRules | None, *, lang: i18n.Lang | None = None, terms_code: str | None = None
) -> list[dict[str, Any]]:
    rows = []
    ui = {} if lang is None else {"lang": lang}
    context = {} if lang is None else {"lang": lang, "terms_code": terms_code}
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    for s in view.get("sessions") or []:
        site = body_short(s.get("body_name"), s.get("star_system")) or (s.get("body_name") or "?")
        if lang is None:
            tool = sheet.session_tool_text(s, rules) if s.get("vehicle") else tool_text(s.get("tools"), rules)
            sort_tool = None
        elif s.get("vehicle"):
            with terms.using(code):
                sort_tool = sheet.session_tool_text(s, rules)
            tool = sheet.session_tool_text(s, rules, **context)
        else:
            signature = s.get("tools")
            tool = (
                sheet.tools_text(signature, rules, **context)
                if signature and rules is not None
                else str(signature)
                if signature
                else "-"
            )
            sort_tool = tool
        ship = ship_label(s.get("ship")) or "-"
        rate = s.get("tons_per_hour")
        if lang is not None:
            end = str(s.get("end_reason") or "")
            end_message = END_REASONS.get(end)
            end_text = end_message.render(lang, code) if end_message is not None else end
        rows.append(
            {
                "address": s.get("system_address"),
                "name": s.get("star_system"),
                "key": f"session:{s.get('session_id')}",
                "cells": [
                    _stamp(s.get("started_at"), **ui),
                    [s.get("star_system") or "?", str(s.get("star_system") or "").casefold(), None],
                    [site, site.casefold(), None],
                    _term("site", s.get("res_class"), short=True, **context),
                    [ship, ship.casefold(), None],
                    _marked(tool, **ui) if lang is None else _marked(tool, sort_fragment=sort_tool, **ui),
                    _duration(s.get("duration_s")),
                    _number(tons := s.get("tons"), None if tons is None else _str_count_text(tons, **ui)),
                    _number(rate, amount_text(float(rate), **ui) if rate else "-"),
                    _number(prospected := s.get("prospected") or 0, _str_count_text(prospected, **ui)),
                    _marked(
                        (goods := _goods(s.get("refined"), s.get("ejected"), with_sort=True, **context))[0],
                        sort_fragment=goods[1],
                        **ui,
                    ),
                    [str(s.get("end_reason") or ""), str(s.get("end_reason") or ""), None]
                    if lang is None
                    else [end_text, end, None],
                ],
            }
        )
    return rows


def _sales(
    view: Mapping[str, Any], *, lang: i18n.Lang | None = None, terms_code: str | None = None
) -> list[dict[str, Any]]:
    rows = []
    ui = {} if lang is None else {"lang": lang}
    context = {} if lang is None else {"lang": lang, "terms_code": terms_code}
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    for s in view.get("sales") or []:
        per_ton = s.get("merits_per_ton")
        if lang is None:
            control = sheet.plain(sheet.sale_control(s))
            sort_control = control
        else:
            with terms.using(code):
                sort_control = sheet.plain(sheet.sale_control(s))
            control = sheet.plain(sheet.sale_control(s, **context))
        rows.append(
            {
                "address": s.get("system_address"),
                "name": s.get("star_system"),
                "key": f"sale:{s.get('sale_id')}",
                "cells": [
                    _stamp(s.get("sold_at"), **ui),
                    [s.get("star_system") or "?", str(s.get("star_system") or "").casefold(), None],
                    [s.get("station_name") or "?", str(s.get("station_name") or "").casefold(), None],
                    _term("commodity", s.get("commodity"), **context),
                    _number(tons := s.get("tons"), None if tons is None else _str_count_text(tons, **ui)),
                    _number(s.get("sell_price"), amount_text(s.get("sell_price"), **ui)),
                    _number(s.get("merits"), None if s.get("merits") is None else _count(s.get("merits"), **ui)),
                    _number(per_ton, None if per_ton is None else _decimal(per_ton, 1, **ui)),
                    _term("effect", s.get("pp_activity"), **context),
                    _duration(s.get("loop_s")) if s.get("loop_s") else ["-", None, None],
                    [control, sort_control.casefold(), None],
                ],
            }
        )
    return rows


def _loops(view: Mapping[str, Any], *, lang: i18n.Lang | None = None) -> list[dict[str, Any]]:
    translate = tr if lang is None else lang.tr
    ui = {} if lang is None else {"lang": lang}
    rows = []
    for loop in view.get("loops") or []:
        where = f"{loop.get('source_name') or '?'} → {loop.get('target_name') or '?'}"
        stations = loop.get("sale_stations") or ([loop["sale_station"]] if loop.get("sale_station") else [])
        if stations:
            where += f" ({', '.join(stations)})"
        merits = "-"
        if loop.get("merits"):
            merits = amount_text(loop["merits"], **ui)
            if loop.get("points"):
                merits += f" (≈ {amount_text(loop['points'], **ui)} points)"
        excluded = str(loop.get("excluded_text") or "-")
        if loop.get("reconnect_text"):
            excluded += f" ; {loop['reconnect_text']}" if lang is None else lang.tr(" ; ") + f"{loop['reconnect_text']}"
        per_ton = loop.get("drones_per_ton")
        rows.append(
            {
                "address": loop.get("target") or loop.get("source"),
                "name": loop.get("target_name") or loop.get("source_name"),
                "key": f"loop:{loop.get('started_at')}",
                "cells": [
                    _stamp(loop.get("started_at"), **ui),
                    [where, where.casefold(), None],
                    _number(
                        tons := loop.get("tons"),
                        translate(N_("{0} ({1} larguées)")).format(
                            *(
                                map(_format_count_text, (loop.get("tons"), loop["ejected_tons"]))
                                if lang is None
                                else map(
                                    lambda value: _format_count_text(value, lang=lang),
                                    (loop.get("tons"), loop["ejected_tons"]),
                                )
                            )
                        )
                        if loop.get("ejected_tons")
                        else None
                        if tons is None
                        else _str_count_text(tons, **ui),
                    ),
                    [str(loop.get("drones_text") or "-"), None, None],
                    _number(per_ton, None if per_ton is None else _decimal(per_ton, 2, **ui)),
                    [str(loop.get("phases_text") or "-"), None, None],
                    [excluded, None, None],
                    [merits, float(loop.get("merits") or 0), None],
                    [str(loop.get("projection_text") or "-"), None, None],
                ],
            }
        )
    return rows


def _ledger(view: Mapping[str, Any], *, lang: i18n.Lang | None = None) -> list[dict[str, Any]]:
    translate = tr if lang is None else lang.tr
    ui = {} if lang is None else {"lang": lang}
    rows = []
    for row in view.get("ledger") or []:
        predicted, ratio = [translate(NO_PREDICTION), None, None], ["-", None, None]
        if comparison := trials.tracked_prediction(row, lang or i18n.interface()):
            predicted = [comparison[0], row["predicted_per_hour"], None]
            ratio = [comparison[1], row.get("ratio"), None]
        site = body_short(row.get("body_name"), row.get("star_system")) or (row.get("body_name") or "?")
        rows.append(
            {
                "address": row.get("system_address"),
                "name": row.get("star_system"),
                "key": f"ledger:{row.get('session_id')}",
                "cells": [
                    _stamp(row.get("started_at"), **ui),
                    [row.get("star_system") or "?", str(row.get("star_system") or "").casefold(), None],
                    [site, site.casefold(), None],
                    predicted,
                    [
                        translate(N_("{0} ({1} mérites en {2})")).format(
                            (
                                measured_parts := (
                                    amount_text(row["measured_per_hour"], **ui),
                                    row["merits"],
                                    trials.fmt_duration(row["loop_s"]),
                                )
                            )[0],
                            _format_count_text(measured_parts[1], **ui),
                            measured_parts[2],
                        ),
                        float(row["measured_per_hour"]),
                        None,
                    ],
                    [sheet.mining_cell(row, **ui), row.get("mining_per_hour"), None],
                    ratio,
                ],
            }
        )
    return rows


def _materials(materials: Mapping[str, int], lang: i18n.Lang, code: str) -> str:
    from emerit import rank_prose

    with rank_prose.structured():
        message = mining_loops.materials_text(materials)
    return rank_prose.render(message, rank_prose.RankProseContext(lang, code))


def tables(
    view: Mapping[str, Any],
    rules: GameRules | None = None,
    *,
    lang: i18n.Lang | None = None,
    terms_code: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Les quatre tableaux de l'onglet, par clé de `VIEWS` : colonnes (traduites), colonnes de chiffres, l'aide de
    chaque en-tête (rang → texte traduit), lignes (`address`, `cells` : [texte, clé de tri, infobulle]), légende et
    phrase d'un tableau vide."""
    translate = tr if lang is None else lang.tr
    ui = {} if lang is None else {"lang": lang}
    context = {} if lang is None else {"lang": lang, "terms_code": terms_code}
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    recipe = ""
    if rules is not None and rules.drones.synthesis_materials:
        recipe = translate(RECIPE_WORDS).format(
            rules.drones.per_synthesis,
            mining_loops.materials_text(rules.drones.synthesis_materials)
            if lang is None
            else _materials(rules.drones.synthesis_materials, lang, code),
        )
    notes = {
        "sessions": "",
        "sales": translate(SALES_NOTE),
        "loops": translate(LOOPS_NOTE).format(recipe),
        "ledger": translate(N_("Les prévisions datent du choix de la sortie dans l’écran Destinations."))
        if any(row.get("prediction_status") in {"tracked_outing", "changed_outing"} for row in view.get("ledger") or [])
        else translate(LEDGER_NOTE),
    }
    built = {
        "sessions": _sessions(view, rules, **context),
        "sales": _sales(view, **context),
        "loops": _loops(view, **ui),
        "ledger": _ledger(view, **ui),
    }
    ledger_help = list(HELP["ledger"])
    if any(
        row.get("predicted_at") and row.get("prediction_status") in {"tracked_outing", "changed_outing"}
        for row in view.get("ledger") or ()
    ):
        ledger_help[3] = N_("Les prévisions datent du choix de la sortie dans l’écran Destinations.")
        ledger_help[6] = N_("Rendement mesuré divisé par le rendement prévu pour les mêmes conditions.")
    return {
        key: {
            "columns": [
                (
                    (lang or i18n.interface()).pgettext("mining loop ratio", column)
                    if key == "ledger" and index == 6
                    else translate(column)
                )
                for index, column in enumerate(COLUMNS[key])
            ],
            "numeric": NUMERIC[key],
            "help": {
                index: translate(text) for index, text in enumerate(ledger_help if key == "ledger" else HELP[key])
            },
            "rows": rows,
            "note": notes[key],
            "empty": translate(EMPTY[key]),
        }
        for key, rows in built.items()
    }
