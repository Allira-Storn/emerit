# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Fiche des règles : ce qui rapporte des mérites, où, combien, et ce qu'Emerit en sait de source sûre.

Deux documents, rendus comme les fiches de système (`sheet.Document`) :

- `rules_document` : le catalogue des activités Powerplay et la chaîne des bonus et malus, avec ce qu'Emerit
  compte et ce qu'il laisse de côté faute de mesure ;
- `applied_document` : pour un candidat donné, la liste des règles réellement retenues, valeur par valeur et
  source par source — de quoi vérifier un score ligne à ligne au lieu de le croire.

Rien n'y est inventé : les règles viennent du fichier de règles (sourcé et daté), les chiffres de tes journaux.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import cached_property

from emerit import combat_present, i18n, mining_loops, rank_prose, rare_catalogue, rare_identity, terms
from emerit import loops as power_loops
from emerit import score as scoring
from emerit.candidates import SCOREABLE_ACTIVITIES, STATE_PRICE_TOLERANCE
from emerit.config import Settings
from emerit.market_facts import MarketSaleFact, MarketSaleGroup, group_market_sales
from emerit.msg import duration
from emerit.powerplay import focus_name, parse_timestamp
from emerit.rare_circuits import CommodityIdentity
from emerit.rules import MINING_ACTIVITY, Activity, GameRules
from emerit.sheet import (
    Document,
    Fact,
    Section,
    Table,
    _applied_law_text,
    marked_term,
    mining_origin_rule,
    mining_tonne_rules,
    render_html_doc,
)


@dataclass(frozen=True, slots=True)
class RulesDocumentView:
    """One immutable Rules document and the section destinations rendered with it."""

    title: str
    html: str
    sections: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        if not is_rules_document_view(self):
            raise ValueError("Invalid Rules document view")

    def payment_position(self, activity: str) -> int | None:
        """Find the native payment cell inside its own rendered activity section."""
        keys = [key for key, _title in self.sections]
        section = activity_section_key(activity)
        if section not in keys:
            return None
        marker = f'<a name="{payment_anchor(activity)}"></a>'
        position = self.html.find(marker)
        if position < 0 or self.html.find(marker, position + len(marker)) >= 0:
            return None
        index = keys.index(section)
        beginning = self.html.find(f'<a name="{section}"></a>')
        end = self.html.find(f'<a name="{keys[index + 1]}"></a>') if index + 1 < len(keys) else len(self.html)
        return position + len(marker) if 0 <= beginning < position < end else None

    @classmethod
    def from_document(cls, document: Document, *, lang: i18n.Lang | None = None) -> RulesDocumentView:
        """Snapshot one locally owned document without another acquisition or parse."""
        sections = tuple((section.key, section.title) for section in document.sections)
        html = render_html_doc(document) if lang is None else render_html_doc(document, lang=lang)
        return cls(document.name, html, sections)


def is_rules_document_view(value: object) -> bool:
    """Admit only the canonical immutable shape, without inspecting rendered prose."""
    if type(value) is not RulesDocumentView:
        return False
    title, html, sections = (getattr(value, name, None) for name in ("title", "html", "sections"))
    if type(title) is not str or not title.strip() or type(html) is not str or not html.strip():
        return False
    if type(sections) is not tuple or not sections:
        return False
    keys: set[str] = set()
    for item in sections:
        if type(item) is not tuple or len(item) != 2:
            return False
        key, label = item
        if type(key) is not str or not key or not ("a" <= key[0] <= "z"):
            return False
        if any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in key):
            return False
        if key in keys or type(label) is not str or not label.strip():
            return False
        keys.add(key)
    return True


TARGET_ORDER = ("acquisition", "reinforcement", "undermining")
# ce qui entre dans le score : les lignes en évidence du catalogue, et les sections détaillées d'abord
SCORED = frozenset(SCOREABLE_ACTIVITIES)
# activités dont le rendement se mesure sur ce que tu rends à une station (table `handins`)
HANDIN_OF_ACTIVITY = {
    "cartography": "cartography",
    "exobiology": "exobiology",
    "collect_salvage": "salvage",
    "scan_ships_wakes": "ship_scan",
    "scan_datalinks": "datalink_scan",
    "transport_power_commodities": "power_delivery",
    "holoscreen_hacking": "holoscreen",
    "commit_crimes": "crime_kill",
}
# genres qui se comptent à l'action tentée (un scan muet compte), pas à la valeur rendue
ACTION_KINDS = frozenset(
    {"ship_scan", "datalink_scan", "power_delivery", "holoscreen", "crime_kill"}
)  # ce que tu rends à une station (table `handins`)
# le mot qui compte pour chacune : un scan se compte au scan, une livraison à l'unité, un holo à l'écran
ACTION_UNITS = {
    "power_delivery": i18n.N_("unité livrée"),
    "holoscreen": i18n.N_("écran"),
    "crime_kill": i18n.N_("meurtre"),
}
PASSIVE = {
    "very_low": i18n.N_("demande une attention constante"),
    "low": i18n.N_("demande de l'attention"),
    "none": i18n.N_("demande de l'attention"),
    "moderate": i18n.N_("se mène sans y penser par moments"),
    "high": i18n.N_("tourne presque toute seule"),
}
LEGALITY = {
    "power_war": i18n.N_("Guerre entre puissances, selon la cible et la juridiction"),
    "legal": i18n.N_("légale"),
    "illegal": i18n.N_("illégale"),
    "reinforcement_only": i18n.N_("légale chez toi seulement"),
    "if_not_caught": i18n.N_("illégale si on te voit"),
}
NEEDS = {
    "res": i18n.N_("un RES"),
    "megaship": i18n.N_("un mégavaisseau"),
    "orbital_port": i18n.N_("un port orbital"),
    "settlement": i18n.N_("une colonie"),
    "market": i18n.N_("un marché"),
    "rings": i18n.N_("des anneaux"),
    "station": i18n.N_("une station"),
}


MINING_NEEDS = {
    **NEEDS,
    "rings": i18n.N_("un anneau ou un gisement de surface"),
}
ACQUISITION_MINING_NEEDS = {
    **MINING_NEEDS,
    "rings": i18n.N_("un anneau ou un gisement de surface dans ton système d’appui"),
    "market": i18n.N_("marché du système à acquérir"),
}


def _needs_text(activity: Activity, lang: i18n.Lang | None, effect: str | None = None) -> str:
    """The legacy rings requirement covers both mining methods for mined resources only."""
    labels = NEEDS
    if activity.key == MINING_ACTIVITY:
        labels = ACQUISITION_MINING_NEEDS if effect == "acquisition" else MINING_NEEDS
    if lang is None:
        return ", ".join(labels.get(key, key) for key in activity.needs)
    return ", ".join(lang.tr(labels[key]) if key in labels else key for key in activity.needs)


def _effect(effect: str | None, *, lang: i18n.Lang | None = None) -> str:
    """Keep the marked client term, translating only the absent-effect label."""
    if effect:
        return marked_term("effect", effect)
    return "cible inconnue" if lang is None else lang.tr("cible inconnue")


def _state(state: str) -> str:
    """Un état Powerplay dans l'écran Règles, marqué : son infobulle dit l'autre client."""
    return marked_term("pp_state", state)


def _activity_name(key: str) -> str:
    """Le nom d'une activité (ou de la boucle combinée) dans l'écran Règles, marqué."""
    return marked_term("activity", key)


def _ground(site: str, *, lang: i18n.Lang | None = None) -> str:
    """Un terrain de chasse : « RES [Danger] » (forme courte du site, nom entier en infobulle), la balise de navigation
    d'un système sans RES relevé."""
    if site == "compromised_nav_beacon":
        return marked_term("site", site)
    if site == "nav_beacon":
        return (lang or i18n.lang("fr")).tr("{0}, sans RES relevé").format(marked_term("site", site))
    return f"RES {marked_term('site', site, short=True)}"


def _targets(activity: Activity, *, lang: i18n.Lang | None = None) -> str:
    """Present the same target keys and opaque power names in their original order."""
    parts = [_effect(target, lang=lang) for target in TARGET_ORDER if target in activity.targets]
    if activity.undermining_against:
        effect, powers = _effect("undermining", lang=lang), ", ".join(activity.undermining_against)
        parts.append(f"{effect} contre {powers}" if lang is None else lang.tr("{0} contre {1}").format(effect, powers))
    return ", ".join(parts) or ("nulle part" if lang is None else lang.tr("nulle part"))


def _ethos(activity: Activity, rules: GameRules, power: str | None, *, lang: i18n.Lang | None = None) -> str:
    """Format the loaded multiplier only for the same favoured effects."""
    if not power:
        return "-"
    favoured = [
        _effect(target, lang=lang) for target in TARGET_ORDER if rules.ethos(power, target, activity.key) != 1.0
    ]
    if not favoured:
        return "-"
    if lang is None:
        return f"+{(rules.ethos_multiplier - 1) * 100:.0f} % en " + ", ".join(favoured)
    percent = lang.decimal((rules.ethos_multiplier - 1) * 100, 0, signed=True) + (" %" if lang.source else "%")
    return lang.pgettext("rules-catalogue-ethos", "{0} en {1}").format(percent, ", ".join(favoured))


def _measured(activity: Activity, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None) -> str:
    """Present the same local references, distinguishing measurements and rules."""
    if activity.key == "sell_mined_resources":
        if calibration and calibration.merits_coefficient is not None:
            if lang is None:
                return f"loi recalée sur {calibration.merits_samples} vente(s) de minerai"
            return lang.ntr(
                "loi recalée sur {0} vente de minerai",
                "loi recalée sur {0} ventes de minerai",
                calibration.merits_samples,
            ).format(lang.num(calibration.merits_samples))
        return "loi du fichier de règles" if lang is None else lang.tr("loi du fichier de règles")
    if activity.key == "bounty_hunting":
        display = lang or i18n.lang("fr")
        if calibration and calibration.bounty_rate_by_target:
            rates = ", ".join(
                (
                    f"{display.significant(rate)} cr/mérite en {_effect(target)}"
                    f" ({calibration.bounty_target_samples.get(target, 0)} primes)"
                    if lang is None
                    else lang.tr("{0} cr/mérite en {1} ({2})").format(
                        display.significant(rate),
                        _effect(target, lang=lang),
                        lang.ntr("{0} prime", "{0} primes", calibration.bounty_target_samples.get(target, 0)).format(
                            lang.num(calibration.bounty_target_samples.get(target, 0))
                        ),
                    )
                )
                for target, rate in sorted(calibration.bounty_rate_by_target.items())
            )
            return rates
        if not activity.rate:
            return "-"
        return (
            f"{display.significant(activity.rate)} cr/mérite (fichier de règles)"
            if lang is None
            else lang.tr("{0} cr/mérite (fichier de règles)").format(display.significant(activity.rate))
        )
    if activity.key == "power_kills" and calibration and calibration.power_kill_merits:
        units = calibration.power_kill_units or {}
        references = []
        for target, (merits, count) in sorted(calibration.power_kill_merits.items()):
            if lang is None:
                reference = (
                    f"{merits:g} mérites par kill en {_effect(target)} ({count} kill(s)"
                    + (f", unité {units[target][0]:g} par poids de rang" if target in units else "")
                    + ")"
                ).replace(".", ",")
            else:
                number = f"{merits:g}"
                displayed = abs(float(number))
                plural_count = 0 if displayed < 1 else 1 if displayed == 1 else 2
                if lang.source:
                    number = number.replace(".", ",")
                reference = lang.ntr("{0} mérite par kill en {1}", "{0} mérites par kill en {1}", plural_count).format(
                    number, _effect(target, lang=lang)
                )
                kills = lang.ntr("{0} kill", "{0} kills", count).format(lang.num(count))
                unit = ""
                if target in units:
                    value = f"{units[target][0]:g}"
                    unit = lang.tr(", unité normalisée : {0}").format(value.replace(".", ",") if lang.source else value)
                reference += " (" + kills + unit + ")"
            references.append(reference)
        return ", ".join(references)
    kind = HANDIN_OF_ACTIVITY.get(activity.key)
    if kind in ACTION_KINDS and calibration and calibration.action_yield:
        # une action se compte à l'action tentée, payée ou non : c'est ce que rapportent cent essais
        unit = ACTION_UNITS.get(kind or "", "scan")
        if lang is not None:
            unit = lang.tr(ACTION_UNITS[kind]) if kind in ACTION_UNITS else lang.tr("scan")
        digits = 2 if kind == power_loops.DELIVERY_KIND else 1  # une unité livrée au centième, comme le score
        measured = [
            (
                f"{power_loops._dec(value, digits)} par {unit} en {_effect(target)} ({actions}"
                f" {'unité(s)' if kind == power_loops.DELIVERY_KIND else 'tenté(s)'})"
                if lang is None
                else lang.tr("{0} par {1} en {2} ({3})").format(
                    lang.decimal(value, digits),
                    unit,
                    _effect(target, lang=lang),
                    (
                        lang.ntr("{0} unité", "{0} unités", actions)
                        if kind == power_loops.DELIVERY_KIND
                        else lang.ntr("{0} tentative", "{0} tentatives", actions)
                    ).format(lang.num(actions)),
                )
            )
            for (action_kind, target), (value, actions, _paid) in sorted(calibration.action_yield.items())
            if action_kind == kind
        ]
        if measured and kind == power_loops.DELIVERY_KIND:
            # mises en commun, les livraisons sont au niveau sans pénalité et hors avantage d'escadron (D239)
            return (
                "mérites : " + ", ".join(measured) + ", au niveau sans pénalité et hors avantage d'escadron"
                if lang is None
                else lang.tr("mérites : {0}").format(", ".join(measured))
                + lang.tr(", au niveau sans pénalité et hors avantage d'escadron")
            )
        if measured:
            return (
                "mérites : " + ", ".join(measured)
                if lang is None
                else lang.tr("mérites : {0}").format(", ".join(measured))
            )
    if kind and calibration:
        # l'unité qui parle : un objet rendu se compte à l'objet, une donnée vendue à sa valeur
        per_item = (calibration.handin_per_item or {}).get(kind) or {}
        if per_item:
            best = sorted(per_item.items(), key=lambda kv: -kv[1][0])[:3]
            return (
                ", ".join(f"{label.lower()} {merits:.0f}" for label, (merits, _n) in best) + " mérites par objet"
                if lang is None
                else lang.tr("Mérites par objet : {0}").format(
                    ", ".join(f"{label} {lang.num(merits)}" for label, (merits, _n) in best)
                )
            )
        rate = calibration.handin_rate_by_kind.get(kind)
        if rate:
            samples = calibration.handin_kind_samples.get(kind, 0)
            if lang is not None:
                template = (
                    lang.tr("{0} cr de valeur brute par mérite ({1})")
                    if kind in ("cartography", "exobiology")
                    else lang.tr("{0} cr de données par mérite ({1})")
                )
                return template.format(
                    lang.num(rate), lang.ntr("{0} remise", "{0} remises", samples).format(lang.num(samples))
                )
            unit = "cr de valeur brute" if kind in ("cartography", "exobiology") else "cr de données"
            return f"{scoring.fmt_merits(rate)} {unit} par mérite ({samples} remise(s), chez toi seulement)"
    return "pas encore mesurée" if lang is None else lang.tr("aucune mesure présentée ici")


