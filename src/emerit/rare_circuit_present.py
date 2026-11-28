# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Present received two-port loops without estimating or reading their sources."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from emerit import i18n, rare_circuits, terms
from emerit.catalog import ship_name as model_name
from emerit.combat_present import _number, _stamp
from emerit.i18n import N_, Lang, Nn_, ntr, tr
from emerit.powerplay import parse_timestamp

STATUS = {
    "conditional": N_("Proposition conditionnelle"),
    "incomplete": N_("Données incomplètes"),
    "impossible": N_("Boucle impossible dans ces conditions"),
}
SHORT_STATUS = {
    "conditional": N_("Sous conditions"),
    "incomplete": N_("Incomplet"),
    "impossible": N_("Impossible"),
}
REASONS = {
    "future_budget_invalid": N_("Les réserves dépassent la capacité ; ce budget futur est refusé."),
    "cargo_load_unknown": N_("Le chargement et la place disponible ne sont pas qualifiés."),
    "cargo_load_inconsistent": N_("Le chargement et la place disponible ne sont pas qualifiés."),
    "quantity_unknown": N_("Le lot reste inconnu faute de plafond reçu."),
    "purchase_limit_zero": N_("Un plafond reçu est nul : aucun lot achetable dans ces conditions."),
    "port_incompatible": N_("Un des deux ports ne convient pas au vaisseau ou à cette marchandise."),
    "distinct_systems_required": N_("Cette proposition ne relie pas deux systèmes distincts."),
    "rarity_not_admitted": N_("La preuve de rareté n'est pas admise pour ces prix."),
    "rarity_sources_disagree": N_("Un relevé de marché contredit l’identification de cette marchandise comme rare."),
    "commodity_mismatch": N_("Les deux prix ne concernent pas la même marchandise."),
    "pad_fit_unknown": N_("La compatibilité des aires d'atterrissage reste inconnue."),
    "port_access_unknown": N_("L'accès aux deux ports reste à confirmer."),
    "commodity_legality_unknown": N_("La légalité de la marchandise reste à confirmer."),
    "coordinates_unknown": N_("Distance géométrique inconnue."),
    "jump_effort_unknown": N_("Minimum de sauts inconnu."),
    "price_unknown": N_("Un prix manque ; le bénéfice reste inconnu."),
    "local_approach_unknown": N_("Une distance d'approche locale manque."),
}
LIMITS = {
    "free_space": N_("place libre"),
    "observed_stock": N_("stock relevé"),
    "observed_demand": N_("demande relevée"),
    "future_purchase_budget": N_("budget d'achat prévu"),
}
ORIGINS = {
    "observed": N_("observation"),
    "legacy": N_("ancien réglage"),
    "user": N_("valeur déclarée"),
    "unknown": N_("origine inconnue"),
}
PLAN_REASONS = {
    "snapshot_menu_limit": N_("La limite de relevés de rareté examinés a été atteinte."),
    "snapshot_window_limit": N_(
        "Seule une partie des relevés de marché enregistrés a été prise en compte ; certaines origines peuvent manquer."
    ),
    "snapshot_market_limit": N_(
        "Tous les marchés de la fenêtre de recherche n'ont pas été retenus ; certaines origines peuvent manquer."
    ),
    "snapshot_market_identity_invalid": N_(
        "Certains marchés relevés ne peuvent pas être identifiés ; certaines origines peuvent manquer."
    ),
    "snapshot_future_excluded": N_(
        "Certains relevés datés dans le futur n'ont pas servi à constituer la liste initiale d'origines ;"
        " d'autres origines peuvent manquer."
    ),
    "snapshot_payload_invalid": N_(
        "Certains relevés n'ont pas pu être lus ou vérifiés ; des origines peuvent manquer."
    ),
    "buyer_rarity_budget_exhausted": N_(
        "Vérification de rareté au marché de vente incomplète : limite de lecture atteinte ;"
        " certaines propositions peuvent manquer."
    ),
    "origin_rarity_budget_exhausted": N_(
        "La limite de lecture des preuves de rareté a été atteinte ; certaines origines peuvent manquer."
    ),
    "discovery_rarity_budget_exhausted": N_(
        "La limite de lecture des preuves de rareté a été atteinte ; certaines origines peuvent manquer."
    ),
    "snapshot_decode_limit": N_("Certains relevés de rareté dépassent la limite de lecture."),
    "commodity_limit": N_("La limite de marchandises examinées a été atteinte."),
    "origin_market_limit": N_("La recherche des cotes d'achat est bornée."),
    "target_market_limit": N_("La recherche des cotes de vente est bornée."),
    "buyer_limit": N_("La limite de cotes de vente examinées a été atteinte."),
    "buyer_prefilter_incomplete": N_(
        "La recherche des marchés de vente est incomplète ; certaines pistes peuvent manquer."
    ),
    "commodity_encoding_invalid": N_("Une marchandise n'a pas pu être recherchée ; cette piste reste inconnue."),
    "latest_quote_conflict": N_("Des cotes récentes se contredisent ; elles ne sont pas utilisées."),
    "capacity_unknown": N_("La capacité de soute reste inconnue."),
    "rare_activity_eligibility_unknown": N_("L'éligibilité de cette activité reste inconnue."),
    "rare_acquisition_power_not_observed": N_("Ta puissance ne figure pas parmi les puissances reçues ici."),
    "origin_carrier_or_access_unknown": N_("Une origine mobile ou son accès n'est pas qualifié."),
    "origin_system_unknown": N_("Un système d'achat n'est pas identifié."),
    "origin_market_unavailable": N_("Un marché d'achat ne convient pas aux conditions reçues."),
    "origin_price_unknown": N_("Un prix d'achat manque."),
    "sale_market_unavailable": N_("Un marché de vente ne convient pas aux conditions reçues."),
}
SHORT_CONDITIONS = {
    "future_budget_invalid": N_("budget futur refusé"),
    "purchase_limit_zero": N_("plafond nul"),
    "port_incompatible": N_("port incompatible"),
    "rarity_not_admitted": N_("rareté non établie"),
    "commodity_mismatch": N_("marchandises différentes"),
    "distinct_systems_required": N_("deux systèmes distincts requis"),
    "cargo_load_unknown": N_("charge inconnue"),
    "cargo_load_inconsistent": N_("charge inconnue"),
    "quantity_unknown": N_("lot inconnu"),
    "pad_fit_unknown": N_("aire à confirmer"),
    "port_access_unknown": N_("accès à confirmer"),
    "commodity_legality_unknown": N_("légalité à confirmer"),
    "price_unknown": N_("prix inconnu"),
    "coordinates_unknown": N_("distance inconnue"),
    "jump_effort_unknown": N_("sauts inconnus"),
    "local_approach_unknown": N_("approche locale inconnue"),
}
DECLARED_REASONS = {
    "declared_bounds_unknown": N_("Les bornes de chargement ne sont pas établies."),
    "declared_bounds_invalid": N_("Les bornes de chargement ne sont pas cohérentes."),
    "declared_range_unknown": N_("La portée nécessaire à cette jambe reste inconnue."),
    "declared_range_zero": N_("Une portée nulle ne permet pas ce modèle."),
    "declared_range_unit_unavailable": N_("L'unité de cette portée n'est pas admise."),
    "declared_reference_unknown": N_("La charge de référence n'est pas établie."),
    "declared_reference_unit_unavailable": N_("L'unité de la charge de référence n'est pas admise."),
    "declared_reference_too_small": N_("La charge de référence est inférieure à la borne haute."),
    "declared_reference_exceeds_capacity": N_("La charge de référence dépasse la soute totale déclarée."),
    "declared_distance_unknown": REASONS["coordinates_unknown"],
    "declared_ratio_unusable": N_("Le rapport distance/portée ne permet pas une estimation."),
    "rare_budget_evidence_unavailable": N_(
        "Les unités du budget ne sont pas admises ; aucune capacité ni réserve n'est supposée."
    ),
}
DECLARED_BASES = {
    "empty_declared": N_("portée déclarée à vide"),
    "loaded_declared": N_("portée déclarée en charge"),
    "minimum_empty_loaded_declared": N_("plus petite des portées déclarées à vide et en charge"),
}
BASKET_REASONS = {
    "basket_context_incoherent": N_("Conditions communes incohérentes"),
    "basket_budget_unknown": N_("Budget commun inconnu"),
    "basket_line_conflict": N_("Lignes contradictoires pour une même rare"),
    "basket_quantity_invalid": N_("Quantité reçue non admissible"),
    "basket_insufficient_known_lines": N_("Moins de deux lots positifs connus"),
    "basket_budget_exceeded": N_("Lots connus au-delà du budget commun"),
    "allocation_input_unknown": N_("Panier hors soute non ajusté : preuve d'un lot inconnue"),
    "allocation_scope_exceeded": N_("Panier hors soute non ajusté : limite de lots examinés atteinte"),
    "allocation_no_positive_margin": N_("Panier hors soute sans marge positive connue"),
    "allocation_single_lot_optimal": N_("Panier hors soute : meilleure répartition sur une seule rare"),
}

COHORT_OMISSIONS = {
    "stock_zero": N_("stock relevé nul"),
    "demand_zero": N_("demande limitante relevée nulle"),
    "capacity_zero": N_("budget de soute nul"),
    "negative_margin": N_("marge commerciale négative"),
    "zero_margin": N_("marge commerciale nulle"),
    "capacity_allocation": N_("soute affectée aux autres lots"),
}


_TOUR_COUNT_FORMS = {
    "orders": Nn_("{0} ordre consultable pour ce panier", "{0} ordres consultables pour ce panier"),
    "same_port_candidates": Nn_("{0} panier à un port d'achat calculé", "{0} paniers à un port d'achat calculés"),
    "two_origin_candidates": Nn_(
        "{0} panier à deux ports d'achat calculé", "{0} paniers à deux ports d'achat calculés"
    ),
    "same_port_retained": Nn_("{0} panier à un port d'achat retenu", "{0} paniers à un port d'achat retenus"),
    "two_origin_retained": Nn_("{0} panier à deux ports d'achat retenu", "{0} paniers à deux ports d'achat retenus"),
    "same_port_not_selected": Nn_(
        "{0} panier à un port d'achat hors sélection", "{0} paniers à un port d'achat hors sélection"
    ),
    "two_origin_not_selected": Nn_(
        "{0} panier à deux ports d'achat hors sélection", "{0} paniers à deux ports d'achat hors sélection"
    ),
    "pair_count": Nn_("{0} paire de ports d'achat dans les relevés", "{0} paires de ports d'achat dans les relevés"),
    "pair_attempts": Nn_("{0} paire de ports d'achat examinée", "{0} paires de ports d'achat examinées"),
    "pair_unexamined": Nn_("{0} paire de ports d'achat non examinée", "{0} paires de ports d'achat non examinées"),
    "pair_limit": Nn_(
        "Limite de recherche locale : {0} paire de ports d'achat.",
        "Limite de recherche locale : {0} paires de ports d'achat.",
    ),
    "same_port_refusal": Nn_(
        "Panier à un port d'achat non constitué : {0} · {1} paire concernée.",
        "Paniers à un port d'achat non constitués : {0} · {1} paires concernées.",
    ),
    "two_origin_refusal": Nn_(
        "Panier à deux ports d'achat non constitué : {0} · {1} paire concernée.",
        "Paniers à deux ports d'achat non constitués : {0} · {1} paires concernées.",
    ),
    "origin_unknown_omissions": Nn_(
        "{0} rare non incluse à l'achat {1}, lot inconnu : {2}.",
        "{0} rares non incluses à l'achat {1}, lots inconnus : {2}.",
    ),
    "origin_zero_omissions": Nn_(
        "{0} rare non incluse à l'achat {1}, lot nul : {2}.", "{0} rares non incluses à l'achat {1}, lots nuls : {2}."
    ),
}

