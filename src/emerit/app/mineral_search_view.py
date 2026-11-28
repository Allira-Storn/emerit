# SPDX-License-Identifier: GPL-3.0-or-later
"""Qt-independent mineral search form and result presentation."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from emerit import sheet, terms
from emerit.app.ship_role_view import ROLE_LABELS
from emerit.i18n import N_, Lang, Nn_
from emerit.mineral_search import Option, Result, number, presence_proof
from emerit.rules import METHOD_LABELS, METHODS, TOOL_SIZE_LABELS, GameRules, parse_tool_signature

TITLE = N_("Chercher où miner")
BACK = N_("Retour au classement")
SEARCH = N_("Chercher")
CENTER = N_("Depuis le système")
RADIUS = N_("Rayon (AL)")
MINERAL = N_("Minerai")
METHOD = N_("Méthode")
CONFIGURED = N_("Tes méthodes activées")
PLANETARY = N_("minage planétaire")
STALE = N_("Résultats précédents : les données ou les réglages ont changé. Lance une nouvelle recherche.")
INTRO = N_(
    "Compare l'extraction du minerai choisi avec tes réglages de minage. "
    "Le voyage est indiqué séparément par la distance."
)
INITIAL = N_("Choisis un système connu, un rayon et un minerai, puis lance la recherche.")
RUNNING = N_("Recherche locale en cours…")
FAILED_OLD = N_("La recherche a échoué. Les résultats précédents restent visibles et ne sont plus à jour.")
OPEN = N_("Ouvrir la fiche")
COPY = N_("Copier le nom")
SETTINGS = N_("Réglages de minage")
DATA_SETTINGS = N_("Ouvrir l'écran Réglages")
COMPARABLE = N_("Débits comparables ({0})")
LEADS = N_("Pistes à vérifier ({0})")
REJECTED = N_("Écartés ({0})")
COLUMNS = (N_("Système"), N_("Distance (AL)"), N_("Site et méthode"), N_("Débit du minerai"), N_("Disponibilité"))
ERRORS = {
    "center_missing": N_("Indique le système depuis lequel chercher."),
    "center_unknown": N_(
        "Ce système n'a pas de coordonnées locales connues. "
        "Choisis un autre centre ou consulte les données dans l'écran Réglages."
    ),
    "radius_invalid": N_("Le rayon doit être supérieur à zéro et au plus égal à 100 000 AL."),
    "commodity_invalid": N_("Choisis un minerai de la liste."),
    "method_invalid": N_("Choisis une méthode proposée."),
    "methods_inactive": N_(
        "Aucune méthode choisie n'est activée dans tes réglages. "
        "Ouvre les réglages de minage, puis relance la recherche."
    ),
    "budget_exceeded": N_(
        "Cette zone contient trop de données pour une comparaison complète. "
        "Réduis le rayon ; aucun classement partiel n'a été produit."
    ),
    "cancelled": N_("Recherche interrompue. Les résultats précédents restent à vérifier."),
    "unavailable": N_("Les données locales ne sont pas disponibles. Consulte leur état dans l'écran Réglages."),
    "roles_pending": N_("Les configurations de vaisseaux sont en préparation. Réessaie dans un instant."),
    "role_document_unavailable": N_(
        "Le profil de vaisseaux enregistré n'est pas lisible. Tes réglages sont conservés ; consulte l'écran Réglages."
    ),
    "role_profile_unavailable": N_(
        "Les méthodes de minage enregistrées ne sont pas lisibles. "
        "Tes réglages sont conservés ; consulte l'écran Réglages."
    ),
    "settings_changed": N_(
        "Les configurations ont changé pendant la recherche. "
        "Les résultats précédents restent datés ; relance la recherche."
    ),
    "role_methods_inactive": N_(
        "Les configurations de minage ne définissent aucune méthode compatible avec cette recherche. "
        "Choisis un équipement adapté ou déclare tes méthodes dans les réglages de minage."
    ),
}
AVAILABILITY = {
    "observed": N_("Minerai relevé"),
    "possible": N_("Présence possible"),
    "unknown": N_("Présence inconnue"),
    "incompatible": N_("Non compatible"),
}
REASONS = {
    "method_incompatible": N_("Cette méthode ne convient pas à ce site avec le minerai choisi."),
    "mineral_incompatible": N_("La classe du site ou son accès au sol ne convient pas au minerai choisi."),
    "unavailable_deposit": N_("Ce gisement est noté épuisé ou à éviter."),
    "tools_unknown": N_("L'outillage ou le véhicule de référence n'est pas connu : aucun débit n'est extrapolé."),
    "equipment_or_method_unmatched": N_(
        "Les anciennes sessions ne prouvent pas un débit comparable avec cet outillage et ces méthodes."
    ),
    "no_complete_reference": N_(
        "Aucune session complète comparable pour ce minerai sur ce site ; son débit reste inconnu."
    ),
    "role_methods_unknown": N_(
        "Les méthodes de cette configuration ne sont pas connues : aucun débit comparable ne peut être retenu."
    ),
}
UNKNOWN_RATE = N_("Débit inconnu")
HISTORICAL_RATE = N_("{0} t/h · débit historique, dernière session le {1}")
SYSTEM_COUNT = Nn_("{0} système", "{0} systèmes")
SITE_COUNT = Nn_("{0} site", "{0} sites")
KNOWN_SYSTEM_COUNT = Nn_("{0} système connu", "{0} systèmes connus")
RATE_SITE_COUNT = Nn_("{0} site avec débit", "{0} sites avec débit")
LEAD_SITE_COUNT = Nn_("{0} piste", "{0} pistes")
REJECTED_SITE_COUNT = Nn_("{0} site écarté", "{0} sites écartés")
NO_SELECTION = N_("Sélectionne un système pour voir tous ses sites et les éléments de comparaison.")
EMPTY = N_(
    "Aucun site connu ne répond à cette recherche. La couverture locale peut être incomplète ; "
    "change le minerai, la méthode ou la zone."
)
SOURCE_LABELS = {
    "journal": N_("tes journaux"),
    "local": N_("tes journaux"),
    "eddn": N_("EDDN"),
    "spansh": N_("Spansh"),
    "ardent": N_("Ardent"),
    "ground": N_("tes relevés au sol"),
    "harvest": N_("ta récolte"),
    "scanner": N_("ton relevé du scanner"),
    "screenshot": N_("ta capture F10"),
    "note": N_("ta note"),
    "drop": N_("ton arrivée sur le site"),
}
PROOF_LABELS = {
    "targeted_ring": N_("hotspot de ce minerai relevé sur cet anneau"),
    "targeted_ground": N_("gisement situé, non signalé épuisé"),
    "compatible": N_("classe exacte compatible"),
    "unknown": N_("preuve de présence ou classe inconnue"),
}
LEAD_ORDER = N_(
    "Les pistes sont ordonnées par preuves de présence et compatibilité, puis par distance. "
    "Aucun débit ni avantage de vitesse entre méthodes n'est estimé ; "
    "les réserves restent un fait à consulter."
)


def method_label(method: str, lang: Lang) -> str:
    """Use a descriptive planetary label until the client vehicle name is sourced."""
    return lang.tr(PLANETARY if method == "planetary" else METHOD_LABELS[method])


def method_choices(lang: Lang) -> tuple[tuple[str, str], ...]:
    return (("configured", lang.tr(CONFIGURED)), *((method, method_label(method, lang)) for method in METHODS))


def minerals(rules: GameRules, game_language: str) -> tuple[tuple[str, str], ...]:
    return tuple(
        sorted(
            ((key, terms.term("commodity", key, game_language)) for key in set(rules.asteroid) | set(rules.planetary)),
            key=lambda pair: terms.fold(pair[1]),
        )
    )


def methods_label(methods: frozenset[str], lang: Lang) -> str:
    return ", ".join(method_label(method, lang) for method in METHODS if method in methods)


def source_label(key: str, lang: Lang) -> str:
    """Unknown technical provenance never becomes a player-facing key."""
    return lang.tr(SOURCE_LABELS.get(key, N_("source non précisée")))


def tools_label(signature: str | None, lang: Lang, game_language: str) -> str:
    """Mark exact tool terms at composition, with existing Emerit size labels."""
    parts = []
    for family, size in parse_tool_signature(signature or ""):
        if terms.entry("mining_tool", family) is None:
            parts.append(lang.tr(N_("outil non identifié")))
            continue
        name = sheet.marked_term("mining_tool", family, game_language)
        size_label = lang.tr(TOOL_SIZE_LABELS[size]) if size in TOOL_SIZE_LABELS else lang.tr(N_("taille inconnue"))
        parts.append(lang.tr(N_("{0} ({1})")).format(name, size_label) if size else name)
    return " + ".join(parts) if parts else lang.tr(N_("outillage inconnu"))


def presence_label(option: Option, lang: Lang) -> str:
    """Keep availability, evidence and its dated observation together."""
    site = option.site
    recorded_at = (
        dict(site.facts).get("signal_at") if site.kind == "ring" and site.hotspot is True else site.observed_at
    )
    return lang.tr(N_("{0} · {1} · Relevé le {2}")).format(
        lang.tr(AVAILABILITY[site.availability]),
        lang.tr(PROOF_LABELS[presence_proof(site)]),
        date_label(recorded_at, lang),
    )


def date_label(value: str | None, lang: Lang) -> str:
    if not value:
        return lang.tr(N_("date inconnue"))
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return lang.tr(N_("date illisible"))
    moment = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return lang.tr(N_("{0} à {1} UTC")).format(lang.date(moment), moment.strftime("%H:%M"))


def error(key: str, lang: Lang) -> str:
    return lang.tr(ERRORS.get(key, ERRORS["unavailable"]))


def context_label(result: Result, lang: Lang) -> str:
    context = result.context
    if context.ring_context is not None or context.ground_context is not None:
        lines = []
        for kind in ("ring", "ground"):
            equipment = context.for_kind(kind)
            if equipment is context:
                continue
            selected = equipment.methods
            if result.request.method != "configured":
                selected &= {result.request.method}
            if not selected:
                continue
            capacity = (
                lang.tr(N_("{0} t")).format(lang.num(equipment.capacity))
                if equipment.capacity is not None
                else lang.tr(N_("soute inconnue"))
            )
            origins = {
                "observed": N_("observée"),
                "user": N_("déclarée"),
                "legacy": N_("réglage précédent"),
                "unknown": N_("source inconnue"),
            }
            method_text = (
                methods_label(selected, lang) if equipment.methods_known else lang.tr(N_("méthodes inconnues"))
            )
            lines.append(
                lang.tr(
                    N_("{0} · Méthodes : {1} · Capacité du calcul : {2} ({3}) · Équipement de référence : {4}")
                ).format(
                    lang.tr(ROLE_LABELS.get(equipment.role_key, N_("Configuration de minage"))),
                    method_text,
                    capacity,
                    lang.tr(origins.get(equipment.capacity_source, origins["unknown"])),
                    date_label(equipment.loadout_at, lang),
                )
            )
        return "\n".join(lines)
    capacity = (
        lang.tr(N_("{0} t")).format(lang.num(context.capacity))
        if context.capacity is not None
        else lang.tr(N_("soute inconnue"))
    )
    origins = {
        "setting": N_("réglage de minage"),
        "loadout": N_("dernier relevé du vaisseau"),
        "unknown": N_("source inconnue"),
    }
    origin = lang.tr(origins.get(context.capacity_source, origins["unknown"]))
    tool_observation = date_label(context.loadout_at, lang) if context.tools else lang.tr(N_("outillage inconnu"))
    selected = (
        context.methods
        if result.request.method == "configured"
        else frozenset({result.request.method}) & context.methods
    )
    return lang.tr(N_("Méthodes retenues : {0} · Soute : {1} ({2}) · Outillage observé : {3}")).format(
        methods_label(selected, lang), capacity, origin, tool_observation
    )


def coverage(systems: int, sites: int, lang: Lang) -> str:
    return (
        lang.ntr(*SYSTEM_COUNT, systems).format(lang.num(systems))
        + " · "
        + lang.ntr(*SITE_COUNT, sites).format(lang.num(sites))
    )


def rate_label(option: Option, lang: Lang) -> str:
    if option.rate is None:
        return lang.tr(UNKNOWN_RATE)
    latest = max((ref.ended_at for ref in option.references), default=None)
    return lang.tr(HISTORICAL_RATE).format(lang.decimal(option.rate), date_label(latest, lang))


def summary(result: Result, lang: Lang, game_language: str) -> str:
    counts = tuple(
        lang.ntr(*forms, count).format(lang.num(count))
        for forms, count in (
            (KNOWN_SYSTEM_COUNT, result.system_count),
            (RATE_SITE_COUNT, len(result.comparable)),
            (LEAD_SITE_COUNT, len(result.leads)),
            (REJECTED_SITE_COUNT, len(result.rejected)),
        )
    )
    return lang.tr(N_("{0} depuis {1}, dans {2} AL · {3} · {4}, {5}, {6} · Données lues le {7}")).format(
        terms.term("commodity", result.request.commodity, game_language),
        result.request.center,
        lang.num(result.request.radius),
        *counts,
        date_label(result.received_at, lang),
    )


def table_rows(options: tuple[Option, ...], lang: Lang) -> list[dict[str, Any]]:
    """One best option per system; detail keeps every option, including exclusions."""
    rows = []
    seen = set()
    for option in options:
        site = option.site
        if site.address in seen:
            continue
        seen.add(site.address)
        shown_rate = rate_label(option, lang)
        cadence_at = max((ref.ended_at for ref in option.references), default=None)
        label = dict(site.facts).get("ring_name") or site.name
        rows.append(
            {
                "address": site.address,
                "name": site.system,
                "key": str(site.address),
                "cells": [
                    [site.system, site.system.casefold(), None, None],
                    [lang.decimal(site.distance), site.distance, None, None],
                    [f"{label} · {methods_label(option.methods, lang)}", site.name, None, None],
                    [
                        shown_rate,
                        option.rate,
                        date_label(cadence_at, lang) if option.rate is not None else lang.tr(UNKNOWN_RATE),
                        None,
                    ],
                    [presence_label(option, lang), site.availability, date_label(site.observed_at, lang), None],
                ],
            }
        )
    return rows


def detail(
    result: Result, address: int, lang: Lang, game_language: str, *, offset: int = 0, limit: int = 20
) -> sheet.Document:
    """Compose identities and marked game terms where each fact is emitted."""
    options = [
        option
        for group in (result.comparable, result.leads, result.rejected)
        for option in group
        if option.site.address == address
    ]
    sections = []
    for index, option in enumerate(options[offset : offset + limit], start=offset):
        site = option.site
        label = dict(site.facts).get("ring_name") or site.name
        section = sheet.Section(f"{label} · {methods_label(option.methods or site.methods, lang)}", key=f"site_{index}")
        section.p(presence_label(option, lang))
        section.p(
            lang.tr(N_("Présence : {0} · Relevé le {1} · Source : {2}")).format(
                lang.tr(AVAILABILITY[site.availability]),
                date_label(site.observed_at, lang),
                source_label(site.source, lang),
            )
        )
        if site.class_key:
            section.p(
                lang.tr(N_("Classe : {0}")).format(
                    sheet.marked_term(
                        "ring_class" if site.kind == "ring" else "body_class", site.class_key, game_language
                    )
                )
            )
        if site.distance_ls is not None:
            section.p(lang.tr(N_("Distance dans le système : {0} sl")).format(lang.num(site.distance_ls)))
        if site.kind == "ring":
            section.p(
                lang.tr(N_("Hotspot du minerai sur cet anneau : {0}")).format(
                    lang.tr(N_("relevé"))
                    if site.hotspot
                    else lang.tr(N_("absent du relevé de cet anneau"))
                    if site.hotspot is False
                    else lang.tr(N_("scan propre à l'anneau inconnu"))
                )
            )
            if site.reserve:
                section.p(
                    lang.tr(N_("Réserves : {0}")).format(sheet.marked_term("reserve", site.reserve, game_language))
                )
        for key, value in site.facts:
            if key == "body_hotspots_unassigned":
                section.p(
                    lang.tr(
                        N_(
                            "Des hotspots sont relevés sur le corps le {0}, sans anneau identifié : "
                            "ils ne prouvent pas leur présence ici."
                        )
                    ).format(date_label(value, lang))
                )
            elif key == "signal_at":
                section.p(lang.tr(N_("Relevé des hotspots propre à l'anneau : {0}")).format(date_label(value, lang)))
            elif key == "signal_source":
                section.p(lang.tr(N_("Source des hotspots : {0}")).format(source_label(value, lang)))
            elif key == "all_noted_unavailable":
                section.p(
                    lang.tr(
                        N_(
                            "Les gisements notés de ce minerai sont épuisés ou à éviter. "
                            "D'autres gisements restent possibles ; aucun stock disponible n'est affirmé."
                        )
                    )
                )
            elif key == "unlocated_ore":
                section.p(lang.tr(N_("Minerai noté sans gisement précisément situé : à vérifier sur place.")))
            elif key == "historical_site_without_scan":
                section.p(lang.tr(N_("Site connu par une session située ; classe et stock actuels inconnus.")))
            elif key == "deposit":
                deposit = json.loads(value)
                state = (
                    lang.tr(N_("épuisé"))
                    if deposit["state"] == "exhausted"
                    else lang.tr(N_("à éviter"))
                    if deposit["state"] == "skip"
                    else lang.tr(N_("pas signalé épuisé"))
                )
                section.p(
                    lang.tr(N_("Emplacement {0}, gisement {1} : {2} · {3}, {4} · {5}")).format(
                        lang.num(deposit["number"]),
                        deposit["letter"] or "?",
                        state,
                        lang.num(deposit["latitude"]),
                        lang.num(deposit["longitude"]),
                        date_label(deposit["at"], lang),
                    )
                )
                section.p(
                    lang.tr(N_("Source du gisement : {0} · Premier relevé : {1}")).format(
                        source_label(deposit["source"], lang), date_label(deposit["first_at"], lang)
                    )
                )
        section.p(rate_label(option, lang))
        for reason in option.reasons:
            section.note(lang.tr(REASONS[reason]))
        for ref in option.references:
            section.p(
                lang.tr(N_("Session {0}, du {1} au {2} : {3} t de ce minerai / {4} min sur place")).format(
                    lang.num(ref.session_id),
                    date_label(ref.started_at, lang),
                    date_label(ref.ended_at, lang),
                    lang.num(number(ref.target_tons)),
                    lang.decimal(ref.duration_s / 60)
                    if number(ref.duration_s) is not None
                    else lang.tr(N_("durée inconnue")),
                )
            )
            section.p(
                lang.tr(N_("Couverture des méthodes : {0} · Période complète : {1}")).format(
                    methods_label(ref.methods, lang), lang.tr(N_("oui")) if ref.complete else lang.tr(N_("non"))
                )
            )
            if ref.kind == "ring":
                section.p(
                    lang.tr(N_("Outillage de coupe relevé : {0}")).format(tools_label(ref.tools, lang, game_language))
                )
            if ref.vehicle:
                section.p(
                    lang.tr(
                        N_(
                            "Véhicule de minage planétaire relevé · "
                            "Foreuses actives estimées pendant cette session : {0}"
                        )
                    ).format(lang.num(ref.rigs) if ref.rigs is not None else lang.tr(N_("nombre inconnu")))
                )
        section.note(
            lang.tr(
                N_(
                    "La mesure historique ne garantit pas le stock ni le débit actuels. "
                    "La soute ne multiplie pas le débit."
                )
            )
        )
        section.note(
            lang.tr(
                N_(
                    "Temps au sol : sortie jusqu'au retour à bord, transferts compris. "
                    "Sur astéroïdes : premier événement de minage jusqu'à la fin de la session, "
                    "prospection comprise ; arrivée dans l'anneau et voyage exclus."
                )
            )
        )
        sections.append(section)
    facts = [
        sheet.Fact(
            "mineral", lang.tr(MINERAL), sheet.marked_term("commodity", result.request.commodity, game_language)
        ),
        sheet.Fact("context", lang.tr(N_("Réglages utilisés")), context_label(result, lang)),
        sheet.Fact(
            "travel",
            lang.tr(N_("Voyage")),
            lang.tr(N_("La distance est connue ; nombre de sauts et durée de voyage non estimés.")),
        ),
    ]
    facts.append(
        sheet.Fact(
            "cutting_coverage",
            lang.tr(N_("Portée de la comparaison")),
            lang.tr(
                N_(
                    "Les familles et tailles d'outils relevées filtrent les références historiques. "
                    "Le nombre de modules, leur ingénierie et le rendement actuel "
                    "ne sont pas établis par cette signature."
                )
            ),
        )
    )
    facts.append(sheet.Fact("lead_order", lang.tr(N_("Ordre des pistes")), lang.tr(LEAD_ORDER)))
    facts.append(
        sheet.Fact(
            "site_count",
            lang.tr(N_("Sites de ce système")),
            lang.tr(N_("{0} à {1} sur {2}")).format(
                lang.num(offset + 1 if options else 0),
                lang.num(min(offset + limit, len(options))),
                lang.num(len(options)),
            ),
        )
    )
    facts.append(
        sheet.Fact(
            "session_count",
            lang.tr(N_("Sessions conservées en preuve")),
            lang.num(len({ref.session_id for option in options for ref in option.references})),
        )
    )
    return sheet.Document(options[0].site.system if options else "", "", facts, sections, kind="mineral_search")