HANDIN_LABELS = {
    "cartography": i18n.N_("Données cartographiques"),
    "exobiology": i18n.N_("Échantillons biologiques"),
    "salvage": i18n.N_("Sauvetage rendu au contact"),
}


def _handins_section(
    calibration: scoring.Calibration | None,
    names: Mapping[int, str] | None,
    *,
    lang: i18n.Lang | None = None,
) -> Section | None:
    """Compare the measured credit value per merit by hand-in type and location."""
    if calibration is None or not calibration.handin_rate_by_kind:
        return None

    def rate_text(value: float | None) -> str:
        number = scoring.fmt_merits(value)
        if lang is None:
            return f"{number} cr/mérite"
        if not lang.source:
            number = number.replace(" ", ",")
        return lang.tr("{0} cr/mérite").format(number)

    def sample_text(count: int) -> str:
        if lang is None:
            return f"{count} remise(s)"
        return lang.ntr("{0} remise", "{0} remises", count).format(lang.num(count))

    language = lang or i18n.lang("fr")
    section = Section(language.tr("Où rendre ce que tu rapportes"))
    section.p(
        language.tr(
            "Ce tableau compare la valeur remise en crédits par mérite à partir des remises retenues ayant"
            " rapporté des mérites. Pour chaque genre, il présente le taux global puis jusqu’à trois systèmes"
            " disposant de mesures, du taux le plus bas au plus haut."
        )
    )
    overall = "toutes remises confondues" if lang is None else lang.tr("toutes remises retenues confondues")
    rows: list[list[str]] = []
    for kind, rate in sorted(calibration.handin_rate_by_kind.items()):
        label = (
            lang.tr(HANDIN_LABELS[kind])
            if lang is not None and kind in HANDIN_LABELS
            else HANDIN_LABELS.get(kind, kind)
        )
        samples = calibration.handin_kind_samples.get(kind, 0)
        rows.append([label, overall, rate_text(rate), sample_text(samples)])
        systems = calibration.handin_rates.get(kind) or {}
        best = sorted(systems.items(), key=lambda item: item[1])[:3]
        for address, system_rate in best:
            name = (names or {}).get(address, str(address))
            count = (calibration.handin_samples.get(kind) or {}).get(address, 0)
            rows.append(["", name, rate_text(system_rate), sample_text(count)])
    columns = (
        ("Remise", "Où", "Ce qu'elle paie", "Mesuré sur")
        if lang is None
        else (lang.tr("Remise"), lang.tr("Où"), lang.tr("Crédits par mérite"), lang.tr("Mesuré sur"))
    )
    section.table(Table(columns, rows))
    section.note(
        "Moins de crédits par mérite vaut mieux : c'est ce que coûte un mérite en valeur de données rendues."
        if lang is None
        else lang.tr(
            "Un taux plus bas signifie qu’un mérite correspond à moins de valeur remise dans ces mesures. Ces taux"
            " décrivent les remises mesurées ; ils ne garantissent pas les mérites de ta prochaine remise."
        )
    )
    return section


def _vulnerable_powers(activity: Activity, rules: GameRules) -> list[str]:
    """Puissances qui sont faibles à cette activité dans leurs systèmes (×1,5 sur les mérites de déstabilisation)."""
    return [power for power, keys in rules.vulnerabilities.items() if activity.key in keys]


def _ethos_line(activity: Activity, rules: GameRules, power: str | None, *, lang: i18n.Lang | None = None) -> str:
    """Keep the canonical ethos selection and localize only its presentation."""
    favoured = [_effect(target) for target in TARGET_ORDER if rules.ethos(power, target, activity.key) != 1.0]
    if not favoured:
        message = i18n.N_("aucun : cette activité n'est pas dans l'éthos de ta puissance")
        return message if lang is None else lang.tr(message)
    if lang is not None:
        number = f"{rules.ethos_multiplier:g}"
        if lang.code == "fr":
            number = number.replace(".", ",")
        return lang.tr("×{0} en {1}").format(number, ", ".join(favoured))
    return f"×{rules.ethos_multiplier:g} en ".replace(".", ",") + ", ".join(favoured)


def _bounty_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Ce qui fait un mérite de prime : le montant de la prime, le terrain, et les multiplicateurs du lieu."""
    lang = lang or i18n.lang("fr")
    rows: list[list[str]] = []
    rows.append(
        [
            lang.tr("Quand les mérites tombent"),
            lang.tr("à la destruction du vaisseau, pas à l'encaissement"),
            lang.tr("Fil « Powerplay 2.0 Activities » et vérification sur 752 primes dans les journaux du jeu."),
        ]
    )
    bounty = rules.activities.get("bounty_hunting")
    shipped = ", ".join(
        lang.tr("{0} en {1}").format(lang.significant(rate), _effect(effect, lang=lang))
        for effect, rate in (bounty.effect_rates if bounty else ())
    )
    rows.append(
        [
            lang.tr("Ce qui fait le mérite"),
            lang.tr(
                "le montant de chaque récompense, une ligne de mérites par faction qui récompense le kill : mérites ="
                " ⌊(1 + avantage d'escadron) × ⌊montant ÷ taux⌋⌋"
            )
            + (lang.tr(" (taux des règles en crédits par mérite : {0})").format(shipped) if shipped else ""),
            (
                lang.tr(
                    "Comparaison des récompenses de chaque faction avec les gains de mérites. Dans un système,"
                    " les 46 primes concordaient à un mérite près."
                )
            ),
        ]
    )
    if calibration and calibration.bounty_rate_by_target:
        for target, rate in sorted(calibration.bounty_rate_by_target.items()):
            samples = calibration.bounty_target_samples.get(target, 0)
            rows.append(
                [
                    lang.tr("Taux en {0}").format(_effect(target, lang=lang)),
                    lang.tr("{0} crédits de prime pour un mérite, avant l’avantage d’escadron").format(
                        lang.significant(rate)
                    ),
                    lang.ntr("mesure sur {0} prime payée", "médiane de tes {0} primes payées", samples).format(
                        lang.quantity(samples)
                    ),
                ]
            )
    rows.append(
        [
            lang.tr("Le terrain ne change pas le taux"),
            lang.tr("Un crédit de prime vaut autant de mérites en {0} qu’en {1}.").format(
                _ground("res_hazardous", lang=lang), _ground("res_low", lang=lang)
            ),
            (
                lang.tr(
                    "Comparaison dans un même système entre deux types de sites, avec moins de 0,3 % d’écart"
                    " entre les taux mesurés."
                )
            ),
        ]
    )
    if calibration and calibration.bounty_speed_by_site:
        for site, speed in sorted(calibration.bounty_speed_by_site.items(), key=lambda kv: -kv[1]):
            samples = calibration.bounty_site_samples.get(site, 0)
            rows.append(
                [
                    lang.tr("Ton débit en {0}").format(_ground(site, lang=lang)),
                    lang.tr("{0} crédits de primes par heure").format(lang.num(speed)),
                    lang.ntr(
                        "médiane sur {0} chasse sur ce terrain", "médiane de tes {0} chasses sur ce terrain", samples
                    ).format(lang.quantity(samples)),
                ]
            )
    rows.append(
        [
            lang.tr("Ce qu'Emerit en fait"),
            lang.tr(
                "Rendement estimé (mérites/h) = crédits de primes par heure sur ce type de site ÷ crédits par"
                " mérite dans ce système"
            ),
            lang.tr("calcul d'Emerit"),
        ]
    )
    return rows


def _handin_rows(
    kind: str,
    calibration: scoring.Calibration | None,
    names: Mapping[int, str] | None,
    *,
    lang: i18n.Lang | None = None,
) -> list[list[str]]:
    """Show observed payouts per counted action, item or credit of raw hand-in value."""
    rows: list[list[str]] = []
    if calibration is None:
        return rows
    lang = lang or i18n.lang("fr")
    tr = lang.tr
    if kind in ACTION_KINDS:
        unit = tr(ACTION_UNITS[kind]) if kind in ACTION_UNITS else tr("scan")
        digits = 2 if kind == power_loops.DELIVERY_KIND else 0
        for (action_kind, target), (per_action, actions, paid) in sorted(
            (calibration.action_yield or {}).items(), key=lambda item: -item[1][0]
        ):
            if action_kind != kind:
                continue
            word = _effect(target, lang=lang)
            samples = (calibration.action_samples or {}).get((action_kind, target)) or []
            if paid < 3 and samples:
                for system, units, merits, day in samples:
                    try:
                        when = lang.day_month(parse_timestamp(day))
                    except (ValueError, OverflowError):
                        when = day
                    rows.append(
                        [
                            tr("Observé en {0}").format(word),
                            tr("{0} · quantité : {1} · {2} mérites").format(
                                system, lang.quantity(units), lang.quantity(merits)
                            ),
                            tr("{0} · {1} mérites par {2}").format(
                                when, lang.decimal(merits / max(units, 1), digits), unit
                            ),
                        ]
                    )
                ratios = sorted(merits / max(units, 1) for _s, units, merits, _d in samples)
                if len(ratios) > 1 and ratios[0] and ratios[-1] / ratios[0] > 10:
                    rows.append(
                        [
                            tr("Écart inexpliqué"),
                            tr(
                                "Le gain par unité le plus élevé dépasse dix fois le plus faible. Une prime"
                                " d’assignation enregistrée à la même seconde peut expliquer l’écart."
                            ),
                            tr("À confirmer avec une autre action du même type."),
                        ]
                    )
                continue
            value = tr("{0} mérites par {1}").format(lang.decimal(per_action, max(digits, 1)), unit)
            source = tr("Quantité : {0}. Actions rémunérées : {1}.").format(lang.quantity(actions), lang.quantity(paid))
            pooled = calibration.loops.delivery_by_effect.get(target) if kind == power_loops.DELIVERY_KIND else None
            if pooled is not None:
                with rank_prose.structured():
                    adjustments = power_loops._pooled_text(pooled.systems, pooled.assumed, "livraison(s)", pooled.left)
                value += tr(", hors avantage d'escadron") + rank_prose.render(
                    adjustments, rank_prose.RankProseContext(lang, terms.current())
                )
                source += " " + tr("Le score applique les pénalités du système et ton avantage d’escadron.")
            rows.append([tr("Gain par {0} en {1}").format(unit, word), value, source])
        return rows
    per_item = (calibration.handin_per_item or {}).get(kind) or {}
    for label, (merits, items) in sorted(per_item.items(), key=lambda kv: -kv[1][0]):
        rows.append(
            [
                tr("Gain pour {0}").format(label),
                tr("{0} mérites par objet").format(lang.num(merits)),
                tr("Objets remis : {0}").format(lang.quantity(items)),
            ]
        )
    rate = (calibration.handin_rate_by_kind or {}).get(kind)
    if rate and not per_item:
        samples = calibration.handin_kind_samples.get(kind, 0)
        rows.append(
            [
                tr("Ce que paie la valeur rendue"),
                tr("{0} crédits de valeur brute pour un mérite").format(lang.num(rate)),
                tr("Remises ayant servi à la médiane : {0}").format(lang.quantity(samples)),
            ]
        )
    if per_item:
        rows.append(
            [
                tr("Le lieu compte aussi"),
                tr("Le gain par objet varie selon le système."),
                tr("Trop peu de remises observées pour donner un taux par système."),
            ]
        )
        return rows
    systems = (calibration.handin_rates or {}).get(kind) or {}
    for address, system_rate in sorted(systems.items(), key=lambda item: item[1])[:3]:
        name = (names or {}).get(address, str(address))
        count = ((calibration.handin_samples or {}).get(kind) or {}).get(address, 0)
        rows.append(
            [
                tr("Chez toi, à {0}").format(name),
                tr("{0} crédits de valeur brute pour un mérite").format(lang.num(system_rate)),
                tr("Remises observées : {0}").format(lang.quantity(count)),
            ]
        )
    return rows


def _mining_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Explain the loaded mining rules and the player's observed sales in the interface language."""
    lang = lang or i18n.lang("fr")
    mining = rules.mining_rules
    formula = (
        lang.tr(
            "mérites = ⌊coefficient × tonnes admissibles × prix ÷ 1 000⌋. L’avantage d’escadron s’applique au"
            " résultat entier."
        )
        if rules.score.merits_formula == "linear"
        else lang.tr("mérites = ⌊coefficient × √(prix × tonnes par lot)⌋ × nombre de lots")
    )
    rows = [
        [
            lang.tr("Ce qui fait le mérite"),
            formula,
            lang.ntr(
                "La loi vient de ventes appariées aux mérites. Emerit l’ajuste à partir de {0} vente personnelle.",
                "La loi vient de ventes appariées aux mérites. Emerit l’ajuste à partir de {0} ventes personnelles.",
                rules.score.min_samples,
            ).format(lang.quantity(rules.score.min_samples)),
        ]
    ]
    for key, same in (
        ("undermining", mining.undermining_same_system),
        ("reinforcement", mining.reinforcement_same_system),
    ):
        rows.append(
            [lang.tr("Lieu"), mining_origin_rule(key, same, lang, terms.current()), lang.tr("fichier de règles")]
        )
    reach = ", ".join(
        lang.tr("{0} à {1} AL").format(
            marked_term("pp_state", state), lang.significant(mining.acquisition_range_ly[state])
        )
        for state in mining.acquisition_source_states
        if state in mining.acquisition_range_ly
    )
    rows.append(
        [
            lang.tr("Lieu"),
            lang.tr(
                "En {0}, extrais le minerai dans un système d’appui de ta puissance ({1}) et vends-le dans la cible."
            ).format(_effect("acquisition"), reach or lang.tr("portée inconnue")),
            lang.tr(
                "Les ventes appariées confirment le paiement en {0} et en {1} depuis un système d’appui."
                " Les distances limites et le cas du minerai de la cible viennent des guides"
                " communautaires et restent à vérifier."
            ).format(_effect("undermining"), _effect("acquisition")),
        ]
    )
    law = _applied_law_text(rules, "acquisition", lang=lang, terms_code=terms.current())
    if law:
        rows.append(
            [
                _effect("acquisition"),
                law,
                lang.supplied("rules.score.acquisition.source", rules.score.acquisition_source)
                or lang.tr("fichier de règles"),
            ]
        )
    tonne = mining_tonne_rules(rules, lang)
    for key, retained, evidence in (
        (
            "carrier_tons",
            mining.carrier_transfer_keeps_merits,
            lang.tr("Une reprise de cargaison suivie d’une vente n’a donné aucun mérite."),
        ),
        (
            "quay_tons",
            mining.station_refined_keeps_merits,
            lang.tr("Les gains appariés correspondent aux tonnes entières admissibles."),
        ),
        (
            "backlog_tons",
            mining.full_hold_refined_keeps_merits,
            lang.tr(
                "Des ventes appariées distinguent le minerai déjà embarqué du reliquat raffiné après libération"
                " de la soute."
            ),
        ),
    ):
        rows.append([*tonne[key], lang.tr("fichier de règles") if retained else evidence])
    if not mining.full_hold_refined_keeps_merits:
        rows.append(
            [
                lang.tr("Soute pleine"),
                lang.tr("une vente qui la vide ne paie que ce qu'elle tenait"),
                lang.tr(
                    "Une vente appariée confirme que le gain porte sur le minerai embarqué avant la libération"
                    " de la soute."
                ),
            ]
        )
    drones = rules.drones
    if drones.synthesis_materials:
        materials = ", ".join(
            lang.tr("{0} {1}").format(marked_term("material", name), lang.quantity(amount))
            for name, amount in drones.synthesis_materials.items()
        )
        rows.append(
            [
                lang.tr("Drones"),
                lang.tr(
                    "{0} t de soute chacun ; une synthèse « {1} » en rend {2} pour {3}. Une station qui réarme"
                    " les vend."
                ).format(
                    lang.quantity(drones.drone_tons),
                    drones.synthesis_recipe,
                    lang.quantity(drones.per_synthesis),
                    materials,
                ),
                lang.tr("mesuré : {0}").format(lang.supplied("rules.mining.drones.source", drones.source))
                if drones.source
                else lang.tr("fichier de règles"),
            ]
        )
        with rank_prose.structured():
            window = mining_loops.minutes(drones.reconnect_flight_seconds)
        rows.append(
            [
                "",
                lang.tr(
                    "collecteurs en vol à une reconnexion : ceux lancés dans les {0} précédant le chargement du jeu"
                ).format(rank_prose.render(window, rank_prose.RankProseContext(lang, terms.current()))),
                lang.tr(
                    "choix d’Emerit fondé sur la durée de vie communautaire de 5 à 12 min selon le contrôleur,"
                    " encore à vérifier"
                ),
            ]
        )
    if calibration and calibration.merits_coefficient is not None:
        count = calibration.merits_samples
        measured = lang.ntr("{0} vente appariée", "{0} ventes appariées", count).format(lang.quantity(count))
        note = calibration.coefficient_note
        if note == scoring.standard_mining_note(count):
            measured = lang.tr("{0} aux niveaux de pénalité {1}/{1}").format(
                measured, marked_term("penalty_level", "standard")
            )
        elif note:
            measured = lang.tr("{0} — {1}").format(measured, note)
        rows.append(
            [
                lang.tr("Ta loi"),
                lang.tr("coefficient {0}").format(lang.decimal(calibration.merits_coefficient, 6)),
                measured,
            ]
        )
    return rows