TOUR_REASONS = {
    "tour_context_incoherent": N_("Conditions communes incohérentes"),
    "tour_budget_unknown": N_("Budget commun inconnu"),
    "tour_line_conflict": N_("Lignes contradictoires pour une même rare"),
    "tour_quantity_invalid": N_("Quantité reçue non admissible"),
    "tour_insufficient_known_origins": N_("Un lot positif connu est requis à chaque port d'achat."),
    "tour_commodity_overlap": N_("Une même rare est prévue aux deux ports d'achat."),
    "tour_budget_exceeded": N_("Lots connus au-delà du budget commun"),
}


def proposal_payload(proposal: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]] | None:
    """Recognize one received alternative without guessing or constructing its type."""
    keys = tuple(key for key in ("circuit", "basket", "tour") if key in proposal)
    if len(keys) != 1 or not isinstance(proposal[keys[0]], Mapping):
        return None
    return keys[0], proposal[keys[0]]


def empty_summary(plan: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Qualify an absence using its reason, never the overloaded unknown status alone."""
    tr = i18n.tr if lang is None else lang.tr
    reasons = plan.get("reasons") or ()
    if "rare_budget_evidence_unavailable" in reasons:
        return tr("Les unités du budget ne sont pas admises ; aucune capacité ni réserve n'est supposée.")
    if "future_budget_invalid" in reasons:
        return tr("Budget futur refusé : les réserves ne peuvent pas dépasser la capacité.")
    if "rare_role_assignment_unavailable" in reasons:
        return tr("L'affectation rare n'est pas reçue ; aucun choix de session n'est substitué.")
    if "role_document_unavailable" in reasons:
        return tr("La configuration rare conservée n'est pas lisible ; aucun choix de session n'est substitué.")
    if "configuration_unavailable" in reasons:
        return tr("La configuration affectée n'est pas disponible ; aucun autre équipement n'est substitué.")
    if "legacy_source_unavailable" in reasons:
        return tr("Les anciens réglages de cette configuration ne sont pas disponibles.")
    if "no_cargo_capacity" in reasons:
        return tr("Soute reçue nulle : aucun lot transportable avec ce vaisseau.")
    if "selected_dataset_changed" in reasons:
        return tr("La source de flotte a changé ; le résultat n'est pas actualisé, sans substitution de vaisseau.")
    if "selected_equipment_unavailable" in reasons:
        return tr("Vaisseau ou équipement sélectionné indisponible ; aucun autre vaisseau n'est substitué.")
    if "rare_activity_ineligible" in reasons or plan.get("status") == "ineligible":
        return tr("Activité incompatible avec les conditions reçues dans ce système.")
    if "rare_activity_eligibility_unknown" in reasons:
        return tr("L'éligibilité de cette activité reste inconnue.")
    if "local_market_read_unavailable" in reasons:
        return tr("Lecture des marchés locaux indisponible ; aucun bénéfice n'est supposé.")
    if "no_admitted_local_rare_offer" in reasons:
        return tr("Aucun circuit détaillé trouvé dans les données locales examinées pour ce vaisseau et cette base.")
    return tr("Données insuffisantes pour détailler un circuit ; les valeurs inconnues ne valent pas zéro.")


def coverage_lines(
    plan: Mapping[str, Any],
    *,
    returned: int,
    role_label: str | None = None,
    mode_label: str | None = None,
    mode_short: str | None = None,
) -> tuple[str, ...]:
    """Expose only the reader's counters, preserving early returns and partial coverage."""
    coverage = plan.get("coverage") or {}
    lines = [tr("Recherche limitée aux relevés locaux reçus ; aucune absence à l'échelle de la galaxie n'est établie.")]
    scanned = "buyers" in coverage or "origins" in coverage
    if not scanned:
        lines.append(tr("Parcours des marchés non établi ; les compteurs initiaux ne prouvent pas zéro offre."))
    else:
        lines.append(
            tr("Lignes de cotes d'achat : {0} · lignes de cotes de vente : {1} ; pas des ports uniques.").format(
                _number(coverage.get("origins")),
                _number(coverage.get("buyers")),
            )
        )
        if "stock_zero_count" in coverage or "stock_unknown_count" in coverage:
            lines.append(
                tr("Offres d'origine : stock nul {0} · stock inconnu {1}.").format(
                    _number(coverage.get("stock_zero_count")),
                    _number(coverage.get("stock_unknown_count")),
                )
            )
        if "rarity_refused_count" in coverage:
            lines.append(
                tr("Refus de qualification de rareté : {0} ; pas des lieux uniques.").format(
                    _number(coverage.get("rarity_refused_count")),
                )
            )
    if coverage.get("complete") is False:
        lines.append(tr("Couverture locale partielle ; les limites reçues restent applicables."))
    nearby = plan.get("nearby_extension")
    inherited_returned = returned
    nearby_lines = []
    if isinstance(nearby, Mapping):
        name = nearby.get("center_name")
        name = name if isinstance(name, str) and name.strip() else tr("inconnu")
        source_line = (
            tr("Recherche locale du {0} autour de {1} ({2} AL), non utilisée pour ce calcul.")
            if nearby.get("reason") in {"source_mismatch", "center_mismatch", "invalid_hint", "plan_unavailable"}
            else tr("Recherche locale du {0} autour de {1} ({2} AL), examinée pour compléter ce calcul.")
        )
        nearby_lines.append(
            source_line.format(_stamp(nearby.get("searched_at")), name, _number(nearby.get("radius"), 1))
        )
        nearby_lines.append(tr("Cette recherche locale reste partielle ; certaines pistes peuvent manquer."))
        if nearby.get("buyer_coverage_partial") is True:
            nearby_lines.append(
                tr("La limite de recherche a été atteinte avant que tous les acheteurs potentiels soient examinés.")
            )
        if nearby.get("status") == "added":
            nearby_lines.append(
                tr("Le calcul propose une boucle simple supplémentaire après vérification des relevés locaux.")
            )
            inherited = nearby.get("inherited_retained_count")
            extra = nearby.get("additional_simple_count")
            visible = nearby.get("visible_proposal_count")
            if (
                _count(inherited)
                and type(extra) is int
                and extra == 1
                and _count(visible)
                and visible == inherited + extra == returned
            ):
                inherited_returned = inherited
                nearby_lines.append(
                    tr("Propositions consultables au total : {0}, dont une issue de la recherche locale.").format(
                        _number(visible)
                    )
                )
        elif nearby.get("reason") == "proposal_limit":
            nearby_lines.append(
                tr("Cinq propositions sont déjà retenues ; aucune boucle supplémentaire n'a été ajoutée.")
            )
        elif nearby.get("reason") == "proof_budget":
            nearby_lines.append(tr("La limite de lecture des preuves empêche l'ajout d'une boucle supplémentaire."))
        elif nearby.get("reason") == "stock_zero":
            nearby_lines.append(tr("Piste supplémentaire écartée : stock nul dans le relevé."))
        else:
            nearby_lines.append(tr("Aucune boucle supplémentaire n'a été retenue pour cette recherche locale."))
    if inherited_returned != returned:
        lines.insert(1, tr("Pour le calcul ordinaire :"))
    if "tour_coverage" in plan:
        lines.extend(
            _tour_coverage_lines(
                coverage,
                plan["tour_coverage"],
                plan.get("basket_coverage"),
                returned=inherited_returned,
                basket_present="basket_coverage" in plan,
            )
        )
    elif "basket_coverage" in plan:
        lines.extend(_basket_coverage_lines(coverage, plan["basket_coverage"]))
    elif "proposal_count" in coverage:
        lines.append(
            tr("Propositions calculées : {0} · propositions consultables : {1}.").format(
                _number(coverage.get("proposal_count")),
                _number(inherited_returned),
            )
        )
    lines.extend(nearby_lines)
    for reason in plan.get("reasons") or ():
        if reason in PLAN_REASONS:
            lines.append(tr(PLAN_REASONS[reason]))
    if not returned:
        lines.append(empty_summary(plan))
        context = plan.get("source_context") or {}
        if isinstance(context.get("future_budget"), Mapping):
            lines.extend(_future_details(context, role_label=role_label, mode_label=mode_label))
    return tuple(dict.fromkeys(lines))


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _joined(parts: tuple[str, ...]) -> str:
    result = parts[0]
    for part in parts[1:]:
        result = tr("{0} · {1}").format(result, part)
    return result


def _basket_coverage_lines(coverage: Mapping[str, Any], basket: Any) -> list[str]:
    """Keep independent received counts and omit only a malformed numeric block."""
    if not isinstance(basket, Mapping) or basket.get("scope") != "received_local_pairs":
        return [tr(STATUS["incomplete"])]
    lines = []
    incomplete = False
    attempted = basket.get("pair_attempt_count")
    if _count(attempted):
        lines.append(
            ntr(
                "{0} paire locale examinée pour un panier", "{0} paires locales examinées pour un panier", attempted
            ).format(_number(attempted))
        )
    else:
        incomplete = True
    recovered = basket.get("allocation_recovered_count")
    allocation_retained = basket.get("allocation_retained_count")
    if recovered is not None or allocation_retained is not None:
        calculated_baskets = basket.get("basket_candidate_count")
        retained_baskets = basket.get("basket_retained_count")
        truncated_baskets = basket.get("basket_truncated_count")
        if (
            all(
                _count(value)
                for value in (recovered, allocation_retained, calculated_baskets, retained_baskets, truncated_baskets)
            )
            and allocation_retained <= recovered <= calculated_baskets
            and allocation_retained <= retained_baskets
            and recovered - allocation_retained <= truncated_baskets
        ):
            lines.append(
                ntr(
                    "{0} panier complet hors soute a donné une alternative ajustée ; {1} dans la sélection.",
                    "{0} paniers complets hors soute ont donné une alternative ajustée ; {1} dans la sélection.",
                    recovered,
                ).format(_number(recovered), _number(allocation_retained))
            )
        else:
            incomplete = True
    single_optimum = basket.get("allocation_single_optimum_count")
    single_retained = basket.get("allocation_single_retained_count")
    if single_optimum is not None or single_retained is not None:
        reasons = basket.get("assembly_reason_counts")
        combined, retained = basket.get("combined_candidate_count"), basket.get("combined_retained_count")
        if (
            all(_count(value) for value in (single_optimum, single_retained, combined, retained))
            and isinstance(reasons, Mapping)
            and reasons.get("allocation_single_lot_optimal") == single_optimum
            and single_retained <= single_optimum
            and single_retained <= retained <= combined
            and single_optimum - single_retained <= combined - retained
        ):
            lines.append(
                ntr(
                    "{0} panier hors soute a une solution sur une seule rare ; {1} dans la sélection.",
                    "{0} paniers hors soute ont une solution sur une seule rare ; {1} dans la sélection.",
                    single_optimum,
                ).format(_number(single_optimum), _number(single_retained))
            )
        else:
            incomplete = True
    singles = coverage.get("proposal_count")
    calculated = basket.get("basket_candidate_count")
    combined = basket.get("combined_candidate_count")
    if all(_count(value) for value in (singles, calculated, combined)):
        lines.append(
            _joined(
                (
                    ntr(
                        "{0} proposition individuelle calculée", "{0} propositions individuelles calculées", singles
                    ).format(_number(singles)),
                    ntr("{0} panier calculé", "{0} paniers calculés", calculated).format(_number(calculated)),
                    ntr(
                        "{0} proposition au total avant sélection",
                        "{0} propositions au total avant sélection",
                        combined,
                    ).format(_number(combined)),
                )
            )
        )
    else:
        incomplete = True
    retained = basket.get("combined_retained_count")
    baskets = basket.get("basket_retained_count")
    truncated = basket.get("basket_truncated_count")
    if all(_count(value) for value in (retained, baskets, truncated)):
        lines.append(
            _joined(
                (
                    ntr("{0} proposition consultable", "{0} propositions consultables", retained).format(
                        _number(retained)
                    ),
                    ntr("{0} panier retenu", "{0} paniers retenus", baskets).format(_number(baskets)),
                    ntr("{0} panier hors sélection", "{0} paniers hors sélection", truncated).format(
                        _number(truncated)
                    ),
                )
            )
        )
    else:
        incomplete = True
    reason_counts = basket.get("assembly_reason_counts")
    if isinstance(reason_counts, Mapping) and all(
        key in BASKET_REASONS and _count(value) for key, value in reason_counts.items()
    ):
        for key, count in reason_counts.items():
            if count:
                lines.append(
                    ntr(
                        "Panier non constitué : {0} · {1} paire concernée.",
                        "Paniers non constitués : {0} · {1} paires concernées.",
                        count,
                    ).format(tr(BASKET_REASONS[key]), _number(count))
                )
    else:
        incomplete = True
    if incomplete:
        lines.append(tr(STATUS["incomplete"]))
    return lines


class _PortMetadata:
    __slots__ = ("_reference",)

    @property
    def reference(self) -> str | None:
        return self._reference


@dataclass(frozen=True, slots=True, init=False)
class PortAction(_PortMetadata):
    """Keep the five historical serialized fields and optional native reference."""

    side: str
    address: int
    market_id: int
    system_name: str
    station_name: str

    def __init__(
        self, side: str, address: int, market_id: int, system_name: str, station_name: str, reference: str | None = None
    ) -> None:
        for key, value in (
            ("side", side),
            ("address", address),
            ("market_id", market_id),
            ("system_name", system_name),
            ("station_name", station_name),
            ("_reference", reference),
        ):
            object.__setattr__(self, key, value)


OrderKey = tuple[tuple[int, int], tuple[int, int]]


class _ProposalMetadata:
    __slots__ = ("_common_identity", "_order_choices", "_selected_order_key", "_leg_count")

    @property
    def common_identity(self) -> tuple[Any, ...] | None:
        return self._common_identity

    @property
    def order_choices(self) -> tuple[tuple[int, OrderKey, str], ...]:
        return self._order_choices

    @property
    def selected_order_key(self) -> OrderKey | None:
        return self._selected_order_key

    @property
    def leg_count(self) -> int | None:
        return self._leg_count


@dataclass(frozen=True, slots=True, init=False)
class Proposal(_ProposalMetadata):
    """Keep legacy asdict projections while carrying immutable native-only metadata."""

    identity: tuple[Any, ...]
    groups: tuple[str, ...]
    details: tuple[str, ...]
    ports: tuple[PortAction, ...]

    def __init__(
        self,
        identity: tuple[Any, ...],
        groups: tuple[str, ...],
        details: tuple[str, ...],
        ports: tuple[PortAction, ...],
        common_identity: tuple[Any, ...] | None = None,
        order_choices: tuple[tuple[int, OrderKey, str], ...] = (),
        selected_order_key: OrderKey | None = None,
        leg_count: int | None = None,
    ) -> None:
        for key, value in (
            ("identity", identity),
            ("groups", groups),
            ("details", details),
            ("ports", ports),
            ("_common_identity", common_identity),
            ("_order_choices", order_choices),
            ("_selected_order_key", selected_order_key),
            ("_leg_count", leg_count),
        ):
            object.__setattr__(self, key, value)


def _port_name(port: Mapping[str, Any]) -> str:
    return tr("{0} · {1}").format(
        port.get("station_name") or tr("Port inconnu"),
        port.get("system_name") or tr("Système inconnu"),
    )


HISTORY_REASONS = {
    "history_order_unknown": N_("L'ordre des deux achats et de la vente n'est pas établi."),
    "history_purchase_after_sale": N_("Un achat de ce panier est postérieur à sa première vente reçue."),
    "chronological_order_ambiguous": N_("L'ordre des événements ne peut pas être établi à dates égales."),
    "history_membership_unqualified": N_("Le contenu du panier historique n'est pas entièrement établi."),
    "history_port_identity_unknown": N_("Un port historique n'est pas identifié avec certitude."),
    "history_port_unknown": N_("Un port du trajet manque dans les relevés reçus."),
    "history_port_identity_changed": N_("L'identité actuelle d'un port diffère de celle du panier historique."),
    "origin_quote_unknown": N_("La cote d'achat manque pour cette marchandise."),
    "sale_quote_unknown": N_("La cote de vente manque pour cette marchandise."),
    "origin_quote_date_unknown": N_("La date de la cote d'achat n'est pas établie."),
    "sale_quote_date_unknown": N_("La date de la cote de vente n'est pas établie."),
    "port_status_unknown": N_("L'état d'ouverture du port n'est pas établi."),
    "sale_carrier_or_access_unknown": N_("Le port de vente est mobile ou son accès n'est pas qualifié."),
    "destination_rarity_unknown": N_("La preuve de rareté au port de vente reste inconnue."),
    "stock_unknown": N_("Le stock disponible reste inconnu."),
    "stock_zero": N_("Le stock relevé est nul."),
    "demand_unknown": N_("La demande reste inconnue."),
    "demand_zero": N_("La demande relevée est nulle."),
    "coverage_incomplete": N_("La lecture reçue est partielle."),
    "rarity_refused": N_("La preuve de rareté n'est pas admise pour cette marchandise."),
    "destination_price_unknown": N_("Le prix de vente reste inconnu."),
    "pad_incompatible": N_("Une aire d'atterrissage ne convient pas à la configuration sélectionnée."),
    "selected_equipment_unavailable": N_(
        "L'équipement sélectionné n'est pas disponible ; aucun autre n'est substitué."
    ),
    "selected_dataset_changed": N_("La source de flotte a changé ; ce trajet n'est pas réévalué."),
    "local_market_read_unavailable": N_("La lecture locale des marchés de ce trajet n'est pas disponible."),
    "rare_role_assignment_unavailable": N_("Aucune configuration rare reçue n'est affectée à ce calcul."),
    "role_document_unavailable": N_("La configuration future conservée n'est pas lisible."),
    "configuration_unavailable": N_(
        "La configuration affectée n'est pas disponible ; aucun équipement n'est substitué."
    ),
    "legacy_source_unavailable": N_("Les anciens réglages de cette configuration ne sont pas disponibles."),
}


def _history_reasons(reasons: Any) -> list[str]:
    output = []
    for reason in dict.fromkeys(reasons or ()):
        word = HISTORY_REASONS.get(reason) or PLAN_REASONS.get(reason) or REASONS.get(reason)
        output.append(tr(word) if word else tr("Une condition de ce trajet n'est pas établie dans les relevés reçus."))
    return list(dict.fromkeys(output))


def history_route_stop_label(index: int) -> str:
    """Name a received stop in the closed two-purchase history family."""
    return (tr("Premier achat"), tr("Deuxième achat"), tr("Vente"))[index]


def history_route_port_index(port: PortAction, seed: rare_circuits.HistoryTwoOriginRouteSeed) -> int | None:
    """Check metadata excluded from PortAction's historical dataclass equality."""
    if (
        not isinstance(seed, rare_circuits.HistoryTwoOriginRouteSeed)
        or not isinstance(port, PortAction)
        or type(port.address) is not int
        or type(port.market_id) is not int
    ):
        return None
    for index, key in enumerate((*seed.origin_keys, seed.sale_key)):
        if (
            port.reference == f"history_route_v2:{index}"
            and port.side == ("buy" if index < 2 else "sell")
            and (port.address, port.market_id) == key
        ):
            return index
    return None


def present_history_route(
    packet: Mapping[str, Any], seed: rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed
) -> Proposal:
    """Present received historical stops without constructing a loop or yield."""
    draft = packet.get("history_draft") or {}
    two_origins = isinstance(seed, rare_circuits.HistoryTwoOriginRouteSeed)
    if two_origins:
        indexed = {stop.get("index"): stop for stop in draft.get("stops", ())}
        ordered_stops = tuple(indexed.get(index, {}) for index in range(3))
        buy, sale = ordered_stops[0], ordered_stops[2]
    else:
        stops = {stop.get("side"): stop for stop in draft.get("stops", ())}
        buy, sale = stops.get("buy", {}), stops.get("sell", {})
    origin, destination = buy.get("port") or {}, sale.get("port") or {}
    context = draft.get("source_context") or {}
    state = draft.get("status")
    status = (
        tr("Relevés examinés ; conditions à confirmer")
        if state == "conditional"
        else tr("Trajet non évaluable avec cette source")
        if state == "unavailable"
        else tr("Trajet refusé dans les conditions reçues")
        if state in {"refused", "impossible"}
        else tr("Évaluation partielle ; consulter les conditions par marchandise.")
        if state == "partial"
        else tr("Conditions de ce trajet en attente d'évaluation.")
    )
    source = (
        tr("Configuration du résultat : {0} · {1} · soute {2} t · équipement du {3}.").format(
            tr("configuration future") if packet.get("source_mode") == "role" else tr("choix de session"),
            context.get("ship_name") or model_name(context.get("ship_model")) or tr("inconnu"),
            _number(context.get("nominal_capacity")),
            _stamp(context.get("equipment_at")),
        )
        if context.get("source_kind") in {"session", "role"}
        else tr("Configuration du résultat : {0}.").format(
            tr("configuration future") if packet.get("source_mode") == "role" else tr("en attente de réception")
        )
    )
    groups = (
        tr("Premier achat : {0} → deuxième achat : {1} → vente : {2}.").format(
            _port_name(origin), _port_name(ordered_stops[1].get("port") or {}), _port_name(destination)
        )
        if two_origins
        else tr("Achat A : {0} → vente B : {1}.").format(_port_name(origin), _port_name(destination)),
        tr("{0} · {1}").format(
            ntr("{0} marchandise", "{0} marchandises", len(seed.commodity_keys)).format(len(seed.commodity_keys)),
            status,
        ),
        tr("Panier source · dernière vente reçue : {0}.").format(_stamp(seed.last_sale_at)),
        source,
        tr(
            "Deux achats dans leur ordre historique, puis vente ; étapes intermédiaires non reconstituées, "
            "quantités et rendement non calculés."
        )
        if two_origins
        else tr("Ports, marchandises et ordre repris du panier historique ; quantités et rendement non calculés."),
    )
    details: list[str] = []
    ports: list[PortAction] = []
    port_specs = (
        tuple(
            (
                "buy" if index < 2 else "sell",
                stop,
                stop.get("port") or {},
                history_route_stop_label(index),
                f"history_route_v2:{index}",
            )
            for index, stop in enumerate(ordered_stops)
        )
        if two_origins
        else (("buy", buy, origin, tr("Achat A"), None), ("sale", sale, destination, tr("Vente B"), None))
    )
    for side, stop, port, label, reference in port_specs:
        details.append(
            tr("{0} : {1} · compatibilité de l'aire {2} · fermé {3} · station du {4}.").format(
                label,
                _port_name(port),
                _truth(stop.get("pad_fit")),
                _truth(port.get("closed")),
                _stamp(port.get("station_at")),
            )
        )
        details.extend(_history_reasons(stop.get("reasons")))
        name = port.get("system_name")
        address, market = port.get("system_address"), port.get("market_id")
        if (
            type(address) is int
            and address > 0
            and type(market) is int
            and market > 0
            and isinstance(name, str)
            and name
        ):
            ports.append(
                PortAction(side, address, market, name, port.get("station_name") or tr("Port inconnu"), reference)
            )
    by_key = {line.get("commodity"): line for line in draft.get("lines", ())}
    for index, key in enumerate(seed.commodity_keys):
        line = by_key.get(key, {})
        purchase_label = history_route_stop_label(index) if two_origins else tr("Achat A")
        sale_label = tr("Vente") if two_origins else tr("Vente B")
        if any("\ud800" <= character <= "\udfff" for character in key):
            details.append(tr("Marchandise inconnue"))
        else:
            details.append(terms.term("commodity", key))
        for quote_key, side_label in (("purchase_quote", purchase_label), ("sale_quote", sale_label)):
            quote = line.get(quote_key) or {}
            details.append(
                (
                    tr("{0} : {1} Cr/t · stock relevé {2} t · relevé du {3}.")
                    if quote_key == "purchase_quote"
                    else tr("{0} : {1} Cr/t · demande relevée {2} t · relevé du {3}.")
                ).format(
                    side_label,
                    _number(quote.get("price")),
                    _number(quote.get("quantity")),
                    _stamp(quote.get("observed_at")),
                )
            )
        if line.get("commodity_identity"):
            details.extend(_rarity_details(line["commodity_identity"]))
        elif "commodity_identity" not in line:
            for side_label, rarity_key in ((purchase_label, "purchase_rarity"), (sale_label, "sale_rarity")):
                rarity = line.get(rarity_key) or {}
                details.append(
                    tr("{0} : rareté {1} · preuve du {2}.").format(
                        side_label, _truth(rarity.get("value")), _stamp(rarity.get("observed_at"))
                    )
                )
        details.extend(_history_reasons(line.get("reasons")))
    details.extend(_history_reasons(draft.get("reasons")))
    return Proposal(
        ("history_route", 2, seed)
        if two_origins
        else ("history_route", seed.basket_id, seed.origin_key, seed.sale_key, seed.commodity_keys),
        groups,
        tuple(details),
        tuple(ports),
    )


def _truth(value: Any) -> str:
    return tr("oui") if value is True else tr("non") if value is False else tr("inconnu")


def _station_status_detail(label: str, port: Mapping[str, Any]) -> str:
    """Describe the received status date once, without inferring the status."""
    facts = (
        label,
        port.get("max_pad") or tr("inconnu"),
        _truth(port.get("access")),
        _truth(port.get("legal")),
        _truth(port.get("closed")),
    )
    status_at = port.get("status_at")
    try:
        if not status_at:
            raise ValueError("No station status date")
        parse_timestamp(str(status_at)).astimezone(UTC)
    except ValueError:
        return tr("{0} : aire maximale {1} · accès {2} · légalité {3} · fermé {4} · date de l’état inconnue.").format(
            *facts
        )
    return tr("{0} : aire maximale {1} · accès {2} · légalité {3} · fermé {4} · état daté du {5}.").format(
        *facts, _stamp(status_at)
    )


def _jumps(value: int | None) -> str:
    if value is None:
        return tr("minimum géométrique inconnu")
    return ntr("minimum géométrique : {0} saut", "minimum géométrique : {0} sauts", value).format(_number(value))


def present(
    proposal: Mapping[str, Any],
    *,
    role_label: str | None = None,
    mode_label: str | None = None,
    mode_short: str | None = None,
    order_index: int = 0,
) -> Proposal:
    """Format only native values; zero, a loss and unknown remain distinct."""
    payload = proposal_payload(proposal)
    if payload is None:
        raise ValueError("Exactly one received circuit or basket is required")
    if payload[0] == "tour":
        return _present_tour(
            payload[1], role_label=role_label, mode_label=mode_label, mode_short=mode_short, order_index=order_index
        )
    if payload[0] == "basket":
        return _present_basket(payload[1], role_label=role_label, mode_label=mode_label, mode_short=mode_short)
    circuit = proposal["circuit"]
    base, buy = circuit["base"], circuit["buy_port"]
    context = circuit["source_context"]
    future = context.get("future_budget")
    legs = circuit.get("legs", ())
    declared = isinstance(future, Mapping) and any(isinstance(leg.get("declared_geometry"), Mapping) for leg in legs)
    limits, commercial = circuit["limits"], circuit["commercial"]
    evidence = circuit["evidence"]
    purchase, sale = evidence["purchase_quote"], evidence["sale_quote"]
    commodity = terms.term("commodity", purchase.get("commodity"))
    reasons = tuple(dict.fromkeys(tr(REASONS[code]) for code in circuit.get("reasons", ()) if code in REASONS))
    state = tr(STATUS.get(circuit.get("status"), STATUS["incomplete"]))
    condition = next((tr(word) for code, word in SHORT_CONDITIONS.items() if code in circuit.get("reasons", ())), "")
    scenario = (
        tr("Autre vaisseau : scénario futur de soute vide ; son chargement réel reste inconnu.")
        if context.get("scenario") in ("empty_hold_plan", "empty_hold_assumption")
        else tr("Chargement relevé le {0}.").format(_stamp(context.get("cargo_at")))
        if context.get("retained_cargo") is not None
        else tr("Chargement actuel inconnu ; aucune soute vide supposée.")
    )
    ship_name = context.get("ship_name") or context.get("ship_model") or tr("inconnu")
    ship_details = tr("Vaisseau du résultat : {0} · équipement du {1} · choix de session. {2}").format(
        ship_name,
        _stamp(context.get("equipment_at")),
        scenario,
    )
    limiting = ", ".join(tr(LIMITS[key]) for key in limits.get("limiting_factors", ()) if key in LIMITS)
    group1 = tr("{0} · bénéfice commercial : {1} Cr, non net · lot prévu : {2} t {3}.").format(
        state,
        _number(commercial.get("profit_credits")),
        _number(circuit.get("quantity")),
        commodity,
    )
    group2 = tr("B → A → B · base B : {0} · achat A : {1} · trajet initial vers B exclu.").format(
        _port_name(base),
        _port_name(buy),
    )
    group3 = tr("{0} AL géométriques · {1} · durée inconnue.").format(
        _number(circuit.get("total_distance_ly"), 1), _jumps(circuit.get("minimum_standard_jumps"))
    )
    if declared:
        efforts = [_declared_effort(leg.get("declared_geometry")) for leg in legs[:2]]
        efforts += [tr("non estimé")] * (2 - len(efforts))
        group3 = tr(
            "{0} AL géométriques · modèle à portée déclarée constante : "
            "aller {1}, retour {2} · route et durée inconnues."
        ).format(_number(circuit.get("total_distance_ly"), 1), *efforts)
    group4 = tr("Charge conservée : {0} t · plafond : {1} · stock daté, non garanti.").format(
        _number(context.get("retained_cargo")),
        limiting or tr("inconnu"),
    )
    short_scenario = (
        tr("scénario futur de soute vide")
        if context.get("scenario") in ("empty_hold_plan", "empty_hold_assumption")
        else tr("Chargement relevé")
        if context.get("retained_cargo") is not None
        else tr("Chargement actuel inconnu")
    )
    group5 = tr("Vaisseau du résultat : {0} · session · {1}").format(ship_name, short_scenario)
    if condition:
        group5 += " · " + condition
    group5 += "."
    details = [
        ship_details,
        tr("Rejoindre la base depuis ailleurs n'est pas inclus."),
        tr("Stock daté : allocation, disponibilité et répétition non garanties."),
        tr("Portée chargée, trajet, carburant et durée complète inconnus."),
        tr("Ce n'est pas un bénéfice net ; mérites et mérites/h inconnus."),
        tr("Bénéfice commercial conditionnel : {0} Cr · prix à confirmer.").format(
            _number(commercial.get("profit_credits")),
        ),
    ]
    if isinstance(future, Mapping):
        reserves = (future.get("reserves") or {}).get("value")
        title = role_label or tr("Configuration rare")
        mode = mode_short or mode_label or tr("mode inconnu")
        group1 = tr("{0} · bénéfice commercial non net : {1} Cr · lot prévu : {2} t {3}.").format(
            tr(SHORT_STATUS.get(circuit.get("status"), SHORT_STATUS["incomplete"])),
            _number(commercial.get("profit_credits")),
            _number(circuit.get("quantity")),
            commodity,
        )
        group1 += " " + (
            tr("Avant achat : au plus {0} t d'autres marchandises.").format(_number(reserves))
            if reserves is not None
            else tr("Préparation avant achat inconnue : réserves non établies.")
        )
        group4 = tr("Budget d'achat prévu : {0} t · charge et place actuelles inconnues.").format(
            _number(limits.get("future_purchase_budget")),
        )
        group5 = tr("Configuration du résultat : {0} · {1} · scénario futur.").format(title, mode)
        if condition:
            group5 += " " + condition + "."
        future_details = _future_details(context, role_label=role_label, mode_label=mode_label)
        future_details.append(state)
        details[0] = future_details[0]
        details[1:1] = future_details[1:]
    for index, leg in enumerate(legs):
        details.append(
            tr("{0} : {1} → {2} · charge : {3} t · distance géométrique : {4} AL · {5}.").format(
                tr("Aller B → A") if index == 0 else tr("Retour A → B"),
                _port_name(leg["departure"]),
                _port_name(leg["arrival"]),
                _number(leg.get("cargo_load")),
                _number(leg.get("distance_ly"), 1),
                _jumps(leg.get("minimum_standard_jumps")),
            )
        )
        if declared and isinstance(leg.get("declared_geometry"), Mapping):
            details.extend(_declared_details(leg))
    if declared:
        details.append(
            tr(
                "Boucle entière : minimum optimiste natif distinct {0} ; il ne tient pas compte de la charge future."
            ).format(_number(circuit.get("minimum_standard_jumps")))
        )
    details.extend(
        (
            tr("Après vente, charge conservée : {0} t.").format(_number(circuit.get("closing_load"))),
            tr("Soute totale : {0} t · place libre : {1} t · stock : {2} t · demande : {3} t ({4}).").format(
                _number(context.get("nominal_capacity")),
                _number(limits.get("free_space")),
                _number(limits.get("observed_stock")),
                _number(limits.get("observed_demand")),
                tr("plafond actif") if limits.get("demand_limits_sale") else tr("hors plafond"),
            ),
            (
                tr("Portée maximale de référence : {0} AL · donnée du {1}. Ce minimum n'est pas une route chargée.")
                if isinstance(future, Mapping)
                else tr("Portée maximale native : {0} AL · équipement du {1}. Ce minimum n'est pas une route chargée.")
            ).format(
                _number(context.get("reference_maximum_range"), 1),
                _stamp(context.get("equipment_at")),
            ),
            tr("Coût d'achat : {0} Cr · recette : {1} Cr · autres coûts inconnus.").format(
                _number(commercial.get("purchase_credits")), _number(commercial.get("sale_credits"))
            ),
        )
    )
    ports = []
    for side, port, quote in (("buy", buy, purchase), ("sale", base, sale)):
        label = tr("Achat A") if side == "buy" else tr("Vente B")
        details.append(
            tr("{0} : {1} · approche : {2} s.l. · station du {3} ({4}).").format(
                label,
                _port_name(port),
                _number(port.get("approach_ls"), 1),
                _stamp(port.get("station_at")),
                port.get("station_source") or tr("source inconnue"),
            )
        )
        details.append(
            tr("Prix {0} Cr/t · quantité relevée {1} t · relevé du {2} ({3}).").format(
                _number(quote.get("price")),
                _number(quote.get("quantity")),
                _stamp(quote.get("observed_at")),
                quote.get("source") or tr("source inconnue"),
            )
        )
        details.append(_station_status_detail(label, port))
        address, market_id, name = port.get("system_address"), port.get("market_id"), port.get("system_name")
        if type(address) is int and address > 0 and type(market_id) is int and isinstance(name, str) and name:
            ports.append(PortAction(side, address, market_id, name, port.get("station_name") or tr("Port inconnu")))
    rarity = evidence["rarity"]
    details.append(
        tr("Aire requise : {0} · source : {1}.").format(
            context.get("required_pad") or tr("inconnu"),
            tr("réglage de session") if context.get("required_pad_source") == "session_setting" else tr("inconnue"),
        )
    )
    details.extend(_rarity_details(rarity))
    details.extend(reasons)
    identity = (
        base.get("system_address"),
        base.get("market_id"),
        buy.get("system_address"),
        buy.get("market_id"),
        purchase.get("commodity"),
        purchase.get("observation_id"),
        sale.get("observation_id"),
    )
    return Proposal(identity, (group1, group2, group3, group4, group5), tuple(details), tuple(ports))


def _quote_identity(quote: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(
        quote.get(key) for key in ("observation_id", "commodity", "observed_at", "price", "quantity", "source")
    )


def _rarity_details(rarity: Mapping[str, Any]) -> list[str]:
    if rarity.get("status") == "catalogue":
        lines = [tr("Marchandise rare du catalogue EDCD/EDDI.")]
    else:
        count = len(rarity.get("snapshot_ids") or ())
        lines = [
            ntr("Rareté relevée le {0} · {1} source.", "Rareté relevée le {0} · {1} sources.", count).format(
                _stamp(rarity.get("observed_at")), _number(count)
            )
        ]
        if rarity.get("market_id") is not None:
            lines.append(tr("Marché du relevé de rareté : {0}.").format(rarity["market_id"]))
        lines.extend(
            tr("Référence de rareté : {0}.").format(_number(identity)) for identity in rarity.get("snapshot_ids") or ()
        )
        lines.extend(tr("Empreinte de source de rareté : {0}").format(digest) for digest in rarity.get("sha256s") or ())
    if rarity.get("conflicting_market_id") is not None:
        lines.append(
            tr("Relevé contraire au marché {0}, le {1}.").format(
                rarity["conflicting_market_id"], _stamp(rarity.get("conflicting_at"))
            )
        )
    return lines


def _cohort_proof_identity(lot: Mapping[str, Any]) -> tuple[Any, ...]:
    evidence, limits = lot.get("evidence") or {}, lot.get("limits") or {}
    rarity = evidence.get("rarity") or {}
    return (
        _quote_identity(evidence.get("purchase_quote") or {}),
        _quote_identity(evidence.get("sale_quote") or {}),
        rarity.get("observed_at"),
        tuple(rarity.get("snapshot_ids") or ()),
        tuple(rarity.get("sha256s") or ()),
        rarity.get("status"),
        rarity.get("value"),
        rarity.get("relation"),
        rarity.get("commodity"),
        rarity.get("market_id"),
        rarity.get("conflicting_report", False),
        rarity.get("conflicting_market_id"),
        rarity.get("conflicting_at"),
        limits.get("free_space"),
        limits.get("observed_stock"),
        limits.get("observed_demand"),
        limits.get("demand_limits_sale"),
        tuple(limits.get("limiting_factors") or ()),
        limits.get("future_purchase_budget"),
    )


def _present_basket(
    basket: Mapping[str, Any],
    *,
    role_label: str | None,
    mode_label: str | None,
    mode_short: str | None,
) -> Proposal:
    """Present the basket's own received proof, never a synthetic single-commodity circuit."""
    base, buy = basket["base"], basket["buy_port"]
    context = basket["source_context"]
    future = context.get("future_budget")
    lines = basket["lines"]
    commercial = basket["commercial"]
    legs = basket["legs"]
    omitted_unknown = basket["omitted_unknown_keys"]
    omitted_zero = basket["omitted_zero_keys"]
    partial = bool(omitted_unknown or omitted_zero)
    count = len(lines)
    state = tr(STATUS.get(basket.get("status"), STATUS["incomplete"]))
    status = (
        tr(SHORT_STATUS.get(basket.get("status"), SHORT_STATUS["incomplete"])) if isinstance(future, Mapping) else state
    )
    group1 = (
        ntr(
            "{0} · panier partiel prévu de {1} rare : {2} t · bénéfice commercial non net : {3} Cr.",
            "{0} · panier partiel prévu de {1} rares : {2} t · bénéfice commercial non net : {3} Cr.",
            count,
        )
        if partial
        else ntr(
            "{0} · panier prévu de {1} rare : {2} t · bénéfice commercial non net : {3} Cr.",
            "{0} · panier prévu de {1} rares : {2} t · bénéfice commercial non net : {3} Cr.",
            count,
        )
    ).format(status, _number(count), _number(basket.get("quantity_total")), _number(commercial.get("profit_credits")))
    allocation = basket.get("allocation")
    objective = allocation.get("objective") if isinstance(allocation, Mapping) else None
    cohort_adjusted = objective == "known_received_cohort_gross_trading_profit"
    adjusted = objective in ("known_pair_gross_trading_profit", "known_received_cohort_gross_trading_profit")
    incomplete_purchases = False
    if adjusted:
        group1 = tr("Panier ajusté automatiquement à la soute.") + " " + group1
    group2 = tr("B → A → B · base B : {0} · achat A : {1} · trajet initial vers B exclu.").format(
        _port_name(base), _port_name(buy)
    )
    declared = isinstance(future, Mapping) and any(isinstance(leg.get("declared_geometry"), Mapping) for leg in legs)
    group3 = tr("{0} AL géométriques · {1} · durée inconnue.").format(
        _number(basket.get("total_distance_ly"), 1), _jumps(basket.get("minimum_standard_jumps"))
    )
    if declared:
        efforts = [_declared_effort(leg.get("declared_geometry")) for leg in legs[:2]]
        efforts += [tr("non estimé")] * (2 - len(efforts))
        group3 = tr(
            "{0} AL géométriques · modèle à portée déclarée constante : "
            "aller {1}, retour {2} · route et durée inconnues."
        ).format(_number(basket.get("total_distance_ly"), 1), *efforts)
    group4 = tr("Charge conservée : {0} t · plafond : {1} · stock daté, non garanti.").format(
        _number(context.get("retained_cargo")), tr(LIMITS["free_space"])
    )
    scenario = (
        tr("Autre vaisseau : scénario futur de soute vide ; son chargement réel reste inconnu.")
        if context.get("scenario") in ("empty_hold_plan", "empty_hold_assumption")
        else tr("Chargement relevé le {0}.").format(_stamp(context.get("cargo_at")))
        if context.get("retained_cargo") is not None
        else tr("Chargement actuel inconnu ; aucune soute vide supposée.")
    )
    ship_name = context.get("ship_name") or context.get("ship_model") or tr("inconnu")
    source_details = tr("Vaisseau du résultat : {0} · équipement du {1} · choix de session. {2}").format(
        ship_name, _stamp(context.get("equipment_at")), scenario
    )
    short_scenario = (
        tr("scénario futur de soute vide")
        if context.get("scenario") in ("empty_hold_plan", "empty_hold_assumption")
        else tr("Chargement relevé")
        if context.get("retained_cargo") is not None
        else tr("Chargement actuel inconnu")
    )
    group5 = tr("Vaisseau du résultat : {0} · session · {1}").format(ship_name, short_scenario)
    condition = next((tr(word) for code, word in SHORT_CONDITIONS.items() if code in basket.get("reasons", ())), "")
    if condition:
        group5 += " · " + condition
    group5 += "."
    details = [source_details]
    if isinstance(future, Mapping):
        reserves = (future.get("reserves") or {}).get("value")
        group1 += " " + (
            tr("Avant achat : au plus {0} t d'autres marchandises.").format(_number(reserves))
            if reserves is not None
            else tr("Préparation avant achat inconnue : réserves non établies.")
        )
        group4 = tr("Budget d'achat prévu : {0} t · charge et place actuelles inconnues.").format(
            _number(basket.get("budget_limit"))
        )
        group5 = tr("Configuration du résultat : {0} · {1} · scénario futur.").format(
            role_label or tr("Configuration rare"), mode_short or mode_label or tr("mode inconnu")
        )
        if condition:
            group5 += " " + condition + "."
        details = _future_details(context, role_label=role_label, mode_label=mode_label)
        details.append(state)
    if adjusted:
        admitted_lines = (
            [line for line in lines if _count(line.get("quantity")) and line.get("quantity") > 0]
            if cohort_adjusted
            else lines
        )
        incomplete_purchases = cohort_adjusted and len(admitted_lines) != len(lines)
        quantities = [
            tr("{0} : {1} t").format(
                terms.term("commodity", line.get("commodity")),
                _number(line.get("quantity") if _count(line.get("quantity")) and line.get("quantity") else None),
            )
            for line in admitted_lines
        ]
        if cohort_adjusted:
            warning = (
                [tr("Liste des achats incomplète : quantité absente ou invalide.")] if incomplete_purchases else []
            )
            details = [tr("Achats prévus :"), *warning, *quantities, *details]
        if cohort_adjusted and len(quantities) > 3:
            additional = len(quantities) - 3
            quantities = quantities[:3] + [
                ntr(
                    "+ {0} autre achat prévu dans le détail", "+ {0} autres achats prévus dans le détail", additional
                ).format(_number(additional))
            ]
        if incomplete_purchases:
            group1 = tr("Panier ajusté : quantités et bénéfice non confirmés.")
            if isinstance(future, Mapping):
                group1 += " " + (
                    tr("Avant achat : au plus {0} t d'autres marchandises.").format(_number(reserves))
                    if reserves is not None
                    else tr("Préparation avant achat inconnue : réserves non établies.")
                )
        group1 += "\n" + " · ".join(quantities)
        if incomplete_purchases:
            group1 += "\n" + tr("Liste des achats incomplète : quantité absente ou invalide.")
    if not incomplete_purchases:
        details.extend(
            (
                tr("Budget commun du panier : {0} t · lot total prévu : {1} t.").format(
                    _number(basket.get("budget_limit")), _number(basket.get("quantity_total"))
                ),
                tr("Coût d'achat : {0} Cr · recette : {1} Cr · autres coûts inconnus.").format(
                    _number(commercial.get("purchase_credits")), _number(commercial.get("sale_credits"))
                ),
                tr("Bénéfice commercial conditionnel : {0} Cr · prix à confirmer.").format(
                    _number(commercial.get("profit_credits"))
                ),
            )
        )
    details.extend(
        (
            tr("Rejoindre la base depuis ailleurs n'est pas inclus."),
            tr("Stock daté : allocation, disponibilité et répétition non garanties."),
            tr("Portée chargée, trajet, carburant et durée complète inconnus."),
            tr("Ce n'est pas un bénéfice net ; mérites et mérites/h inconnus."),
        )
    )
    if cohort_adjusted:
        details.append(
            tr(
                "Répartition limitée aux offres datées admises de cette paire : bénéfice commercial non net, "
                "prix relevés supposés constants ; d'autres offres peuvent manquer faute de preuve."
            )
        )
    elif adjusted:
        details.append(
            tr("Répartition limitée à ces deux rares : bénéfice commercial non net, prix relevés supposés constants.")
        )
    allocated_maxima = {}
    if adjusted and isinstance(allocation.get("lots"), (tuple, list)):
        for lot in allocation["lots"]:
            if isinstance(lot, Mapping) and isinstance(lot.get("commodity"), str):
                allocated_maxima[lot["commodity"]] = lot.get("maximum_quantity")
    for line in lines:
        details.extend(
            _basket_line_details(
                line,
                allocated=adjusted,
                individual_maximum=allocated_maxima.get(line["commodity"]),
            )
        )
    if cohort_adjusted and isinstance(allocation.get("lots"), (tuple, list)):
        for lot in allocation["lots"]:
            if not isinstance(lot, Mapping) or lot.get("planned_quantity") != 0:
                continue
            evidence = lot.get("evidence") or {}
            purchase, sale = evidence.get("purchase_quote") or {}, evidence.get("sale_quote") or {}
            omission = ", ".join(
                tr(COHORT_OMISSIONS[code]) for code in lot.get("omission_reasons", ()) if code in COHORT_OMISSIONS
            ) or tr("inconnu")
            details.append(
                tr(
                    "{0} non acheté : {1} · plafond {2} t · marge {3} Cr/t · achat {4} Cr/t "
                    "du {5} ({6}, cote {7}) · vente {8} Cr/t du {9} ({10}, cote {11})."
                ).format(
                    terms.term("commodity", lot.get("commodity")),
                    omission,
                    _number(lot.get("maximum_quantity")),
                    _number(lot.get("unit_profit_credits")),
                    _number(purchase.get("price")),
                    _stamp(purchase.get("observed_at")),
                    purchase.get("source") or tr("source inconnue"),
                    _number(purchase.get("observation_id")),
                    _number(sale.get("price")),
                    _stamp(sale.get("observed_at")),
                    sale.get("source") or tr("source inconnue"),
                    _number(sale.get("observation_id")),
                )
            )
    for index, leg in enumerate(legs):
        details.append(
            tr("{0} : {1} → {2} · charge : {3} t · distance géométrique : {4} AL · {5}.").format(
                tr("Aller B → A") if index == 0 else tr("Retour A → B"),
                _port_name(leg["departure"]),
                _port_name(leg["arrival"]),
                _number(leg.get("cargo_load")),
                _number(leg.get("distance_ly"), 1),
                _jumps(leg.get("minimum_standard_jumps")),
            )
        )
        if declared and isinstance(leg.get("declared_geometry"), Mapping):
            details.extend(_declared_details(leg))
    if declared:
        details.append(
            tr(
                "Boucle entière : minimum optimiste natif distinct {0} ; il ne tient pas compte de la charge future."
            ).format(_number(basket.get("minimum_standard_jumps")))
        )
    details.append(tr("Après vente, charge conservée : {0} t.").format(_number(basket.get("closing_load"))))
    details.append(
        (
            tr("Portée maximale de référence : {0} AL · donnée du {1}. Ce minimum n'est pas une route chargée.")
            if isinstance(future, Mapping)
            else tr("Portée maximale native : {0} AL · équipement du {1}. Ce minimum n'est pas une route chargée.")
        ).format(_number(context.get("reference_maximum_range"), 1), _stamp(context.get("equipment_at")))
    )
    ports = []
    for side, port in (("buy", buy), ("sale", base)):
        label = tr("Achat A") if side == "buy" else tr("Vente B")
        details.append(
            tr("{0} : {1} · approche : {2} s.l. · station du {3} ({4}).").format(
                label,
                _port_name(port),
                _number(port.get("approach_ls"), 1),
                _stamp(port.get("station_at")),
                port.get("station_source") or tr("source inconnue"),
            )
        )
        details.append(_station_status_detail(label, port))
        address, market_id, name = port.get("system_address"), port.get("market_id"), port.get("system_name")
        if type(address) is int and address > 0 and type(market_id) is int and isinstance(name, str) and name:
            ports.append(PortAction(side, address, market_id, name, port.get("station_name") or tr("Port inconnu")))
    details.append(
        tr("Aire requise : {0} · source : {1}.").format(
            context.get("required_pad") or tr("inconnu"),
            tr("réglage de session") if context.get("required_pad_source") == "session_setting" else tr("inconnue"),
        )
    )
    if omitted_unknown:
        omitted_count = len(omitted_unknown)
        details.append(
            ntr(
                "{0} rare non incluse dans cette paire, lot inconnu : {1}.",
                "{0} rares non incluses dans cette paire, lots inconnus : {1}.",
                omitted_count,
            ).format(_number(omitted_count), ", ".join(terms.term("commodity", key) for key in omitted_unknown))
        )
    if omitted_zero:
        omitted_count = len(omitted_zero)
        details.append(
            ntr(
                "{0} rare non incluse dans cette paire, lot nul : {1}.",
                "{0} rares non incluses dans cette paire, lots nuls : {1}.",
                omitted_count,
            ).format(_number(omitted_count), ", ".join(terms.term("commodity", key) for key in omitted_zero))
        )
    identity = (
        "basket",
        base.get("system_address"),
        base.get("market_id"),
        buy.get("system_address"),
        buy.get("market_id"),
        tuple(
            (
                line["commodity"],
                line["quantity"],
                _quote_identity(line["evidence"]["purchase_quote"]),
                _quote_identity(line["evidence"]["sale_quote"]),
            )
            for line in lines
        ),
    )
    if cohort_adjusted:
        identity = (
            *identity,
            (
                "allocation",
                objective,
                tuple(
                    (
                        lot.get("commodity"),
                        lot.get("maximum_quantity"),
                        lot.get("planned_quantity"),
                        lot.get("unit_profit_credits"),
                        tuple(lot.get("omission_reasons") or ()),
                        _cohort_proof_identity(lot),
                    )
                    for lot in allocation.get("lots", ())
                    if isinstance(lot, Mapping)
                ),
            ),
        )
    elif adjusted:
        identity = (*identity, ("allocation", "known_pair_gross_trading_profit"))
    return Proposal(identity, (group1, group2, group3, group4, group5), tuple(details), tuple(ports))


def _basket_line_details(
    line: Mapping[str, Any],
    *,
    buy_label: str | None = None,
    allocated: bool = False,
    individual_maximum: Any = None,
) -> list[str]:
    """Keep every received commodity's limits and quote proofs with that commodity."""
    evidence, limits, commercial = line["evidence"], line["limits"], line["commercial"]
    limiting = ", ".join(tr(LIMITS[key]) for key in limits.get("limiting_factors", ()) if key in LIMITS)
    details = [
        tr("Rare du panier : {0} · lot prévu : {1} t.").format(
            terms.term("commodity", line["commodity"]), _number(line.get("quantity"))
        ),
    ]
    if allocated:
        details.append(
            tr("Limites de cette rare : stock {0} t · demande {1} t ({2}) · plafond individuel : {3} t ({4}).").format(
                _number(limits.get("observed_stock")),
                _number(limits.get("observed_demand")),
                tr("plafond actif") if limits.get("demand_limits_sale") else tr("hors plafond"),
                _number(individual_maximum),
                limiting or tr("inconnu"),
            )
        )
        details.append(
            tr("Quantité affectée au panier : {0} t · selon la soute et les marges reçues.").format(
                _number(line.get("quantity"))
            )
        )
    else:
        details.append(
            tr("Limites de cette rare : stock {0} t · demande {1} t ({2}) · plafond : {3}.").format(
                _number(limits.get("observed_stock")),
                _number(limits.get("observed_demand")),
                tr("plafond actif") if limits.get("demand_limits_sale") else tr("hors plafond"),
                limiting or tr("inconnu"),
            )
        )
    for side, quote in (("buy", evidence["purchase_quote"]), ("sale", evidence["sale_quote"])):
        details.append(
            tr("Référence de cote {0} : {1}.").format(
                (buy_label if buy_label is not None else tr("Achat A")) if side == "buy" else tr("Vente B"),
                _number(quote.get("observation_id")),
            )
        )
        details.append(
            tr("Prix {0} Cr/t · quantité relevée {1} t · relevé du {2} ({3}).").format(
                _number(quote.get("price")),
                _number(quote.get("quantity")),
                _stamp(quote.get("observed_at")),
                quote.get("source") or tr("source inconnue"),
            )
        )
    details.extend(
        (
            tr("Coût d'achat : {0} Cr · recette : {1} Cr · autres coûts inconnus.").format(
                _number(commercial.get("purchase_credits")), _number(commercial.get("sale_credits"))
            ),
            tr("Bénéfice commercial conditionnel : {0} Cr · prix à confirmer.").format(
                _number(commercial.get("profit_credits"))
            ),
        )
    )
    details.extend(_rarity_details(evidence["rarity"]))
    details.extend(dict.fromkeys(tr(REASONS[code]) for code in line.get("reasons", ()) if code in REASONS))
    return details


ROLE_FIELDS = {
    "model": N_("Modèle de la configuration"),
    "required_pad": N_("Aire requise par la configuration"),
    "maximum_jump_range": N_("Portée maximale de référence"),
    "empty_range": N_("Portée sans cargaison"),
    "loaded_range": N_("Portée en charge"),
    "reference_load": N_("Charge de référence"),
}


def _future_details(
    context: Mapping[str, Any],
    *,
    role_label: str | None = None,
    mode_label: str | None = None,
    three_legs: bool = False,
) -> list[str]:
    """Use the same received proof lines with a proposal or an empty search."""
    future = context.get("future_budget") or {}
    lines = [
        tr("Configuration du résultat : {0} · {1} · scénario futur.").format(
            role_label or tr("Configuration rare"), mode_label or tr("mode inconnu")
        ),
        tr(
            "Le budget d'achat ne prouve pas la place libre actuelle ; les réserves ne prouvent pas la masse embarquée."
        ),
        tr("Les charges réelles des trois tronçons et la charge après vente restent inconnues.")
        if three_legs
        else tr("Charges inconnues : R à l'aller, R + lot au retour, R après vente."),
        tr(
            "Avant achat, les autres marchandises doivent tenir dans les tonnes réservées ; "
            "cette préparation n'est pas observée."
        ),
    ]
    rejected_fields = {field for field, _proof in future.get("rejected_budget_evidence") or ()}
    for field, label in (("capacity", tr("Soute totale")), ("reserves", tr("Tonnes réservées"))):
        proof = future.get(field) or {}
        neutralized = (
            field in rejected_fields
            and proof.get("value") is None
            and proof.get("source") == "rejected_budget_evidence"
        )
        lines.extend(_budget_evidence(label, proof, source_hidden=neutralized))
    for field, proof in future.get("role_fields") or ():
        if field in ROLE_FIELDS:
            lines.extend(_budget_evidence(tr(ROLE_FIELDS[field]), proof, model=field == "model"))
    for field, proof in future.get("rejected_budget_evidence") or ():
        if field == "capacity":
            lines.extend(_budget_evidence(tr("Capacité non admise"), proof))
        elif field == "reserves":
            lines.extend(_budget_evidence(tr("Réserves non admises"), proof))
    return lines


def _budget_evidence(
    label: str,
    proof: Mapping[str, Any],
    *,
    model: bool = False,
    source_hidden: bool = False,
    explicit_unit: bool = False,
) -> list[str]:
    """Keep the role's value, provenance and date without borrowing a current observation."""
    value = proof.get("value")
    word = str(value) if isinstance(value, str) else _number(value, 1 if isinstance(value, float) else 0)
    if model:
        word = model_name(value) or tr("modèle inconnu")
    at = proof.get("at")
    try:
        if not at:
            raise ValueError("No evidence date")
        parse_timestamp(str(at))
    except ValueError:
        dated = tr("date inconnue")
    else:
        dated = tr("date {0}").format(_stamp(at))
    source = proof.get("source")
    sourced = tr("source {0}").format(source) if source and not source_hidden else tr("source inconnue")
    origin = proof.get("origin")
    origin_word = (
        i18n.interface().pgettext("rare-evidence-origin", "origine inconnue")
        if origin not in ORIGINS or origin == "unknown"
        else tr(ORIGINS[origin])
    )
    line = tr("{0} : {1} {2} · {3} · {4} · {5}.").format(
        label,
        word,
        tr("unité non précisée") if explicit_unit and proof.get("unit") is None else proof.get("unit") or "",
        origin_word,
        dated,
        sourced,
    )
    reference = proof.get("reference")
    lines = [line]
    if reference is not None and reference != () and reference != []:
        lines.append(tr("Référence de cette valeur : {0}").format(str(reference)))
    return lines


def _declared_effort(geometry: Mapping[str, Any] | None) -> str:
    """Read the received model result without qualifying or recomputing it."""
    value = geometry.get("estimated_jumps") if isinstance(geometry, Mapping) else None
    if not isinstance(geometry, Mapping) or geometry.get("status") != "conditional" or value is None:
        return tr("non estimé")
    return ntr("{0} saut estimé", "{0} sauts estimés", value).format(_number(value))


def _declared_details(leg: Mapping[str, Any]) -> list[str]:
    """Keep this leg's original bounds, reasons and proofs in the existing counted fold."""
    geometry = leg["declared_geometry"]
    lines = [
        tr("Modèle déclaré pour {0} → {1}").format(_port_name(leg["departure"]), _port_name(leg["arrival"])),
        tr("Distance droite : {0} AL · portée du modèle : {1} AL · {2}.").format(
            _number(leg.get("distance_ly"), 1),
            _number(geometry.get("range_ly"), 1),
            _declared_effort(geometry),
        ),
        tr("Ce modèle suppose une portée déclarée constante ; il ne calcule ni route, ni carburant, ni durée."),
        tr("Minimum optimiste natif distinct : {0} ; il ne tient pas compte de la charge future.").format(
            _number(leg.get("minimum_standard_jumps"))
        ),
    ]
    lower, upper = geometry.get("cargo_lower"), geometry.get("cargo_upper")
    lines.append(
        tr("Charge possible sous préparation : de {0} à {1} t ; charge réelle inconnue.").format(
            _number(lower), _number(upper)
        )
        if lower is not None and upper is not None
        else tr("Les bornes de chargement ne sont pas établies.")
    )
    basis = geometry.get("range_basis")
    if basis in DECLARED_BASES:
        lines.append(tr(DECLARED_BASES[basis]))
    if geometry.get("bounds_basis") == "capacity_upper_with_unknown_purchase":
        lines.append(tr("Borne large faute de lot connu ; l'achat doit rester dans le budget prévu."))
    for reason in geometry.get("reasons") or ():
        if reason in DECLARED_REASONS:
            word = tr(DECLARED_REASONS[reason])
            if word not in lines:
                lines.append(word)
    for field, proof in geometry.get("range_evidence") or ():
        if field in {"empty_range", "loaded_range", "reference_load"}:
            lines.extend(_budget_evidence(tr(ROLE_FIELDS[field]), proof, explicit_unit=True))
    return lines


def details_label(proposals: tuple[Proposal, ...], *, coverage_count: int = 0) -> str:
    """Count the received alternatives and the actual detail lines available."""
    if not proposals:
        return ntr("Couverture et limites · {0} ligne", "Couverture et limites · {0} lignes", coverage_count).format(
            _number(coverage_count)
        )
    alternatives = max(0, len(proposals) - 1)
    alternative_text = ntr("{0} alternative reçue", "{0} alternatives reçues", alternatives).format(
        _number(alternatives)
    )
    proofs = len(proposals[0].details) + coverage_count
    lines = ntr("{0} ligne de détail", "{0} lignes de détail", proofs).format(_number(proofs))
    if proposals[0].common_identity is not None:
        count = proposals[0].leg_count
        legs = ntr("{0} tronçon", "{0} tronçons", count).format(_number(count))
        return tr("Détails · {0} · {1} · {2}").format(legs, alternative_text, lines)
    return tr("Détails · 2 tronçons · {0} · {1}").format(alternative_text, lines)


def _present_tour(
    basket: Mapping[str, Any],
    *,
    role_label: str | None,
    mode_label: str | None,
    mode_short: str | None,
    order_index: int,
) -> Proposal:
    """Present the basket's own received proof, never a synthetic single-commodity circuit."""
    orders = basket["orders"]
    if type(order_index) is not int or not 0 <= order_index < len(orders) or len(orders) != 2:
        raise ValueError("An admitted purchase sequence index is required")
    base, stops = basket["base"], basket["stops"]
    order = orders[order_index]
    order_key = tuple(tuple(key) for key in order["buy_port_keys"])
    references = {
        (stop["port"]["system_address"], stop["port"]["market_id"]): f"A{index + 1}" for index, stop in enumerate(stops)
    }
    by_key = {(stop["port"]["system_address"], stop["port"]["market_id"]): stop["port"] for stop in stops}
    first, second = (by_key[key] for key in order_key)
    context = basket["source_context"]
    future = context.get("future_budget")
    lines = tuple(line for stop in stops for line in stop["lines"])
    commercial = basket["commercial"]
    legs = order["legs"]
    allocation = basket.get("allocation")
    objective = allocation.get("objective") if isinstance(allocation, Mapping) else None
    three_lots = objective == "known_three_lot_two_origin_gross_trading_profit"
    adjusted = objective == "known_two_origin_gross_trading_profit" or three_lots
    omitted_unknown = tuple(key for stop in stops for key in stop["omitted_unknown_keys"])
    omitted_zero = tuple(key for stop in stops for key in stop["omitted_zero_keys"])
    partial = bool(omitted_unknown or omitted_zero)
    count = len(lines)
    state = tr(STATUS.get(basket.get("status"), STATUS["incomplete"]))
    status = (
        tr(SHORT_STATUS.get(basket.get("status"), SHORT_STATUS["incomplete"])) if isinstance(future, Mapping) else state
    )
    group1 = (
        ntr(
            "{0} · panier partiel prévu de {1} rare : {2} t · bénéfice commercial non net : {3} Cr.",
            "{0} · panier partiel prévu de {1} rares : {2} t · bénéfice commercial non net : {3} Cr.",
            count,
        )
        if partial
        else ntr(
            "{0} · panier prévu de {1} rare : {2} t · bénéfice commercial non net : {3} Cr.",
            "{0} · panier prévu de {1} rares : {2} t · bénéfice commercial non net : {3} Cr.",
            count,
        )
    ).format(status, _number(count), _number(basket.get("quantity_total")), _number(commercial.get("profit_credits")))
    group2 = (
        tr("B : {0} → A1 : {1} → A2 : {2} → B · trajet initial exclu.")
        if order_index == 0
        else tr("B : {0} → A2 : {1} → A1 : {2} → B · trajet initial exclu.")
    ).format(*(port.get("station_name") or tr("Port inconnu") for port in (base, first, second)))
    declared = isinstance(future, Mapping) and any(isinstance(leg.get("declared_geometry"), Mapping) for leg in legs)
    group3 = tr("{0} AL géométriques · {1} · durée inconnue.").format(
        _number(basket.get("total_distance_ly"), 1), _jumps(basket.get("minimum_standard_jumps"))
    )
    if declared:
        efforts = [_declared_effort(leg.get("declared_geometry")) for leg in legs]
        group3 = tr(
            "{0} AL géométriques · modèle à portée déclarée constante, par tronçon : "
            "{1} ; {2} ; {3} · route et durée inconnues."
        ).format(_number(basket.get("total_distance_ly"), 1), *efforts)
    group4 = tr("Charge conservée : {0} t · plafond : {1} · stock daté, non garanti.").format(
        _number(context.get("retained_cargo")), tr(LIMITS["free_space"])
    )
    scenario = (
        tr("Autre vaisseau : scénario futur de soute vide ; son chargement réel reste inconnu.")
        if context.get("scenario") in ("empty_hold_plan", "empty_hold_assumption")
        else tr("Chargement relevé le {0}.").format(_stamp(context.get("cargo_at")))
        if context.get("retained_cargo") is not None
        else tr("Chargement actuel inconnu ; aucune soute vide supposée.")
    )
    ship_name = context.get("ship_name") or context.get("ship_model") or tr("inconnu")
    source_details = tr("Vaisseau du résultat : {0} · équipement du {1} · choix de session. {2}").format(
        ship_name, _stamp(context.get("equipment_at")), scenario
    )
    short_scenario = (
        tr("scénario futur de soute vide")
        if context.get("scenario") in ("empty_hold_plan", "empty_hold_assumption")
        else tr("Chargement relevé")
        if context.get("retained_cargo") is not None
        else tr("Chargement actuel inconnu")
    )
    group5 = tr("Vaisseau du résultat : {0} · session · {1}").format(ship_name, short_scenario)
    condition = next((tr(word) for code, word in SHORT_CONDITIONS.items() if code in basket.get("reasons", ())), "")
    if condition:
        group5 += " · " + condition
    group5 += "."
    details = [source_details]
    if isinstance(future, Mapping):
        reserves = (future.get("reserves") or {}).get("value")
        group1 += " " + (
            tr("Avant achat : au plus {0} t d'autres marchandises.").format(_number(reserves))
            if reserves is not None
            else tr("Préparation avant achat inconnue : réserves non établies.")
        )
        group4 = tr("Budget d'achat prévu : {0} t · charge et place actuelles inconnues.").format(
            _number(basket.get("budget_limit"))
        )
        group5 = tr("Configuration du résultat : {0} · {1} · scénario futur.").format(
            role_label or tr("Configuration rare"), mode_short or mode_label or tr("mode inconnu")
        )
        if condition:
            group5 += " " + condition + "."
        details = _future_details(context, role_label=role_label, mode_label=mode_label, three_legs=True)
        details.append(state)
    incomplete_purchases = False
    if adjusted:
        stops_by_key = {(stop["port"]["system_address"], stop["port"]["market_id"]): stop for stop in stops}
        admitted = [
            (references[key], stops_by_key[key], line)
            for key in order_key
            for stop in (stops_by_key[key],)
            for line in stop["lines"]
            if _count(line.get("quantity")) and line.get("quantity") > 0
        ]
        incomplete_purchases = len(admitted) != len(lines) or len(admitted) != (3 if three_lots else 2)
        purchases = [
            reference
            + " · "
            + tr("{0} : {1} t · {2}").format(
                terms.term("commodity", line.get("commodity")), _number(line.get("quantity")), _port_name(stop["port"])
            )
            for reference, stop, line in admitted
        ]
        warning = [tr("Liste des achats incomplète : quantité absente ou invalide.")] if incomplete_purchases else []
        details = [tr("Achats prévus :"), *warning, *purchases, *details]
        if incomplete_purchases:
            group1 = tr("Boucle ajustée : quantités et bénéfice non confirmés.")
            if isinstance(future, Mapping):
                group1 += " " + (
                    tr("Avant achat : au plus {0} t d'autres marchandises.").format(_number(reserves))
                    if reserves is not None
                    else tr("Préparation avant achat inconnue : réserves non établies.")
                )
        else:
            label = (
                tr("Boucle à deux ports ajustée à la soute.")
                if three_lots
                else tr("Boucle à deux achats ajustée à la soute.")
            )
            group1 = label + " " + group1
        group1 += "\n" + "\n".join(purchases)
        if warning:
            group1 += "\n" + warning[0]
    if not incomplete_purchases:
        details.extend(
            (
                tr("Budget commun du panier : {0} t · lot total prévu : {1} t.").format(
                    _number(basket.get("budget_limit")), _number(basket.get("quantity_total"))
                ),
                tr("Coût d'achat : {0} Cr · recette : {1} Cr · autres coûts inconnus.").format(
                    _number(commercial.get("purchase_credits")), _number(commercial.get("sale_credits"))
                ),
                tr("Bénéfice commercial conditionnel : {0} Cr · prix à confirmer.").format(
                    _number(commercial.get("profit_credits"))
                ),
            )
        )
    details.extend(
        (
            tr("Rejoindre la base depuis ailleurs n'est pas inclus."),
            tr("Stock daté : allocation, disponibilité et répétition non garanties."),
            tr("Portée chargée, trajet, carburant et durée complète inconnus."),
            tr("Ce n'est pas un bénéfice net ; mérites et mérites/h inconnus."),
        )
    )
    if adjusted:
        details.append(
            tr("Répartition de trois offres reçues · bénéfice commercial brut estimé, hors autres coûts.")
            if three_lots
            else tr(
                "Meilleur bénéfice commercial pour ces deux offres reçues aux prix relevés, "
                "sans les autres coûts ; quantités et disponibilité peuvent changer."
            )
        )
    allocated_maxima = (
        {
            lot.get("commodity"): lot.get("maximum_quantity")
            for lot in (allocation.get("lots") or ())
            if isinstance(lot, Mapping) and isinstance(lot.get("commodity"), str)
        }
        if adjusted
        else {}
    )
    for index, stop in enumerate(stops):
        reference = f"A{index + 1}"
        details.append(
            tr("Achat {0} : {1} · {2}.").format(
                reference,
                stop["port"].get("station_name") or tr("Port inconnu"),
                stop["port"].get("system_name") or tr("Système inconnu"),
            )
        )
        for line in stop["lines"]:
            details.extend(
                _basket_line_details(
                    line,
                    buy_label=reference,
                    allocated=adjusted,
                    individual_maximum=allocated_maxima.get(line["commodity"]),
                )
            )
        for field, family in (
            ("omitted_unknown_keys", "origin_unknown_omissions"),
            ("omitted_zero_keys", "origin_zero_omissions"),
        ):
            keys = stop[field]
            if keys:
                details.append(
                    _tour_count(family, len(keys), reference, ", ".join(terms.term("commodity", key) for key in keys))
                )
    for index, leg in enumerate(legs):
        details.append(
            tr("{0} : {1} → {2} · charge : {3} t · distance géométrique : {4} AL · {5}.").format(
                " → ".join(("B", references[order_key[0]], references[order_key[1]], "B")[index : index + 2]),
                _port_name(leg["departure"]),
                _port_name(leg["arrival"]),
                _number(leg.get("cargo_load")),
                _number(leg.get("distance_ly"), 1),
                _jumps(leg.get("minimum_standard_jumps")),
            )
        )
        if declared and isinstance(leg.get("declared_geometry"), Mapping):
            details.extend(_declared_details(leg))
    if declared:
        details.append(
            tr(
                "Boucle entière : minimum optimiste natif distinct {0} ; il ne tient pas compte de la charge future."
            ).format(_number(basket.get("minimum_standard_jumps")))
        )
    details.append(tr("Après vente, charge conservée : {0} t.").format(_number(basket.get("closing_load"))))
    details.append(
        (
            tr("Portée maximale de référence : {0} AL · donnée du {1}. Ce minimum n'est pas une route chargée.")
            if isinstance(future, Mapping)
            else tr("Portée maximale native : {0} AL · équipement du {1}. Ce minimum n'est pas une route chargée.")
        ).format(_number(context.get("reference_maximum_range"), 1), _stamp(context.get("equipment_at")))
    )
    ports = []
    for side, port, reference in (
        ("buy", stops[0]["port"], "A1"),
        ("buy", stops[1]["port"], "A2"),
        ("sale", base, "B"),
    ):
        label = reference if side == "buy" else tr("Vente B")
        details.append(
            tr("{0} : {1} · approche : {2} s.l. · station du {3} ({4}).").format(
                label,
                _port_name(port),
                _number(port.get("approach_ls"), 1),
                _stamp(port.get("station_at")),
                port.get("station_source") or tr("source inconnue"),
            )
        )
        details.append(_station_status_detail(label, port))
        address, market_id, name = port.get("system_address"), port.get("market_id"), port.get("system_name")
        if type(address) is int and address > 0 and type(market_id) is int and isinstance(name, str) and name:
            ports.append(
                PortAction(side, address, market_id, name, port.get("station_name") or tr("Port inconnu"), reference)
            )
    details.append(
        tr("Aire requise : {0} · source : {1}.").format(
            context.get("required_pad") or tr("inconnu"),
            tr("réglage de session") if context.get("required_pad_source") == "session_setting" else tr("inconnue"),
        )
    )
    details.append(_tour_count("orders", len(orders)))
    details.append(tr("Le choix d'ordre ne change ni le lot ni le budget."))
    common_packet = {key: value for key, value in basket.items() if key != "orders"}
    common = ("tour", rare_circuits._typed_fact_key(common_packet))
    identity = (common, rare_circuits._typed_fact_key(order))
    choices = tuple(
        (
            index,
            tuple(tuple(key) for key in item["buy_port_keys"]),
            tr("A1 puis A2") if index == 0 else tr("A2 puis A1"),
        )
        for index, item in enumerate(orders)
    )
    return Proposal(
        identity,
        (group1, group2, group3, group4, group5),
        tuple(details),
        tuple(ports),
        common,
        choices,
        order_key,
        len(legs),
    )


def _tour_count(family: str, count: int, *values: str) -> str:
    singular, plural = _TOUR_COUNT_FORMS[family]
    return ntr(singular, plural, count).format(_number(count), *values)


def _tour_coverage_lines(
    coverage: Mapping[str, Any], tour: Any, basket: Any, *, returned: int, basket_present: bool
) -> list[str]:
    """One global three-family summary; missing counts never turn into zero."""
    if not isinstance(tour, Mapping) or tour.get("scope") != "received_local_two_origin_pairs":
        return [tr(STATUS["incomplete"])]
    lines = []
    pair_fields = ("pair_limit", "pair_count", "pair_attempt_count", "pair_unexamined_count")
    limit, pairs, attempts, unexamined = (tour.get(field) for field in pair_fields)
    pair_consistent = (
        not all(_count(value) for value in (pairs, attempts, unexamined)) or pairs == attempts + unexamined
    ) and (not all(_count(value) for value in (attempts, limit)) or attempts <= limit)
    candidate, kept, omitted = (
        tour.get(field) for field in ("tour_candidate_count", "tour_retained_count", "tour_truncated_count")
    )
    population_consistent = not all(_count(value) for value in (candidate, kept, omitted)) or (
        candidate == kept + omitted
    )
    reasons = tour.get("assembly_reason_counts")
    reasons_valid = isinstance(reasons, Mapping) and all(
        key in TOUR_REASONS and _count(value) and value > 0 for key, value in reasons.items()
    )
    assembly_consistent = not (reasons_valid and _count(attempts) and _count(candidate)) or (
        attempts == candidate + sum(reasons.values())
    )
    incomplete = not (pair_consistent and population_consistent and assembly_consistent)
    conflict = isinstance(basket, Mapping) and any(
        _count(basket.get(key)) and _count(tour.get(key)) and basket[key] != tour[key]
        for key in ("combined_candidate_count", "combined_retained_count")
    )
    candidates = (
        coverage.get("proposal_count"),
        tour.get("same_port_candidate_count"),
        tour.get("tour_candidate_count"),
        tour.get("combined_candidate_count"),
    )
    if (
        not conflict
        and population_consistent
        and all(_count(value) for value in candidates)
        and sum(candidates[:3]) == candidates[3]
    ):
        singles, same, tours, total = candidates
        lines.append(
            _joined(
                (
                    ntr(
                        "{0} proposition individuelle calculée", "{0} propositions individuelles calculées", singles
                    ).format(_number(singles)),
                    _tour_count("same_port_candidates", same),
                    _tour_count("two_origin_candidates", tours),
                    ntr(
                        "{0} proposition au total avant sélection", "{0} propositions au total avant sélection", total
                    ).format(_number(total)),
                )
            )
        )
    else:
        incomplete = True
    retained = (
        tour.get("combined_retained_count"),
        tour.get("same_port_retained_count"),
        tour.get("tour_retained_count"),
    )
    if (
        not conflict
        and population_consistent
        and all(_count(value) for value in retained)
        and retained[0] == returned
        and sum(retained[1:]) <= retained[0] <= 5
    ):
        total, same, tours = retained
        lines.append(
            _joined(
                (
                    ntr("{0} proposition consultable", "{0} propositions consultables", total).format(_number(total)),
                    _tour_count("same_port_retained", same),
                    _tour_count("two_origin_retained", tours),
                )
            )
        )
    else:
        incomplete = True
    truncated = tour.get("tour_truncated_count")
    recovered = tour.get("allocation_recovered_count")
    allocation_retained = tour.get("allocation_retained_count")
    three_recovered = tour.get("allocation_three_lot_recovered_count")
    three_retained = tour.get("allocation_three_lot_retained_count")
    three_coverage = three_recovered is not None or three_retained is not None
    if recovered is not None or allocation_retained is not None:
        if (
            population_consistent
            and all(_count(value) for value in (recovered, allocation_retained, candidate, kept, truncated))
            and allocation_retained <= recovered <= candidate
            and allocation_retained <= kept
            and recovered - allocation_retained <= truncated
            and (
                not three_coverage
                or (
                    _count(three_recovered)
                    and _count(three_retained)
                    and 0 < three_recovered <= recovered
                    and three_retained <= min(three_recovered, allocation_retained)
                    and three_recovered - three_retained <= recovered - allocation_retained
                )
            )
        ):
            lines.append(
                (
                    ntr(
                        "{0} boucle complète hors soute a donné une alternative ajustée ; {1} dans la sélection.",
                        "{0} boucles complètes hors soute ont donné une alternative ajustée ; {1} dans la sélection.",
                        recovered,
                    )
                    if three_coverage
                    else ntr(
                        "{0} boucle complète hors soute a donné une alternative à deux achats ; {1} dans la sélection.",
                        "{0} boucles complètes hors soute ont donné une alternative à deux achats ; "
                        "{1} dans la sélection.",
                        recovered,
                    )
                ).format(_number(recovered), _number(allocation_retained))
            )
        else:
            incomplete = True
    elif three_coverage:
        incomplete = True
    if population_consistent and _count(truncated):
        lines.append(_tour_count("two_origin_not_selected", truncated))
    else:
        incomplete = True
    if basket_present:
        if isinstance(basket, Mapping) and basket.get("scope") == "received_local_pairs":
            same_truncated = basket.get("basket_truncated_count")
            if _count(same_truncated):
                lines.append(_tour_count("same_port_not_selected", same_truncated))
            else:
                incomplete = True
        else:
            incomplete = True
    lines.append(tr("Les paires de ports d'achat sont comptées séparément pour chaque base de vente."))
    for field, family in (
        ("pair_limit", "pair_limit"),
        ("pair_count", "pair_count"),
        ("pair_attempt_count", "pair_attempts"),
        ("pair_unexamined_count", "pair_unexamined"),
    ):
        count = tour.get(field)
        if pair_consistent and assembly_consistent and _count(count):
            lines.append(_tour_count(family, count))
        else:
            incomplete = True
    for group, labels, family, required in (
        (tour, TOUR_REASONS, "two_origin_refusal", True),
        (basket, BASKET_REASONS, "same_port_refusal", basket_present),
    ):
        if not required or (family == "two_origin_refusal" and not assembly_consistent):
            continue
        counts = group.get("assembly_reason_counts") if isinstance(group, Mapping) else None
        if not isinstance(counts, Mapping) or any(
            key not in labels or not _count(value) or value == 0 for key, value in counts.items()
        ):
            incomplete = True
            continue
        for key, count in counts.items():
            singular, plural = _TOUR_COUNT_FORMS[family]
            lines.append(ntr(singular, plural, count).format(tr(labels[key]), _number(count)))
    if incomplete:
        lines.append(tr(STATUS["incomplete"]))
    return lines