def _mission_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Show credit donations per million by effect alongside the published observations."""
    lang = lang or i18n.lang("fr")
    tr = lang.tr
    rows = [
        [
            tr("Dons de crédits observés"),
            tr(
                "Dans les journaux de référence, des dons de crédits ont rapporté des mérites. Les 201 autres"
                " missions observées n’en ont rapporté aucun."
            ),
            tr("Appariement des fins de mission et des gains de mérites dans les journaux du jeu."),
        ]
    ]
    for target, (rate, count) in sorted((calibration.donation_yield if calibration else {}).items()):
        rows.append(
            [
                tr("Pour un million de crédits donné en {0}").format(_effect(target, lang=lang)),
                tr("{0} mérites").format(lang.grouped_decimal(rate, 1)),
                lang.ntr(
                    "Médiane de {0} don rémunéré dans tes journaux.",
                    "Médiane de {0} dons rémunérés dans tes journaux.",
                    count,
                ).format(lang.quantity(count)),
            ]
        )
    rows.extend(
        [
            [
                tr("Ce qu’un don mesure"),
                tr(
                    "Un don renseigne sur le taux de mérites du système, même si tu n’y as encore jamais vendu de"
                    " minerai. La vulnérabilité de la puissance ciblée aux ventes de minerai intervient à la"
                    " vente."
                ),
                tr("Comparaison des dons et des pénalités relevées dans trois systèmes."),
            ],
            [
                tr("Transport de puissance"),
                tr(
                    "Les données ou le matériel pris chez un contact de ta puissance et livrés à un autre"
                    " relèvent de l’activité « {0} »."
                ).format(_activity_name("transport_power_commodities")),
                tr("Condition signalée en septembre 2026."),
            ],
        ]
    )
    return rows


def _exploration_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Explain the observed per-system award, rounding and differences between selling locations."""
    lang = lang or i18n.lang("fr")
    tr = lang.tr
    return [
        [
            tr("Quand les mérites tombent"),
            tr(
                "Les journaux de référence enregistrent un gain juste avant la vente pour chaque"
                " système dont les données ont été vendues. Une même attribution peut apparaître deux"
                " fois."
            ),
            tr("Emerit retient le gain qui fait avancer le compteur de mérites."),
        ],
        [
            tr("Ce qui fait le mérite"),
            tr("Le calcul utilise la valeur brute des données. Mérites = ⌊valeur du système ÷ taux⌋."),
            tr("Onze ventes cartographiques comparées système par système."),
        ],
        [
            tr("Commission et première découverte"),
            tr(
                "Dans ces ventes, la commission de la station et la prime de première découverte ne changent"
                " pas les mérites."
            ),
            tr("Les mérites concordent avec la valeur brute, y compris lors d’une vente avec commission."),
        ],
        [
            tr("L’arrondi se fait système par système"),
            tr(
                "Si les données d’un système valent moins que le taux en crédits par mérite, elles rapportent"
                " zéro. Une vente groupée arrondit chaque système séparément."
            ),
            tr("Sept ventes sans récompense sous le seuil dans les systèmes de la puissance."),
        ],
        [
            tr("Où les ventes ont rapporté des mérites"),
            tr(
                "Les ventes ayant rapporté des mérites ont eu lieu dans des systèmes contrôlés par la"
                " puissance du commandant."
            ),
            tr("Les ventes observées hors des systèmes de la puissance n’ont produit aucun mérite."),
        ],
        [
            tr("Le taux dépend du système"),
            tr(
                "Les valeurs mesurées en crédits par mérite varient d’un facteur trois entre les systèmes de"
                " l’échantillon."
            ),
            tr("Environ {0} crédits par mérite mesurés dans un système {1}.").format(
                lang.num(12000), _state("Exploited")
            ),
        ],
    ]


def _exobiology_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Show the limits of recorded exobiology awards and the First Logged bonus."""
    lang = lang or i18n.lang("fr")
    return [
        [
            lang.tr("Quand les mérites tombent"),
            lang.tr("Autour de la vente, le jeu enregistre un lot par espèce."),
            lang.tr("Des gains ont été enregistrés avant et après la même vente."),
        ],
        [
            lang.tr("Ce qui fait le mérite"),
            lang.tr(
                "La valeur brute encaissée, prime de premier enregistrement comprise,"
                " entre dans le calcul. Mérites = ⌊valeur ÷ taux⌋."
            ),
            lang.tr("Les remises avec prime concordent avec la somme de la valeur et de la prime."),
        ],
        [
            lang.tr("Le taux de référence"),
            lang.tr("Environ 160 700 crédits de valeur brute par mérite dans les systèmes ordinaires observés."),
            lang.tr("De 160 382 à 161 149 crédits par mérite dans quatre systèmes."),
        ],
        [
            lang.tr("Un repère"),
            lang.tr(
                "Un échantillon de Stratum Tectonicas d’environ 19 millions de crédits a rapporté"
                " 118 mérites dans chacun des deux systèmes observés."
            ),
            lang.tr("Deux remises, l’une en système {0}, l’autre en système {1}.").format(
                _state("Exploited"), _state("Fortified")
            ),
        ],
        [
            lang.tr("Où ça paie"),
            lang.tr("Les remises ont rapporté des mérites dans des systèmes de la puissance du joueur."),
            lang.tr("Les remises observées ailleurs n’ont rapporté aucun mérite."),
        ],
        [
            lang.tr("Variation selon le système"),
            lang.tr(
                "Dans un système attaqué, la cartographie et l’exobiologie ont rapporté environ 1,72 fois"
                " leur taux ordinaire sur la même période."
            ),
            lang.tr("Trois remises d’exobiologie, à environ 92 623 crédits par mérite."),
        ],
    ]


def _holoscreen_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Les holo-écrans : une valeur fixe par système, et une cadence qui se mesure à la minute."""
    lang = lang or i18n.lang("fr")
    return [
        [
            lang.tr("Comment ça se passe"),
            lang.tr(
                "un drone de reconnaissance lancé sur le port, une infraction mineure (1 000 cr d'amende), puis"
                " l'écran change de puissance"
            ),
            lang.tr("mesuré (11 piratages, journal `HoloscreenHacked`)"),
        ],
        [
            lang.tr("Ce que paie un écran"),
            lang.tr("une valeur fixe dans un système donné, quelle que soit la puissance affichée avant"),
            lang.tr(
                "Le gain était identique pour trois puissances affichées sur les écrans piratés dans un même système."
            ),
        ],
        [
            lang.tr("Le lieu fait tout"),
            lang.tr(
                "Les gains mesurés variaient entre un système vulnérable à l’état « {0} » en {1} et deux"
                " systèmes en {2}."
            ).format(_state("Stronghold"), _effect("undermining"), _effect("reinforcement")),
            lang.tr("mesuré, trois systèmes seulement"),
        ],
        [
            lang.tr("Ta cadence"),
            (
                lang.tr(
                    "Sur huit écrans, le rythme des piratages a été mesuré séparément de la durée totale avec"
                    " l’approche et le départ."
                )
            ),
            lang.tr("mesuré (une seule session : à confirmer)"),
        ],
        [
            lang.tr("Ce que ça coûte"),
            lang.tr(
                "un drone par écran (101 cr) et 1 000 cr d'amende — mais ta réputation auprès du propriétaire"
                " du port en souffre"
            ),
            lang.tr("mesuré (13 infractions « stationTamperingMinor »)"),
        ],
    ]


@dataclass(frozen=True)
class _MarketContext:
    language: i18n.Lang
    terms_code: str
    groups: tuple[MarketSaleGroup, ...]

    @cached_property
    def identities(self) -> dict[str, CommodityIdentity]:
        """Share only commodity identity across sales. Prices, quantities and gains belong to each transaction."""
        by_symbol: dict[str, list[MarketSaleFact]] = {}
        for group in self.groups:
            for sale in group.sales:
                by_symbol.setdefault(sale.commodity, []).append(sale)
        found = {}
        for symbol, sales in by_symbol.items():
            identity = rare_identity.resolve(symbol, rare_identity.collect(sales), include_after_sale=True)
            if identity is not None:
                found[symbol] = identity
        return found


def _market_context(calibration: scoring.Calibration | None, *, language: i18n.Lang | None = None) -> _MarketContext:
    return _MarketContext(
        language or i18n.interface(),
        terms.current(),
        group_market_sales(calibration.market_sale_facts if calibration else ()),
    )


def _has_native_market_input(calibration: scoring.Calibration | None) -> bool:
    return calibration is not None and bool(calibration.market_sale_facts or not calibration.market_sales)


def _receipt_rarity_text(sale: MarketSaleFact, context: _MarketContext) -> str:
    """Explain exactly what the local market capture reported, relative to this sale."""
    evidence = sale.rarity
    tr = context.language.tr
    if evidence.status == "explicit":
        label = tr("Indiqué rare le {0}") if evidence.value else tr("Indiqué non rare le {0}")
        text = label.format(evidence.observed_at)
        if evidence.relation == "after":
            return text + " · " + tr("Relevé après cette vente")
        at_sale = parse_timestamp(evidence.observed_at) == parse_timestamp(sale.sold_at)
        explicit = [item for item in evidence.observations if item.status == "explicit"]
        if any(item.relation == "after" for item in explicit):
            text += " · " + (
                tr("Relevés concordants au moment de la vente et après")
                if at_sale
                else tr("Relevés concordants avant et après la vente")
            )
        else:
            text += " · " + (
                tr("Relevé au même instant que cette vente") if at_sale else tr("Relevé avant cette vente")
            )
        return text
    if evidence.reason == "temporal_mismatch":
        return tr("Dates incohérentes dans les relevés de ce marché")
    if evidence.status == "conflict":
        return tr("Relevés contradictoires dans ce marché")
    if evidence.status == "budget_exhausted":
        return tr("Limite de lecture atteinte dans ce marché")
    if evidence.status == "invalid":
        return tr("Relevé de marché invalide")
    if evidence.status == "unavailable":
        return tr("Relevé de marché indisponible")
    return tr("Aucune indication de rareté exploitable sur ce marché pour cette vente.")


def _rarity_text(sale: MarketSaleFact, context: _MarketContext) -> str:
    tr = context.language.tr
    identity = context.identities.get(sale.commodity)
    local = _receipt_rarity_text(sale, context)
    if identity is None:
        return local if sale.rarity.status == "explicit" else tr("Rareté inconnue") + " · " + local
    parts = []
    if rare_catalogue.known_rare(sale.commodity):
        parts.append(tr("Marchandise rare du catalogue EDCD/EDDI."))
    if identity.status == "explicit":
        parts.append(
            tr("Marchandise indiquée rare au marché {0}, le {1}.").format(identity.market_id, identity.observed_at)
        )
    if identity.conflicting_report:
        parts.append(
            tr("Relevé contraire au marché {0}, le {1}.").format(
                identity.conflicting_market_id, identity.conflicting_at
            )
        )
    parts.append(local)
    return " · ".join(parts)


def _commercial_groups(rules: GameRules, context: _MarketContext, kind: str) -> tuple[MarketSaleGroup, ...]:
    def matches(sale: MarketSaleFact) -> bool:
        flood = sale.total_sale / max(sale.tons, 1) <= rules.verification.flood_price_max
        rich = sale.margin >= rules.verification.high_profit_margin
        if kind == "flood_markets":
            return flood
        if kind == "sell_high_profit":
            return rich
        return (
            sale.commodity in context.identities
            or (sale.rarity.status == "explicit" and sale.rarity.value is True)
            or (not rich and not flood)
        )

    selected: list[MarketSaleGroup] = []
    for group in context.groups:
        sales = tuple(sale for sale in group.sales if matches(sale))
        if sales:
            # An identity collision remains inspectable in full whenever any
            # variant is eligible; it still cannot establish a complete total.
            selected.append(group if group.ambiguous else MarketSaleGroup(sales))
    return tuple(selected)


def _market_gain(group: MarketSaleGroup, language: i18n.Lang) -> str:
    if group.ambiguous:
        return language.tr("Ventes ambiguës : total complet non établi")
    if group.missing_merits == len(group.sales):
        count = group.missing_merits
        paid = (
            language.tr("Mérites de cette vente inconnus")
            if count == 1
            else language.ntr("Mérites inconnus pour {0} vente", "Mérites inconnus pour {0} ventes", count).format(
                language.num(count)
            )
        )
    elif group.missing_merits:
        paid = language.tr("Mérites mesurés (sous-total partiel) : {0}").format(language.num(group.measured_merits))
    else:
        paid = language.tr("Mérites mesurés : {0}").format(language.num(group.measured_merits))
    if 0 < group.missing_merits < len(group.sales):
        count = group.missing_merits
        paid += " · " + language.ntr(
            "Mérites inconnus pour {0} vente", "Mérites inconnus pour {0} ventes", count
        ).format(language.num(count))
    if not group.ambiguous and all(sale.expected_merits is not None for sale in group.sales):
        paid += " · " + language.tr("Mérites attendus : {0}").format(
            language.num(sum(sale.expected_merits for sale in group.sales))
        )
    return paid


def _native_market_rows(
    rules: GameRules, context: _MarketContext, kind: str, *, details: bool = False
) -> list[list[str]]:
    language = context.language
    tr = language.tr
    groups = _commercial_groups(rules, context, kind)
    rows: list[list[str]] = []
    for group in groups if details else groups[:4]:
        sales = group.sales if details else group.sales[:1]
        for sale in sales:
            name = marked_term("commodity", sale.commodity, lang=context.terms_code)
            identity = tr("Référence de la vente : {0}").format(language.num(sale.event_id))
            reference = tr("Vente du {0}").format(sale.sold_at) + " · " + identity
            commodity = tr("Marchandise : {0}").format(name)
            count = len({item.event_id for item in group.sales})
            count_text = (
                tr("Ventes ambiguës : total complet non établi")
                if group.ambiguous
                else language.ntr("{0} vente observée", "{0} ventes observées", count).format(language.num(count))
            )
            middle = f"{commodity} · {sale.star_system or '?'} · {count_text} · {identity}"
            if sale.target:
                middle += " · " + marked_term("effect", sale.target, lang=context.terms_code)
            tons = sale.tons if group.ambiguous else sum(item.tons for item in group.sales)
            middle += f" · {language.quantity(tons)} t"
            middle += (
                f" · {language.pct(sale.margin, digits=0)} · {language.num(sale.total_sale / max(sale.tons, 1))} cr/t"
            )
            status = _rarity_text(sale, context)
            if details:
                middle = commodity + " · " + reference + " · " + status
                for item in sale.rarity.observations:
                    source = tr("Source : relevé du marché du {0} ({1})").format(
                        item.observed_at, f"{item.snapshot_id} / {item.sha256}"
                    )
                    observation = _receipt_rarity_text(
                        replace(
                            sale,
                            rarity=replace(
                                sale.rarity,
                                value=item.value,
                                observed_at=item.observed_at,
                                relation=item.relation,
                                status=item.status,
                                observations=(),
                                reason=item.reason,
                            ),
                        ),
                        context,
                    )
                    for value in item.conflicting_values:
                        observation += " · " + (
                            tr("Indiqué rare le {0}") if value else tr("Indiqué non rare le {0}")
                        ).format(item.observed_at)
                    middle += "\n" + source + " · " + observation
                middle += (
                    f" · {language.quantity(sale.tons)} t · {language.num(sale.total_sale / max(sale.tons, 1))} cr/t"
                )
                one = MarketSaleGroup((sale,))
                gain = _market_gain(one, language)
                if group.ambiguous:
                    gain += " · " + tr("Ventes ambiguës : total complet non établi")
            else:
                gain = _market_gain(group, language)
            rows.append([reference if details else status, middle, gain])
    if details:
        return rows
    total_groups = len(groups)
    shown_groups = min(total_groups, 4)
    coverage = tr("Groupes résumés : {0} sur {1} ; {2} dans le détail uniquement.").format(
        language.num(shown_groups), language.num(total_groups), language.num(total_groups - shown_groups)
    )
    if not groups:
        empty = (
            tr("Aucune vente correspondant à cette fiche")
            if context.groups
            else tr("Aucune vente observée sur cette période")
        )
        return [[empty, coverage, "-"]]
    # The common pure grouping already deduplicated sale identities. Coverage
    # includes every eligible group, including those shown only in the detail.
    all_sales = tuple(sale for group in groups for sale in group.sales)
    aggregate = MarketSaleGroup(all_sales, any(group.ambiguous for group in groups))
    if aggregate.ambiguous:
        count_text = tr("Ventes ambiguës : total complet non établi")
    else:
        count = len({sale.event_id for sale in all_sales})
        count_text = language.ntr("{0} vente observée", "{0} ventes observées", count).format(language.num(count))
    rows.append(
        [
            coverage,
            count_text
            + " · "
            + tr("La même vente peut figurer dans plusieurs fiches. Ses mérites ne sont comptés qu'une fois."),
            _market_gain(aggregate, language)
            + " · "
            + tr("Ces observations n'établissent pas quelle condition a produit les mérites."),
        ]
    )
    return rows


def _market_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, rich: bool, _context: _MarketContext | None = None
) -> list[list[str]]:
    """Compose native facts, or retain opaque historical observations without proof."""
    context = _context or _market_context(calibration)
    language = context.language
    tr = language.tr
    threshold = rules.verification.high_profit_margin
    ceiling = rules.verification.flood_price_max
    rows: list[list[str]] = []
    if rich:
        rows.append(
            [
                tr("Prix de revente minimal"),
                tr("Revends au moins {0} % au-dessus du prix d’achat moyen.").format(
                    language.significant(threshold * 100)
                ),
                tr("fil « Powerplay 2.0 Activities »"),
            ]
        )
    if _has_native_market_input(calibration):
        return rows + _native_market_rows(rules, context, "sell_high_profit" if rich else "sell_rare_goods")
    sales = [
        s
        for s in ((calibration.market_sales if calibration else None) or [])
        if (s[6] >= threshold) == rich and s[5] / max(s[4], 1) > ceiling and (rich or s[7] > 0)
    ]
    # Historical rows have no independent sale identities. Keep their provenance explicit.
    grouped: dict[tuple[str, str, str], list[int | float]] = {}
    for _day, commodity, system, target, tons, total, margin, merits, _attended in sales:
        seen = grouped.setdefault((commodity, system, target), [0, 0, 0, 0, margin])
        seen[0] += 1
        seen[1] += tons
        seen[2] += total
        seen[3] += merits
        seen[4] = max(seen[4], margin)
    for (commodity, system, target), (count, tons, total, merits, margin) in sorted(
        grouped.items(), key=lambda kv: -kv[1][3]
    )[:5]:
        times = language.ntr("{0} vente observée", "{0} ventes observées", count).format(language.num(count))
        summary = tr("{0} t · {1} cr au total · hausse maximale sur le prix d’achat : {2}").format(
            language.quantity(tons), language.quantity(total), language.pct(margin, digits=1)
        )
        gain = (
            tr("Mérites enregistrés : {0}").format(language.quantity(merits))
            if merits
            else tr("Aucun mérite enregistré")
        )
        if rich:
            rows.append(
                [
                    tr("{0} en {1}, à {2}").format(commodity, _effect(target, lang=language), system),
                    times + " · " + summary,
                    gain,
                ]
            )
        else:
            rows.append(
                [tr("Observations sans preuve de rareté"), f"{commodity} · {system} · {times} · {summary}", gain]
            )
    if not sales:
        rows.append([tr("Ce qu'elle paie"), tr("aucune revente de ce genre dans tes journaux"), "-"])
    elif not rich:
        rows.append(
            [
                tr("Ce que cela dit"),
                tr("Ces observations n'établissent pas quelle condition a produit les mérites."),
                "-",
            ]
        )
    return rows


def _flood_rows(
    rules: GameRules,
    calibration: scoring.Calibration | None,
    *,
    _context: _MarketContext | None = None,
    lang: i18n.Lang | None = None,
) -> list[list[str]]:
    """Show the inclusive sale-price ceiling and compare recorded sales with the applicable baseline."""
    language = lang or (_context.language if _context else i18n.lang("fr"))
    tr = language.tr
    ceiling = rules.verification.flood_price_max
    rows: list[list[str]] = [
        [
            tr("Le plafond de prix"),
            tr("Jusqu’à {0} cr/t à la revente, y compris pour une vente à perte.").format(language.num(ceiling)),
            tr("fil « Powerplay 2.0 Activities »")
            + " · "
            + tr("Une vente à perte a rapporté des mérites dans les relevés de référence."),
        ]
    ]
    law = rules.verification.flood_merits_at_zero
    if law and ceiling > 0:
        rows.append(
            [
                tr("Formule de référence"),
                tr(
                    "En {0}, hors avantage d'escadron, mérites par tonne = {1} × (1 − prix de revente par tonne ÷ {2})."
                ).format(_effect(rules.loops.flood_law_effect), language.significant(law), language.num(ceiling)),
                tr("fichier de règles")
                + " · "
                + tr(
                    "La formule d’origine a été vérifiée sur quatre ventes, à un mérite près après retrait"
                    " de l’avantage d’escadron."
                ),
            ]
        )
    if _has_native_market_input(calibration):
        return rows + _native_market_rows(
            rules, _context or _market_context(calibration, language=language), "flood_markets"
        )
    sales = [s for s in ((calibration.market_sales if calibration else None) or []) if s[5] / max(s[4], 1) <= ceiling]
    grouped: dict[tuple[str, str, str], list[float]] = {}
    derived: dict[tuple[str, str, str], list[float | None]] = {}
    for _day, commodity, system, target, tons, total, _margin, merits, attended in sales:
        seen = grouped.setdefault((commodity, system, target), [0, 0, 0, 0, 0.0])
        seen[0] += 1
        seen[1] += tons
        seen[2] += total
        seen[3] += merits
        # ce que la loi prévoit pour cette vente, à son propre prix (deux ventes d'une marchandise n'ont pas le même)
        if ceiling > 0:
            seen[4] += law * max(0.0, 1.0 - total / max(tons, 1) / ceiling) * tons
        derived.setdefault((commodity, system, target), []).append(attended)
    for key, (count, tons, total, merits, expected) in sorted(grouped.items(), key=lambda kv: -kv[1][3])[:5]:
        commodity, system, target = key
        quantity = language.quantity(int(tons))
        price = language.num(total / max(tons, 1))
        sales_text = tr("{0} t à {1} cr/t").format(quantity, price)
        if count > 1:
            sales_text += " · " + language.ntr("{0} vente observée", "{0} ventes observées", int(count)).format(
                language.quantity(int(count))
            )
        paid = (
            tr("{0} mérite(s), {1} la tonne").format(language.num(merits), language.decimal(merits / max(tons, 1), 2))
            if merits
            else tr("Aucun mérite enregistré")
        )
        attended = derived[key]
        if all(value is not None for value in attended):
            paid += " " + tr("({0} attendus : vulnérabilité, pénalités et avantage d'escadron compris)").format(
                language.num(sum(float(value or 0) for value in attended))
            )
        elif law and target == rules.loops.flood_law_effect and expected:
            paid += " " + tr("(la loi en prévoit {0} hors avantage d'escadron)").format(language.num(expected))
        rows.append(
            [tr("{0} en {1}, à {2}").format(commodity, _effect(target, lang=language), system), sales_text, paid]
        )
    if not sales:
        rows.append([tr("Ce qu'elle paie"), tr("aucune revente sous le plafond dans tes journaux"), "-"])
    return rows


def _high_profit_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, _context: _MarketContext | None = None
) -> list[list[str]]:
    """Vendre à forte marge : un seuil net, et un rendement médiocre une fois franchi."""
    return _market_rows(rules, calibration, rich=True, _context=_context)


def _rare_goods_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, _context: _MarketContext | None = None
) -> list[list[str]]:
    """Show dated rarity evidence and uncertified observations separately."""
    return _market_rows(rules, calibration, rich=False, _context=_context)


def _power_kill_rows(
    rules: GameRules,
    calibration: scoring.Calibration | None,
    names: Mapping[int, str] | None = None,
    *,
    lang: i18n.Lang | None = None,
) -> list[list[str]]:
    """Tuer un agent de puissance : l'unité du système × le poids de son rang, plus le crime en déstabilisation."""
    lang = lang or i18n.lang("fr")
    law = rules.power_kills
    # l'écran Règles se compose à l'affichage : ses termes suivent le réglage, l'autre client en infobulle
    weights = ", ".join(
        f"{marked_term('combat_rank', rank)} {lang.significant(weight)}" for rank, weight in law.rank_weights.items()
    )
    measured_ranks = ", ".join(marked_term("combat_rank", rank) for rank in law.measured_ranks)
    out = [
        [
            lang.tr("Ce qui fait le mérite"),
            lang.tr(
                "Le calcul utilise le rang de combat de la victime. Multiplie l’unité du système par le poids du"
                " rang ({0}). Un Eagle et un Anaconda de même rang rapportent autant, quelle que soit leur prime"
                " en crédits."
            ).format(weights),
            lang.tr(
                "Mesure sur 48 destructions pour les rangs {0}. Les autres rangs suivent la règle, à confirmer."
            ).format(measured_ranks),
        ],
        [
            lang.tr("L'unité change d'un système à l'autre"),
            lang.tr("Dans les systèmes observés, l’unité variait de {0} à {1} en {2} et de {3} à {4} en {5}.").format(
                lang.grouped_decimal(33.6, 1),
                lang.grouped_decimal(51.75, 2),
                _effect("reinforcement"),
                lang.grouped_decimal(37.2, 1),
                lang.grouped_decimal(73.6, 1),
                _effect("undermining"),
            ),
            lang.tr("mesuré (neuf systèmes) : c'est la mesure faite sur place qui compte"),
        ],
        [
            lang.tr("En {0}").format(_effect("undermining", lang=lang)),
            lang.tr(
                "Depuis Law & Disorder, la prévision utilise le rang de l’agent ennemi. "
                "L’ancien supplément pour meurtre appartient aux mesures antérieures à la version 4.5."
            ),
            lang.tr("Comparaison de douze agents de la puissance locale et de six agents d’autres puissances."),
        ],
        [
            lang.tr("Où les trouver"),
            lang.tr("aux signaux d'émissions de puissance, aux convois et aux tirs relevés"),
            lang.tr("mesuré"),
        ],
    ]
    units = (calibration.power_kill_units_by_system if calibration else None) or {}
    # une unité par système et par effet : celle de la sape ne dit rien de l'acquisition du même système (D195)
    for (address, effect), (unit, count) in sorted(units.items(), key=lambda item: -item[1][0]):
        where = (names or {}).get(address, str(address))
        out.append(
            [
                lang.tr("Unité à {0} ({1})").format(where, _effect(effect, lang=lang))
                if effect
                else lang.tr("Unité à {0}").format(where),
                lang.tr("{0} mérites par poids de rang").format(lang.significant(unit)),
                lang.ntr(
                    "mesure sur {0} destruction au rang connu", "médiane de tes {0} destructions au rang connu", count
                ).format(lang.quantity(count)),
            ]
        )
    measured = (calibration.power_kill_merits if calibration else None) or {}
    for target, (merits, count) in sorted(measured.items()):
        out.append(
            [
                lang.tr("Ce que paie une destruction en {0}").format(_effect(target, lang=lang)),
                lang.tr("{0} mérites").format(lang.significant(merits))
                + (lang.tr(", crime compris") if target == "undermining" else ""),
                lang.ntr("mesure sur {0} destruction", "médiane de tes {0} destructions", count).format(
                    lang.quantity(count)
                ),
            ]
        )
    if calibration and calibration.power_kill_weight:
        weight, count = calibration.power_kill_weight
        out.append(
            [
                lang.tr("Rang de combat de tes adversaires"),
                lang.tr("poids de rang moyen {0}").format(lang.significant(weight)),
                lang.ntr(
                    "{0} destruction au rang connu sert à estimer le gain là où tu n’as pas encore chassé.",
                    "{0} destructions au rang connu servent à estimer le gain là où tu n’as pas encore chassé.",
                    count,
                ).format(lang.quantity(count)),
            ]
        )
    out.append(
        [
            lang.tr("Ce qu'Emerit en fait"),
            lang.tr(
                "Emerit lit la puissance et le rang de la victime à son dernier scan complet. Un agent de la puissance"
                " qui contrôle le système compte comme une destruction d’agent, même si le scan suivant précède"
                " le versement."
                " En {0}, un gain hors de la plage attendue est attribué au scan payé dans la même seconde."
                " Depuis la version 4.5, un gain de mérites isolé reste sans attribution à une destruction."
                " Le rapprochement par rang seul concerne les anciens journaux."
            ).format(_effect("reinforcement", lang=lang)),
            (
                lang.tr(
                    "Vingt-quatre destructions sans événement de combat explicite ont pu être rapprochées d’un"
                    " gain de mérites dans les journaux."
                )
            ),
        ]
    )
    return out


def _crime_rows(
    rules: GameRules, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Le meurtre : un crime paie la même chose quelle que soit la victime, un peu plus d'une demi-unité."""
    lang = lang or i18n.lang("fr")
    return [
        [
            lang.tr("Ce qui paie"),
            lang.tr(
                "Avant la version 4.5, les meurtres observés entraînaient une prime de 5 000 cr. "
                "La sanction actuelle dépend de la juridiction."
            ),
            lang.tr("mesuré (46 meurtres, 25 septembre 2026)"),
        ],
        [
            lang.tr("La victime ne compte pas"),
            (
                lang.tr(
                    "Dans un même système, les meurtres observés de policiers, de civils et d’agents de"
                    " différentes puissances rapportaient le même nombre de mérites pour le crime."
                )
            ),
            lang.tr("mesuré"),
        ],
        [
            lang.tr("Ce qu'il vaut"),
            lang.tr("Avant la version 4.5, la part mesurée du crime valait {0} unité.").format(
                lang.significant(rules.power_kills.crime_share)
            )
            + " "
            + lang.tr("Le gain observé suit l’unité locale dans les trois systèmes comparés."),
            lang.tr("mesuré (trois systèmes)"),
        ],
        [
            lang.tr("Un agent de la puissance du système"),
            lang.tr("Avant la version 4.5, les mesures associaient le rang et le gain du crime (voir « {0} »).").format(
                _activity_name("power_kills")
            ),
            lang.tr("mesuré (28 agents)"),
        ],
        [
            lang.tr("Seulement en {0}").format(_effect("undermining", lang=lang)),
            lang.tr("Trois meurtres observés en {0} n’ont rapporté aucun mérite.").format(_effect("acquisition")),
            lang.tr("mesuré, conforme au catalogue"),
        ],
    ]


def _measured_routes(measures: power_loops.LoopMeasures | None, *, lang: i18n.Lang | None = None) -> list[list[str]]:
    """Describe measured routes and the travel inputs available for an unmeasured one."""
    if measures is None:
        return []
    lang = lang or i18n.lang("fr")
    rows = [
        [
            lang.tr("Ta boucle mesurée"),
            text,
            lang.tr("Amarrages au chargement, à la livraison ou à la revente, puis au retour."),
        ]
        for text in power_loops.route_summaries(measures, lang=lang)[:3]
    ]
    rows.extend(
        [
            lang.tr("Ton aller mesuré"),
            text,
            lang.tr(
                "De ta dernière collecte ou de ton dernier achat au départ jusqu’à l’amarrage à destination."
                " Retour estimé. Confiance B."
            ),
        ]
        for text in power_loops.trip_summaries(measures, lang=lang)[:3]
    )
    if measures.jump_seconds and measures.stop_seconds and measures.jump_ranges:
        reaches = ", ".join(
            lang.tr("{0} à {1} AL").format(measures.ship_name(ship), lang.decimal(reach, 1))
            for ship, reach in sorted(measures.jump_ranges.items(), key=lambda item: (-item[1], item[0]))
        )
        rows.append(
            [
                lang.tr("Une boucle jamais faite"),
                lang.tr(
                    "Deux trajets et deux escales. Pour chaque trajet, divise la distance par la portée en charge et"
                    " arrondis au saut supérieur. Compte {0} s par saut et {1} par escale."
                ).format(
                    lang.decimal(measures.jump_seconds[0], 1),
                    power_loops._summary_minutes(measures.stop_seconds[0], lang),
                ),
                lang.tr("Boucles mesurées : {0}. Plus long saut en charge par vaisseau : {1}. Confiance C.").format(
                    lang.num(measures.stop_seconds[1]), reaches
                ),
            ]
        )
    return rows


def _loop_carrier_rule(
    rules: GameRules, activity: Activity | None, lang: i18n.Lang, terms_code: str | None = None
) -> str:
    """Explain the controlling carrier only for an affected undermining activity."""
    if (
        not (activity and "undermining" in activity.targets and rules.exclude_stronghold_carrier)
        or activity.works_with_stronghold_carrier
    ):
        return ""
    return lang.tr(
        "En {1}, la présence d’un {0} de la puissance qui contrôle le système empêche ce trajet"
        " de rapporter des mérites."
    ).format(marked_term("item", "stronghold_carrier", terms_code), marked_term("effect", "undermining", terms_code))


def _transport_loop_rows(
    rules: GameRules,
    settings: Settings,
    calibration: scoring.Calibration | None,
    *,
    lang: i18n.Lang | None = None,
    terms_code: str | None = None,
) -> list[list[str]]:
    """Explain the transport estimate with the quota window, cargo and access rules used by the scorer."""
    lang = lang or i18n.lang("fr")
    tr = lang.tr
    loop = rules.loops
    measures = calibration.loops if calibration else None
    values = []
    for effect in loop.origins:
        value = lang.grouped_decimal(loop.unit_merits * (1.0 + rules.bonus(settings.power, effect)), 2)
        detail = tr("{0} en {1}").format(value, marked_term("effect", effect, terms_code))
        if effect == "reinforcement":
            detail += " " + tr(
                "(avant résistance et sur-renforcement du système, de −20 % à +30 % dans les observations)"
            )
        values.append(detail)
    tiers = ", ".join(
        tr("{0} au rang {1}").format(lang.quantity(units), lang.quantity(rank)) for rank, units in loop.quota_tiers
    )
    unit_source = (
        lang.supplied("rules.loops.transport.unit_source", loop.unit_source)
        if loop.unit_source
        else tr("fichier de règles")
    )
    quota_source = (
        lang.supplied("rules.loops.transport.quota.source", loop.quota_source)
        if loop.quota_source
        else tr("fichier de règles")
    )
    rows = [
        [
            tr("Ce que paie une unité"),
            tr("{0} mérites par unité avant le bonus de l’effet. Avec le bonus : {1}.").format(
                lang.significant(loop.unit_merits), ", ".join(values)
            )
            + " "
            + tr(
                "Le score privilégie tes livraisons dans le système, puis celles du même effet. Il applique les"
                " pénalités locales à un taux provenant d’ailleurs."
            ),
            unit_source,
        ],
        [
            tr("Le quota selon le rang"),
            tr(
                "{0}. À partir de chaque palier, ajoute {1} unités tous les {2} rangs, dans la limite du palier"
                " suivant. La fenêtre glissante dure {3} min. Une montée de rang débloque un lot supplémentaire."
            ).format(
                tiers,
                lang.quantity(loop.quota_step_units),
                lang.quantity(loop.quota_step_ranks),
                lang.significant(loop.quota_window_minutes),
            ),
            quota_source,
        ],
    ]
    rank = measures.rank if measures else None
    with rank_prose.structured():
        quota = power_loops.quota_factor(measures, rules) if measures else None
    if quota is not None:
        quota_text = rank_prose.render(quota.text, rank_prose.RankProseContext(lang, terms_code or terms.current()))
        if loop.quota_window_minutes > 0:
            quota_text += " · " + tr("Plafond moyen : {0} unités/h").format(
                lang.grouped_decimal(quota.value * 60 / loop.quota_window_minutes, 1)
            )
        label = tr("Quota à ton rang ({0})").format(lang.num(rank)) if rank is not None else tr("Quota mesuré")
        if quota.grade == "A":
            source = (
                tr("Tes collectes et ton rang dans les journaux")
                if rank is not None
                else tr("Tes collectes dans les journaux")
            )
        else:
            source = quota_source
        rows.append([label, quota_text, source])
    else:
        rows.append(
            [
                tr("Quota à ton rang"),
                tr("Les collectes et le rang connus ne permettent pas de chiffrer ton quota."),
                "-",
            ]
        )
    excluded = sum(value.excluded for value in (measures.deliveries.values() if measures else ()))
    if excluded:
        rows.append(
            [
                tr("Livraisons écartées"),
                tr(
                    "Livraisons dont le gain s’écarte des autres mesures du système : {0}. Tolérance : {1}"
                    " mérite. Une prime d’assignation simultanée peut expliquer l’écart."
                ).format(lang.num(excluded), lang.significant(loop.rounding_merits)),
                tr("tes livraisons"),
            ]
        )
    origins = []
    for effect, states in loop.origins.items():
        origin = tr("{0} : {1}").format(
            marked_term("effect", effect, terms_code),
            tr(" ou ").join(marked_term("pp_state", state, terms_code) for state in states) or tr("aucun état"),
        )
        if effect == "reinforcement":
            origin += " " + tr("(autre système que la cible)")
        if effect == "acquisition":
            origin += " " + tr("(système d’appui à portée)")
        origins.append(origin)
    if not loop.from_headquarters:
        origins.append(tr("Le siège de ta puissance est exclu."))
    rows.append(
        [
            tr("D'où partent les marchandises"),
            tr("Systèmes de ta puissance admissibles selon l’effet.")
            + " "
            + ". ".join(origins)
            + " "
            + tr("Le calcul utilise les trajets mesurés ou estimés parmi les départs compatibles avec le vaisseau."),
            tr("fil « Powerplay 2.0 Activities »"),
        ]
    )
    rows.extend(_measured_routes(measures, lang=lang))
    rows.append(
        [
            tr("Ce qu'Emerit en fait"),
            tr(
                "Mérites/h = unités livrées par heure × mérites par unité. Le débit horaire est limité à la fois"
                " par la soute et les trajets, et par le quota × 60 ÷ {0} min. Le lot ponctuel de montée de rang"
                " est exclu de ce débit horaire."
            ).format(lang.significant(loop.quota_window_minutes)),
            tr("La confiance tient compte du gain par unité, du trajet et du quota lorsqu’il limite le débit."),
        ]
    )
    restrictions = []
    activity = rules.activities.get(power_loops.TRANSPORT)
    carrier_rule = _loop_carrier_rule(rules, activity, lang, terms_code)
    if carrier_rule:
        restrictions.append(carrier_rule)
    if activity and "acquisition" in activity.targets:
        reach = tr(" ou ").join(
            tr("{0} à {1} AL").format(marked_term("pp_state", state, terms_code), lang.significant(distance))
            for state, distance in rules.mining_rules.acquisition_range_ly.items()
            if state in loop.origins.get("acquisition", ())
        )
        if reach:
            restrictions.append(
                tr("En {0}, il faut un système d’appui de ta puissance ({1}).").format(
                    marked_term("effect", "acquisition", terms_code), reach
                )
            )
        else:
            restrictions.append(
                tr("En {0}, aucun état d’appui assorti d’une portée n’est configuré.").format(
                    marked_term("effect", "acquisition", terms_code)
                )
            )
    if restrictions:
        rows.append(
            [
                tr("Ce qui annule ici"),
                " ".join(restrictions),
                tr("Catalogue des activités et portées du fichier de règles"),
            ]
        )
    return rows


def _flood_loop_rows(
    rules: GameRules, settings: Settings, calibration: scoring.Calibration | None, *, lang: i18n.Lang | None = None
) -> list[list[str]]:
    """Explain the measured payout and the factors used to compare actual purchase and sale routes."""
    lang = lang or i18n.lang("fr")
    tr = lang.tr
    loop = rules.loops
    measures = calibration.loops if calibration else None
    ceiling = rules.verification.flood_price_max
    rows: list[list[str]] = []
    for effect, value in sorted((measures.flood_by_effect if measures else {}).items()):
        law = tr("{0} × (1 − prix de revente par tonne ÷ {1}) en {2}").format(
            lang.significant(value.at_zero), lang.num(ceiling), _effect(effect)
        )
        with rank_prose.structured():
            pooled = power_loops._pooled_text(value.systems, value.assumed, "revente(s)", value.left)
        law += rank_prose.render(pooled, rank_prose.RankProseContext(lang, terms.current()))
        if effect == "undermining":
            law += ". " + tr("Le score multiplie ce taux par {0} si la puissance ciblée est vulnérable.").format(
                lang.significant(rules.vulnerability_multiplier)
            )
        rows.append(
            [
                tr("Ta loi"),
                law,
                tr("Reventes rémunérées : {0} · {1} t").format(lang.num(value.sales), lang.quantity(value.tons)),
            ]
        )
    rows.extend(
        [
            [
                tr("La loi du fichier, ailleurs"),
                tr(
                    "Le taux de référence a été mesuré contre {0} en {1}, sans éthos ni pénalité. Le score tient"
                    " compte de l’effet, de la vulnérabilité de la cible, de l’éthos de ta puissance, des"
                    " pénalités du système et de ton avantage d’escadron."
                ).format(loop.flood_law_power, _effect(loop.flood_law_effect)),
                tr("fichier de règles"),
            ],
            [
                tr("Ce qu'Emerit en fait"),
                tr(
                    "Emerit compare tes trajets mesurés et les systèmes proches de ta puissance. Les mérites/h"
                    " dépendent des tonnes que tu peux charger, du prix de revente à destination et de la durée"
                    " de la boucle. Le coût d’achat est affiché séparément."
                ),
                tr("calcul d'Emerit"),
            ],
            [
                _activity_name(power_loops.COMBINED),
                tr(
                    "Si les deux activités sont cochées, la boucle combinée charge les marchandises Powerplay"
                    " dans la limite du quota et complète la soute avec les biens disponibles au même départ."
                ),
                tr(
                    "Une boucle complète appariée confirme le cumul des gains de livraison et de revente. Sa"
                    " durée inclut les deux activités."
                ),
            ],
        ]
    )
    rows.extend(_measured_routes(measures, lang=lang))
    activity = rules.activities.get(power_loops.FLOOD)
    if activity:
        restrictions = []
        carrier_rule = _loop_carrier_rule(rules, activity, lang)
        if carrier_rule:
            restrictions.append(carrier_rule)
        if activity.acquisition_conflict_only:
            restrictions.append(
                tr("En {0}, le système doit être en conflit d’acquisition Powerplay.").format(_effect("acquisition"))
            )
        if restrictions:
            rows.append([tr("Ce qui annule ici"), " ".join(restrictions), tr("catalogue")])
    return rows


# les boucles de puissance : ce que le score en fait, lu sur tes collectes, tes livraisons, tes reventes et tes boucles
ACTIVITY_ROWS = {
    "bounty_hunting": _bounty_rows,
    "sell_mined_resources": _mining_rows,
    "aid_humanitarian_missions": _mission_rows,
    "cartography": _exploration_rows,
    "exobiology": _exobiology_rows,
    "holoscreen_hacking": _holoscreen_rows,
    "sell_high_profit": _high_profit_rows,
    "sell_rare_goods": _rare_goods_rows,
    "flood_markets": _flood_rows,
    "power_kills": _power_kill_rows,
    "commit_crimes": _crime_rows,
}


def _activity_section(
    activity: Activity,
    rules: GameRules,
    settings: Settings,
    calibration: scoring.Calibration | None,
    names: Mapping[int, str] | None,
    *,
    lang: i18n.Lang | None = None,
    _market: _MarketContext | None = None,
    activity_links: bool = False,
) -> Section:
    """Compose one canonical activity section, with a complete local language opt-in."""
    catalogue_language = lang if activity_links else None
    if catalogue_language is None and activity.key != "reboot_missions":
        lang = None
    translate = lang.tr if lang is not None else lambda value: value
    section = Section(terms.term("activity", activity.key))
    if activity.detail:
        if catalogue_language is not None:
            section.p(catalogue_language.supplied(f"rules.activity.{activity.key}.detail", activity.detail))
        else:
            section.p(activity.detail if lang is None else lang.tr(activity.detail))

    rows: list[list[str]] = [
        [
            translate(i18n.N_("Où elle paie")),
            _targets(activity, lang=lang),
            translate(i18n.N_("fil « Powerplay 2.0 Activities »")),
        ]
    ]
    if activity.note:
        note = (
            catalogue_language.supplied(f"rules.activity.{activity.key}.note", activity.note)
            if catalogue_language is not None
            else activity.note
        )
        rows.append([translate(i18n.N_("Conditions de lieu")), note, translate(i18n.N_("même source"))])
    rows.append(
        [
            translate(i18n.N_("Ce qu'il faut sur place")),
            _needs_text(activity, lang) or translate(i18n.N_("rien de particulier")),
            translate(i18n.N_("ce qu'Emerit sait voir dans un système")),
        ]
    )
    rows.append(
        [
            translate(i18n.N_("Éthos de ta puissance")),
            _ethos_line(activity, rules, settings.power, lang=lang),
            translate(i18n.N_("liste communautaire")),
        ]
    )
    vulnerable = _vulnerable_powers(activity, rules)
    if vulnerable:
        if lang is None:
            suffix = f" (×{rules.vulnerability_multiplier:g}".replace(".", ",") + f" en {_effect('undermining')})"
            source = i18n.N_(
                "Liste communautaire. L’effet sur les ventes de minerai a été mesuré contre Zemina Torval."
            )
        else:
            number = f"{rules.vulnerability_multiplier:g}"
            if lang.code == "fr":
                number = number.replace(".", ",")
            suffix = lang.tr(" (×{0} en {1})").format(number, _effect("undermining"))
            source = lang.tr("liste du fichier de règles")
        rows.append(
            [
                translate(i18n.N_("Puissances vulnérables")),
                ", ".join(vulnerable) + suffix,
                source,
            ]
        )
    legality = translate(LEGALITY[activity.legality]) if activity.legality in LEGALITY else activity.legality
    passive = translate(PASSIVE[activity.passive]) if activity.passive in PASSIVE else activity.passive
    rows.append(
        [
            translate(i18n.N_("Comment elle se mène")),
            translate(i18n.N_("{0}, {1}, à pied") if activity.odyssey else i18n.N_("{0}, {1}")).format(
                legality, passive
            ),
            translate(i18n.N_("fiche SOTL")),
        ]
    )
    builder = ACTIVITY_ROWS.get(activity.key)
    if activity.key == "power_kills":
        rows.extend(_power_kill_rows(rules, calibration, names, lang=lang))  # il nomme les systèmes mesurés
    elif activity.key == "flood_markets":
        rows.extend(_flood_rows(rules, calibration, _context=_market, lang=lang))
    elif activity.key in {"sell_rare_goods", "sell_high_profit"}:
        rows.extend(builder(rules, calibration, _context=_market))
    elif builder is not None:
        rows.extend(builder(rules, calibration, lang=lang))
    if activity.key == power_loops.TRANSPORT:
        rows.extend(
            _transport_loop_rows(
                rules,
                settings,
                calibration,
                lang=catalogue_language,
                terms_code=_market.terms_code if _market else None,
            )
        )
    elif activity.key == power_loops.FLOOD:
        rows.extend(_flood_loop_rows(rules, settings, calibration, lang=lang))
    kind = HANDIN_OF_ACTIVITY.get(activity.key)
    if kind:
        measured = _handin_rows(kind, calibration, names, lang=lang)
        rows.extend(
            measured
            or [[translate(i18n.N_("Ce qu'elle paie")), translate(i18n.N_("pas encore mesurée chez toi")), "-"]]
        )
    elif builder is None:
        rows.append(
            ["Ce qu'elle paie", "pas encore mesurée chez toi", "aucune de tes remises ne la porte"]
            if lang is None
            else [lang.tr("Ce qu'elle paie"), lang.tr("aucun rendement chiffré présenté ici"), "-"]
        )
    columns = tuple(
        translate(word) for word in (i18n.N_("Règle"), i18n.N_("Ce qu'elle dit"), i18n.N_("D'où elle vient"))
    )
    anchors = {(0, 1): payment_anchor(activity.key)} if activity_links else {}
    section.table(Table(columns, rows, cell_anchors=anchors))
    if (
        _market is not None
        and _market.groups
        and activity.key in {"sell_rare_goods", "sell_high_profit", "flood_markets"}
    ):
        # Existing document blocks make every source and sale consultable, beyond
        # the four summary groups. No navigation or database read is invented.
        section.table(
            Table(
                (
                    _market.language.tr("Vente"),
                    _market.language.tr("Observations et sources"),
                    _market.language.tr("Mérites"),
                ),
                _native_market_rows(rules, _market, activity.key, details=True),
            )
        )
    return section


def _range_text(
    ranges: Mapping[str, tuple[float, float, float, int]] | None, key: str, *, lang: i18n.Lang | None = None
) -> str:
    """Format the same range branches from the last Destinations table."""
    found = (ranges or {}).get(key)
    if not found:
        return "-"
    low, mid, high, count = found
    if count < 2 or round(low) == round(high):
        return (
            f"{scoring.fmt_merits(mid)} ({scoring.fmt_merits(count)} système(s))"
            if lang is None
            else lang.tr("{0} ({1})").format(
                lang.num(mid), lang.ntr("{0} système", "{0} systèmes", count).format(lang.num(count))
            )
        )
    return (
        f"{scoring.fmt_merits(low)} à {scoring.fmt_merits(high)} ; médiane {scoring.fmt_merits(mid)}"
        if lang is None
        else lang.tr("{0} ; médiane {1}").format(
            lang.pgettext("rules-yields-range", "{0} à {1}").format(lang.num(low), lang.num(high)), lang.num(mid)
        )
    )


def _yield_section(
    rules: GameRules,
    ranges: Mapping[str, tuple[float, float, float, int]] | None,
    *,
    lang: i18n.Lang | None = None,
) -> Section | None:
    """Present the same last-table estimates, preserving the default legacy text."""
    if not ranges:
        return None
    if lang is None:
        section = Section("Ce que chaque activité rapporte, sur ta table")
        section.p(
            "Fourchette des estimations de la dernière table des destinations, système par système, systèmes écartés"
            " mis de côté. Une fourchette large veut dire que le lieu décide ; une fourchette plate,"
            " que l'activité vaut partout pareil faute d'avoir été mesurée ailleurs."
        )
        headers = ("Activité", "Médiane", "De … à …", "Sur combien de systèmes")
    else:
        section = Section(lang.tr("Ce que chaque activité rapporte, sur ta table"))
        section.p(
            lang.tr(
                "Fourchette des estimations de la dernière table de l’écran Destinations, système par système, hors"
                " systèmes écartés. Une fourchette large indique des estimations différentes selon les lieux ; une"
                " fourchette plate indique des estimations identiques dans cette table."
            )
        )
        headers = (
            lang.tr("Activité"),
            lang.tr("Médiane"),
            lang.tr("De … à …"),
            lang.tr("Sur combien de systèmes"),
        )
    rows = []
    for key, (low, mid, high, count) in sorted(ranges.items(), key=lambda item: -item[1][1]):
        if lang is None:
            cells = (
                scoring.fmt_merits(mid) + " mérites/h",
                f"{scoring.fmt_merits(low)} à {scoring.fmt_merits(high)}",
                f"{scoring.fmt_merits(count)} système(s) évalué(s)",
            )
        else:
            cells = (
                lang.ntr("{0} mérite/h", "{0} mérites/h", int(round(mid))).format(lang.num(mid)),
                lang.pgettext("rules-yields-range", "{0} à {1}").format(lang.num(low), lang.num(high)),
                lang.ntr("{0} système évalué", "{0} systèmes évalués", count).format(lang.num(count)),
            )
        rows.append([_activity_name(key), *cells])
    section.table(Table(headers, rows))
    if lang is None:
        section.note(
            "Ces chiffres sortent de tes mesures : le nombre de systèmes dit sur combien de lieux l'activité a pu"
            " être chiffrée, pas combien valent le détour."
        )
    else:
        section.note(
            lang.tr(
                "Ces chiffres sont les estimations de la dernière table de l’écran Destinations : le nombre de"
                " systèmes dit sur combien de lieux l’activité a pu être chiffrée, pas combien valent le détour."
            )
        )
    return section


def _catalogue_section(
    rules: GameRules,
    power: str | None,
    calibration: scoring.Calibration | None,
    ranges: Mapping[str, tuple[float, float, float, int]] | None,
    *,
    navigation: bool = False,
    lang: i18n.Lang | None = None,
) -> Section:
    """Compose the complete catalogue once, keeping the legacy presentation exact."""
    title = "Ce qui rapporte des mérites, et où"
    if lang is not None:
        title = lang.tr("Ce qui rapporte des mérites, et où")
    catalogue = Section(title, key="rules-catalogue" if navigation else "")
    if lang is None:
        catalogue.p(
            "Une activité ne paie que dans le type de cible indiqué. Emerit ne chiffre que celles dont il sait mesurer"
            " le rendement chez toi ; les autres sont là pour que le choix se fasse en connaissance de cause."
        )
        headers = (
            "Activité",
            "Où elle paie",
            "Ce qu'il faut sur place",
            "Ton éthos",
            "Mérites/h sur ta table",
            "Ce que tes journaux en disent",
        )
    else:
        catalogue.p(
            lang.tr(
                "Une activité ne rapporte des mérites que dans les types de cible indiqués. Les rendements affichés"
                " proviennent de la dernière table de l’écran Destinations ; les valeurs de référence peuvent venir de"
                " tes mesures ou du fichier de règles. Les activités sans rendement chiffré restent présentées pour"
                " t’aider à choisir."
            )
        )
        headers = (
            lang.tr("Activité"),
            lang.tr("Où elle paie"),
            lang.tr("Ce qu'il faut sur place"),
            lang.tr("Éthos de ta puissance"),
            lang.tr("Mérites/h sur ta table"),
            lang.tr("Mesures et valeurs du fichier de règles"),
        )
    rows = [
        [
            _activity_name(activity.key),
            _targets(activity, lang=lang),
            _needs_text(activity, lang) or ("rien de particulier" if lang is None else lang.tr("rien de particulier")),
            _ethos(activity, rules, power, lang=lang),
            _range_text(ranges, activity.key, lang=lang),
            _measured(activity, calibration, lang=lang),
        ]
        for activity in rules.activities.values()
    ]
    scored = {index for index, activity in enumerate(rules.activities.values()) if activity.key in SCORED}
    catalogue.table(Table(headers, rows, highlight=frozenset(scored)))
    note = (
        "Les lignes en évidence sont celles qui entrent dans le score aujourd'hui. Les conditions de lieu (d'où"
        " part la marchandise, où se rend la donnée) sont dans docs/activities.md."
    )
    catalogue.note(
        note
        if lang is None
        else lang.tr(
            "Les lignes en évidence sont celles qui entrent dans le score aujourd'hui. Les conditions de lieu (d'où"
            " part la marchandise, où se rend la donnée) sont dans docs/activities.md."
        )
    )
    return catalogue


def _focus_rule(rules: GameRules, *, lang: i18n.Lang | None = None) -> str:
    """Describe the configured focus day and its confirmation without reading a clock."""
    if lang is not None:
        if rules.focus.change_hour_confirmed:
            return lang.tr(
                "oui, les jours cochés ou confirmés (jour du jeu depuis {0} UTC) ; hors des points de"
                " déstabilisation ; les compteurs proposent les jours qu'ils montrent"
            ).format(rules.focus.change_clock)
        return lang.tr(
            "oui, les jours cochés ou confirmés (jour du jeu depuis {0} UTC, heure à confirmer) ; hors des points"
            " de déstabilisation ; les compteurs proposent les jours qu'ils montrent"
        ).format(rules.focus.change_clock)
    hour = f"{rules.focus.change_clock} UTC"  # heures et minutes, comme `FocusRules.day` l'applique
    tail = "" if rules.focus.change_hour_confirmed else ", heure à confirmer"
    return (
        f"oui, les jours cochés ou confirmés (jour du jeu depuis {hour}{tail}) ; hors des points de déstabilisation ;"
        " les"
        " compteurs proposent les jours qu'ils montrent"
    )


def _penalty_name(kind: str, *, lang: i18n.Lang | None = None) -> str:
    """Keep the client's penalty name and abbreviation; preserve legacy initial casing."""
    name = terms.term("penalty_name", kind)
    if lang is not None:
        return f"{name} ({terms.term('penalty_name', kind, short=True)})"
    return f"{name[:1].upper()}{name[1:]} ({terms.term('penalty_name', kind, short=True)})"


def _lowest(rules: GameRules, kind: str, *, lang: i18n.Lang | None = None) -> str:
    """Show the minimum configured multiplier, keeping an absent table unquantified."""
    table = rules.score.penalties.get(kind) or {}
    if not table:
        return "non chiffrée" if lang is None else lang.pgettext("rules-modifiers-minimum", "non chiffrée")
    if lang is not None:
        number = f"{min(table.values()):g}"
        if lang.code == "fr":
            number = number.replace(".", ",")
        return lang.tr("jusqu'à ×{0}").format(number)
    return f"jusqu'à ×{min(table.values()):g}".replace(".", ",")


def _carrier_proof(rules: GameRules, *, lang: i18n.Lang | None = None) -> str:
    """List the canonical carrier exceptions without translating their opaque power names."""
    names = [
        marked_term("activity", activity.key, inline=True)
        + (
            (
                f" (contre {', '.join(activity.undermining_against)} seulement)"
                if lang is None
                else lang.tr(" (contre {0} seulement)").format(", ".join(activity.undermining_against))
            )
            if "undermining" not in activity.targets and activity.undermining_against
            else ""
        )
        for activity in rules.carrier_proof_activities()
    ]
    if not names:
        return "rien" if lang is None else lang.tr("rien")
    if lang is not None:
        return lang.tr("{0} et {1}").format(", ".join(names[:-1]), names[-1]) if len(names) > 1 else names[0]
    return ", ".join(names[:-1]) + " et " + names[-1] if len(names) > 1 else names[0]


def _modifiers_section(
    rules: GameRules,
    power: str | None,
    *,
    navigation: bool = False,
    lang: i18n.Lang | None = None,
) -> Section:
    """Present the same ordered modifiers with optional captured interface language."""
    translate = lang.tr if lang is not None else lambda value: value

    def power_bonus(effect: str) -> str:
        bonus = rules.bonus(power, effect)
        return f"{bonus:+.0%}" if lang is None else lang.pct(bonus, digits=0, signed=True)

    def coefficient(value: float) -> str:
        number = f"{value:g}"
        return number.replace(".", ",") if lang is None or lang.code == "fr" else number

    focus = focus_name(power, mark=True) if lang is None else focus_name(power, translate=lang.tr, mark=True)
    modifiers = Section(
        translate(i18n.N_("Ce qui multiplie les mérites d'une action")), key="rules-modifiers" if navigation else ""
    )
    # SSP et BFP ne pèsent que dans les effets du fichier de règles (la sape) : la colonne « Où » les suit
    penalty_where = ", ".join(_effect(e, lang=lang) for e in rules.score.penalties_effects) or translate(
        i18n.N_("nulle part")
    )
    # les autres lignes aussi : la colonne nomme l'effet par son terme, l'autre client en infobulle
    sape, renfort = _effect("undermining", lang=lang), _effect("reinforcement", lang=lang)
    modifiers.table(
        Table(
            (
                translate(i18n.N_("Modificateur")),
                translate(i18n.N_("Où")),
                translate(i18n.N_("Valeur")),
                translate(i18n.N_("Emerit le compte ?")),
            ),
            [
                [
                    translate(i18n.N_("Éthos de ta puissance")),
                    "partout" if lang is None else lang.tr("selon l’activité et l’effet"),
                    f"×{coefficient(rules.ethos_multiplier)}",
                    translate(i18n.N_("oui")),
                ],
                [
                    translate(i18n.N_("Vulnérabilité de la puissance visée")),
                    sape,
                    f"×{coefficient(rules.vulnerability_multiplier)}",
                    translate(i18n.N_("oui, activité par activité")),
                ],
                [
                    translate(i18n.N_("Bonus général de déstabilisation")),
                    sape,
                    power_bonus("undermining"),
                    translate(i18n.N_("oui")),
                ],
                [
                    translate(i18n.N_("Bonus de la {0} ({1})")).format(
                        focus, _effect("focused_undermining", lang=lang)
                    ),
                    sape,
                    power_bonus("focused_undermining"),
                    _focus_rule(rules, lang=lang),
                ],
                [
                    translate(i18n.N_("Malus général de renforcement")),
                    renfort,
                    power_bonus("reinforcement"),
                    "oui, jamais mesuré" if lang is None else lang.tr("oui, valeur du fichier de règles"),
                ],
                [
                    _penalty_name("ssp", lang=lang),
                    penalty_where,
                    _lowest(rules, "ssp", lang=lang),
                    translate(i18n.N_("oui, sur le minage et les primes non mesurées ; sans objet ailleurs")),
                ],
                [
                    _penalty_name("bfp", lang=lang),
                    penalty_where,
                    _lowest(rules, "bfp", lang=lang),
                    translate(i18n.N_("oui, sur le minage et les primes non mesurées ; sans objet ailleurs")),
                ],
                [
                    translate(i18n.N_("Rang du système ({0}, {1})")).format(
                        marked_term("pp_state", "Fortified"), marked_term("pp_state", "Stronghold")
                    ),
                    sape,
                    translate(i18n.N_("~−30 %, non documenté")),
                    translate(i18n.N_("non")),
                ],
                [
                    translate(i18n.N_("Résistance après une déstabilisation récente")),
                    renfort,
                    translate(i18n.N_("−20 % à +30 %")),
                    "non, mais vues ensemble" if lang is None else lang.tr("non, effets non isolés"),
                ],
                [
                    translate(i18n.N_("Défense d'urgence")),
                    renfort,
                    translate(i18n.N_("+35 %")),
                    "non, mais vues ensemble" if lang is None else lang.tr("non, effets non isolés"),
                ],
                [
                    translate(i18n.N_("Sur-renforcement")),
                    renfort,
                    translate(i18n.N_("−20 %")),
                    "non, mais vues ensemble" if lang is None else lang.tr("non, effets non isolés"),
                ],
                [
                    marked_term("item", "stronghold_carrier"),
                    sape,
                    "−100 % sauf " + _carrier_proof(rules)
                    if lang is None
                    else lang.tr("−100 % sauf {0}").format(_carrier_proof(rules, lang=lang)),
                    translate(
                        i18n.N_("oui, activité par activité (celui de ta puissance ne gêne pas ton renforcement)")
                    ),
                ],
                [
                    translate(i18n.N_("Avantages d'escadron")),
                    translate(
                        i18n.N_(
                            "principal partout, de faction dans ses systèmes (fragments là où l'on extrait,"
                            " mérites là où on les gagne)"
                        )
                    ),
                    translate(i18n.N_("+20 % fragments, +10 % mérites")),
                    translate(i18n.N_("oui, si déclarés, période par période")),
                ],
            ],
        )
    )
    modifiers.note(
        translate(
            i18n.N_(
                "Les effets marqués « non » restent à mesurer séparément. Les pénalités SSP et BFP ont été"
                " mesurées sur des ventes de minerai et des dons de crédits en {0}. Emerit les applique au"
                " minage et aux primes calculées au taux du fichier de règles, selon les effets définis dans"
                " ce fichier. Les gains mesurés par action incluent déjà les conditions du lieu. Dans un"
                " système attaqué, les remises cartographiques et biologiques ont rapporté environ {1} fois"
                " leur taux ordinaire. Cette comparaison ne distingue pas les trois modificateurs de {2}."
            )
        ).format(_effect("undermining"), (lang or i18n.lang("fr")).grouped_decimal(1.72, 2), _effect("reinforcement"))
    )
    return modifiers


def activity_section_key(activity: str) -> str:
    return "rules-activity-" + activity.encode("utf-8").hex()


def payment_anchor(activity: str) -> str:
    return activity_section_key(activity) + "-payment"


SITUATION_TITLES = {
    "acquisition": i18n.N_("Acquérir un système inoccupé"),
    "reinforcement": i18n.N_("Renforcer un système de ta puissance"),
    "undermining": i18n.N_("Déstabiliser un système adverse"),
}


def _situation_condition(activity: Activity, effect: str, lang: i18n.Lang) -> tuple[int, str]:
    """Order general target eligibility without inventing a target power or a local observation."""
    if activity.pays(effect):
        if effect == "acquisition" and activity.acquisition_conflict_only:
            return 1, lang.tr("En conflit d’acquisition Powerplay")
        return 0, lang.tr("Type de cible admis")
    if effect == "undermining" and activity.undermining_against:
        return 1, lang.tr("Seulement contre {0}").format(", ".join(activity.undermining_against))
    if activity.target_rule_field(effect, None) is None:
        return 2, lang.tr("Cible non renseignée")
    return 3, lang.tr("Hors de cette cible")


def situation_sections(rules: GameRules, lang: i18n.Lang) -> list[Section]:
    """Project the loaded activities once per Powerplay situation, with links to the same catalogue."""
    sections = []
    for effect in TARGET_ORDER:
        section = Section(lang.tr(SITUATION_TITLES[effect]), key="rules-situation-" + effect)
        if effect == "acquisition":
            section.p(
                lang.tr(
                    "Ta puissance doit être présente dans le système inoccupé. Pour un conflit d’acquisition"
                    " Powerplay, au moins {0} puissances, dont la tienne, doivent avoir atteint le seuil de conflit."
                ).format(lang.num(rules.control.conflict_min_powers))
            )
        elif effect == "reinforcement":
            section.p(lang.tr("Ta puissance contrôle le système."))
        elif rules.hostile_states:
            section.p(
                lang.tr("Une autre puissance contrôle le système. Les états de contrôle possibles sont {0}.").format(
                    ", ".join(_state(key) for key in rules.hostile_states)
                )
            )
        else:
            section.p(lang.tr("Le fichier chargé ne définit aucun état de système adverse pour la déstabilisation."))
        if not rules.activities:
            section.p(lang.tr("Le fichier chargé ne contient aucune activité Powerplay."))
        else:
            groups = sorted(
                ((_situation_condition(activity, effect, lang), activity) for activity in rules.activities.values()),
                key=lambda entry: entry[0][0],
            )
            table = Table(
                (lang.tr("Activité"), lang.tr("Condition de cible"), lang.tr("À vérifier")),
                [],
            )
            for index, ((order, condition), activity) in enumerate(groups):
                needs = _needs_text(activity, lang, effect)
                table.rows.append([_activity_name(activity.key), condition, needs if order != 3 and needs else "—"])
                table.section_links[index, 0] = activity_section_key(activity.key)
            table.muted = frozenset(i for i, ((order, _), _) in enumerate(groups) if order == 3)
            section.table(table)
            section.note(
                lang.tr(
                    "Ouvre l’activité pour consulter ses règles de paiement et ses autres conditions."
                    " La fiche d’un système donne le résultat local et le rendement estimé."
                )
            )
            if source := rules.sources.get("activity_targets"):
                section.note(lang.tr(source))
        sections.append(section)
    return sections


MARKET_VOLUME_QUESTION = "rules-question-sale-volume"
MARKET_INFLUENCE_QUESTION = "rules-question-sale-influence"
MINERAL_PRICE_QUESTION = "rules-question-mineral-price"
MINING_PAYMENT_QUESTION = "rules-question-mining-payment"


def mining_payment_question(rules: GameRules, lang: i18n.Lang) -> Section:
    """Explain the difference between a matched award and the loaded rules for a mineral sale."""
    section = Section(
        lang.tr("Pourquoi ma vente de minerai ne montre-t-elle aucun mérite ?"), key=MINING_PAYMENT_QUESTION
    )
    section.strong(
        lang.tr(
            "Dans la table des ventes, un tiret signifie qu’Emerit n’a pu associer aucun gain de mérites à la"
            " vente dans les journaux."
        )
    )
    if not rules.state_prices.demand_limits_sale:
        section.p(
            lang.tr(
                "Une station fixe peut acheter ta cargaison à un prix positif même à 0 t de demande. Pour les"
                " mérites de minage, vérifie ensuite la provenance des tonnes vendues."
            )
        )
    else:
        section.p(
            lang.tr(
                "Le calcul de volume se limite à la demande affichée avec le fichier chargé. La table des"
                " ventes conserve le tonnage effectivement vendu."
            )
        )
    mining = rules.mining_rules
    section.strong(lang.tr("Où le minerai a-t-il été extrait ?"))
    for effect, same_system in (
        ("reinforcement", mining.reinforcement_same_system),
        ("undermining", mining.undermining_same_system),
    ):
        section.p(mining_origin_rule(effect, same_system, lang))
    section.p(
        lang.tr(
            "Pour acquérir un système, Emerit cherche du minerai extrait dans un autre système tenu par ta"
            " puissance. Les portées suivantes s’appliquent au trajet vers le marché de la cible."
        )
    )
    reaches = [
        [
            _state(state),
            lang.tr("{0} AL").format(
                lang.num(reach) if float(reach).is_integer() else str(reach).replace(".", "," if lang.source else ".")
            ),
        ]
        for state in mining.acquisition_source_states
        if (reach := mining.acquisition_range_ly.get(state)) is not None and math.isfinite(reach) and reach >= 0
    ]
    if reaches:
        section.table(Table((lang.tr("État du système d’appui"), lang.tr("Distance maximale")), reaches))
    else:
        section.p(lang.tr("Le fichier chargé ne donne aucune portée utilisable pour un système d’appui."))
    section.strong(lang.tr("Quelles tonnes peuvent rapporter des mérites ?"))
    section.table(
        Table(
            (lang.tr("Provenance du minerai"), lang.tr("Ce que prévoit la règle")),
            list(mining_tonne_rules(rules, lang).values()),
        )
    )
    section.p(
        lang.tr(
            "Un lot peut réunir des tonnes de plusieurs provenances. Le tonnage rendu après une soute pleine"
            " est approximatif. Un transfert du Rhino à ton vaisseau conserve la provenance du minerai."
        )
    )
    if mining.sale_checks_source:
        section.note(lang.tr(mining.sale_checks_source))
    return section


def market_questions(rules: GameRules, lang: i18n.Lang) -> tuple[Section, Section]:
    """Explain the loaded sale policy and its documented faction effects."""
    market = rules.state_prices
    notes = market.sale_notes
    volume = Section(lang.tr("Combien puis-je vendre si la demande est nulle ?"), key=MARKET_VOLUME_QUESTION)
    if market.demand_limits_sale:
        volume.strong(
            lang.tr("Le fichier de règles limite le tonnage retenu à la demande affichée. À 0 t, Emerit compte 0 t.")
        )
    else:
        volume.strong(
            lang.tr(
                "Si une station fixe achète ta marchandise à un prix positif, tu peux y vendre toute ta cargaison,"
                " même avec une demande nulle (0 t) ou inconnue."
            )
        )
    volume.p(lang.tr("Vérifie le prix proposé à quai pour ta cargaison. Il peut différer du dernier prix relevé."))
    volume.p(
        lang.tr(
            "Sur un porte-vaisseaux, la quantité vendable dépend du volume restant dans son ordre d’achat."
            " Pour acheter une marchandise, regarde le stock disponible."
        )
    )
    if not market.demand_limits_sale:
        volume.note(lang.tr(notes["volume_source"]) if notes.get("volume_source") else lang.tr("Source inconnue"))
    influence = Section(lang.tr("Quel effet ma vente a-t-elle sur l’influence ?"), key=MARKET_INFLUENCE_QUESTION)
    for key in ("resale_influence", "mining_influence"):
        if notes.get(key):
            influence.p(lang.tr(notes[key]))
    if not influence.blocks:
        influence.p(lang.tr("Le fichier de règles ne documente pas l’effet des ventes sur l’influence."))
    else:
        influence.note(
            lang.tr(notes["influence_source"]) if notes.get("influence_source") else lang.tr("Source inconnue")
        )
    return volume, influence


def mineral_price_question(rules: GameRules, settings: Settings, lang: i18n.Lang) -> Section:
    """Show the quote precedence and the measurements supplied by this rules file."""
    market, decay = rules.state_prices, rules.price_decay

    def interval(hours: float) -> str:
        return duration(hours, lang) if math.isfinite(hours) and hours >= 0 else "?"

    section = Section(lang.tr("Pourquoi le prix estimé diffère-t-il du dernier relevé ?"), key=MINERAL_PRICE_QUESTION)
    section.p(
        lang.tr(
            "Dans la fiche du système, tu peux comparer le dernier prix relevé au prix estimé pour le trajet."
            " Un relevé reste récent jusqu’à {0} et devient ancien au-delà de {1}. Une cote ancienne reste consultable."
            " Une date absente ou future laisse l’âge inconnu."
        ).format(
            interval(min(settings.market_fresh_hours, settings.market_max_age_hours)),
            interval(settings.market_max_age_hours),
        )
    )
    section.strong(lang.tr("Prix d’une autre station du système"))
    section.p(
        lang.tr(
            "Emerit cherche une station fixe ouverte qui achète le même minerai, appartient à la même faction"
            " et dont les états actifs confirmés sont identiques. Les deux marchés doivent afficher un prix positif"
            " et un palier de demande d’au moins {0}. Ce palier sert à comparer les prix des deux stations."
        ).format(lang.num(market.sibling_min_bracket))
    )
    section.p(
        lang.tr(
            "La référence est la cote la plus récente confirmée sous l’état actuel, au moins {0} après celle de"
            " la station visée et datant de {1} au plus. Une station à petit pad peut fournir ce prix."
        ).format(interval(market.min_age_hours), interval(settings.market_max_age_hours))
    )
    if source := market.sale_notes.get("sibling_source"):
        section.note(lang.tr(source))

    section.strong(lang.tr("Changement d’état de la faction"))
    if market.ratios:
        section.p(
            lang.tr(
                "Une offre confirmée il y a moins de {0} reste la référence. Emerit peut la réestimer si la cote du"
                " port a été confirmée sous les anciens états de sa faction et si les nouveaux états ont un effet"
                " mesuré sur le prix de ce minerai."
                " L’état doit avoir changé plus de {1} après la confirmation du prix. Pour estimer une baisse,"
                " Emerit vérifie si la cote dépasse le prix haut mesuré pour ce minerai (90ᵉ centile), majoré de {2}."
                " Si cet état provoque habituellement un effondrement du prix, le seuil est la médiane majorée de {2}."
                " Quand la baisse est retenue, l’estimation utilise la médiane du nouvel état."
                " Une hausse demande aussi une cote représentative de l’ancien état, à demande suffisante,"
                " et des mesures pour les deux états."
            ).format(
                interval(market.min_age_hours),
                interval(STATE_PRICE_TOLERANCE.total_seconds() / 3600),
                lang.pct(market.margin - 1),
            )
        )
        section.note(
            lang.tr("Prix par état de faction · {0} · {1} observations").format(
                market.measured or lang.tr("date inconnue"), lang.num(market.observations)
            )
        )
        section.p(
            lang.tr(
                "Si plusieurs états font chacun monter le prix du minerai, Emerit compare la cote aux prix"
                " mesurés sous ces états réunis avant de prévoir une baisse. Sans mesure de leur effet combiné,"
                " la cote relevée reste la référence."
            )
        )
        if market.combined_bids and (source := market.sale_notes.get("combined_bid_source")):
            section.note(lang.tr(source))
        section.p(
            lang.tr(
                "Quand les mêmes états reviennent, le prix de cette station peut être supérieur à la médiane."
                " Si ce prix a déjà été relevé ici sous cette combinaison d’états, Emerit garde la cote et la"
                " date de sa dernière confirmation."
            )
        )
    else:
        section.p(lang.tr("Le fichier chargé ne fournit pas de prix mesurés par état."))

    section.strong(lang.tr("Évolution mesurée avec l’âge du prix"))
    section.p(
        lang.tr(
            "Si le dernier état observé permet plusieurs prix ou si son effet est inconnu, le calcul garde le"
            " dernier prix de marché disponible. L’âge de la cote indique quand la vérifier sur place."
        )
    )
    if decay.levels:
        section.p(
            lang.tr(
                "Un prix est élevé à partir de {0} fois la moyenne galactique et bas en dessous de {1} fois cette"
                " moyenne. Le tableau indique quelle part du prix les stations ont conservée en médiane après"
                " chaque délai."
            ).format(lang.decimal(decay.boosted_level), lang.decimal(decay.collapsed_level))
        )
        series = [
            {hours: share for hours, share, _ in decay.levels.get(level, ())}
            for level in ("boosted", "ordinary", "collapsed")
        ]
        rows = [
            [interval(hours), *(lang.pct(values[hours]) if hours in values else "—" for values in series)]
            for hours in sorted(set().union(*series))
        ]
        section.table(
            Table((lang.tr("Âge"), lang.tr("Prix élevé"), lang.tr("Prix ordinaire"), lang.tr("Prix bas")), rows)
        )
        section.note(
            lang.tr("Part médiane du prix relevé · {0} · {1} observations").format(
                decay.measured or lang.tr("date inconnue"), lang.num(decay.observations)
            )
        )
    else:
        section.p(lang.tr("Le fichier chargé ne fournit pas de mesure du prix en fonction de son âge."))
    return section


def rules_document(
    rules: GameRules,
    settings: Settings,
    calibration: scoring.Calibration | None = None,
    names: Mapping[int, str] | None = None,
    ranges: Mapping[str, tuple[float, float, float, int]] | None = None,
    *,
    navigation: bool = False,
    lang: i18n.Lang | None = None,
    activity_links: bool = False,
) -> Document:
    """Le catalogue des activités et la chaîne des modificateurs, tels qu'Emerit les applique."""
    power = settings.power
    if lang is None:
        name = "Règles des mérites"
        facts = [
            Fact("power", "Ta puissance", power or "non renseignée"),
            Fact(
                "scale",
                "Échelle",
                "les mérites valent environ 4 fois les points de contrôle d'une action (6 fois à l'exploration)",
            ),
            Fact(
                "source",
                "Source",
                "fil « Powerplay 2.0 Activities » des forums Frontier et carte de référence d'Ian Doncaster",
            ),
        ]
    else:
        name = lang.tr("Règles des mérites")
        facts = [
            Fact("power", lang.tr("Ta puissance"), power or lang.tr("non renseignée")),
            Fact(
                "scale",
                lang.tr("Mérites et points de contrôle"),
                lang.tr(
                    "Les mérites sont tes gains personnels. Les points de contrôle contribuent à l’effort de ta"
                    " puissance dans un système ; la conversion dépend de l’activité, de la cible et des bonus."
                    " Certains gains de mérites n’ajoutent aucun point."
                ),
            ),
            Fact(
                "source",
                lang.tr("Références générales"),
                lang.tr("fil « Powerplay 2.0 Activities » des forums Frontier et carte de référence d'Ian Doncaster"),
            ),
        ]

        if rules.pledge_cooldown_days is not None:
            delays = [lang.ntr("{0} jour", "{0} jours", n).format(n) for n in rules.pledge_cooldown_days]
            facts.insert(
                1,
                Fact(
                    "pledge",
                    lang.tr("Changement de puissance"),
                    lang.tr("Le délai initial est de {0}, puis de {1} par changement. Vérifie en jeu.").format(*delays),
                ),
            )

    sections: list[Section] = []
    sections.append(combat_present.rules_section())
    yields = _yield_section(rules, ranges) if lang is None else _yield_section(rules, ranges, lang=lang)
    if yields is not None:
        if navigation:
            yields.key = "rules-yields"
        sections.append(yields)

    catalogue = _catalogue_section(rules, power, calibration, ranges, navigation=navigation, lang=lang)

    modifiers = _modifiers_section(rules, power, navigation=navigation, lang=lang)
    sections.extend([catalogue, modifiers])
    handins = _handins_section(calibration, names, lang=lang)
    if handins is not None:  # ce que tu rapportes se rend quelque part : autant savoir où
        if navigation:
            handins.key = "rules-handins"
        sections.insert(len(sections) - 1, handins)
    # puis le détail, activité par activité : celles qu'Emerit chiffre d'abord, les autres ensuite
    ordered = sorted(rules.activities.values(), key=lambda a: (a.key not in SCORED, a.key not in HANDIN_OF_ACTIVITY))
    market_context = _market_context(calibration, language=lang if activity_links else None)
    for activity in ordered:
        section = _activity_section(
            activity,
            rules,
            settings,
            calibration,
            names,
            lang=lang,
            _market=market_context,
            activity_links=activity_links,
        )
        if navigation:
            section.key = activity_section_key(activity.key)
        sections.append(section)
    return Document(name=name, status="", facts=facts, sections=sections)
