# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Present personal activity references and their conditional use without scoring."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

from emerit import combat_present, i18n, rare_cycle_counts, sheet
from emerit.catalog import ship_name
from emerit.combat_present import _date_key, _duration, _number, _stamp
from emerit.i18n import N_, Lang, ntr, tr

DETAIL_KEY = "activities:local"
BASKET_DETAIL_KEY = DETAIL_KEY + ":basket"
REASONS = {
    "scenario_context_changed": N_("Le contexte a changé ; l'évaluation reprendra avec la prochaine fiche reçue."),
    "reader_failed": N_("Lecture locale impossible."),
    "no_local_observations": N_("Pas encore mesuré"),
    "local_typed_cz_not_observed": N_("Aucune zone de conflit Powerplay identifiée dans les passages reçus ici."),
    "powerplay_context_unknown": N_("État Powerplay actuel inconnu."),
    "effect_ineligible": N_("La règle ne prévoit pas de mérites pour cette activité dans cet état Powerplay."),
    "stronghold_carrier_blocks": N_("{0} empêche cette activité ici."),
    "market_closed": N_("Marché fermé."),
    "market_open_unknown": N_("Ouverture du marché à confirmer."),
    "pad_incompatible": N_("Le vaisseau ne peut pas se poser à ce marché."),
    "pad_fits_unknown": N_("Accès du vaisseau au marché à confirmer."),
    "illegal_cargo": N_("Marchandise illégale dans ce contexte."),
    "legality_unknown": N_("Légalité de la marchandise à confirmer."),
    "activity_rule_unavailable": N_("Règle de cette activité indisponible."),
    "rare_activity_eligibility_unknown": N_("L'éligibilité de cette activité reste inconnue."),
    "rare_acquisition_power_not_observed": N_("Ta puissance ne figure pas parmi les puissances reçues ici."),
    "current_loadout_unknown": N_("Équipement de transport actuel inconnu."),
    "ship_context_changed": N_("Le vaisseau ou son équipement de transport a changé."),
    "capacity_unknown": N_("Capacité de soute actuelle inconnue."),
    "lot_exceeds_capacity": N_("Le lot observé dépasse la capacité de soute actuelle."),
    "payment_context_changed": N_("Les conditions de paiement ont changé."),
    "complete_cycle_rate_unknown": N_("Aucune boucle complète ne permet de mesurer la cadence horaire."),
    "payment_total_incomplete": N_("Certains paiements restent inconnus ; le total est incomplet."),
    "payment_unmeasured": N_("Paiement non mesuré."),
    "payment_branch_not_exclusive": N_("Le paiement associé ne prouve pas une origine exclusivement rare."),
    "rarity_unknown": N_("Rareté non établie par un relevé de marché."),
    "rarity_observed_after": N_("Rareté observée après la vente."),
    "origin_unknown": N_("Marché d'origine inconnu."),
    "from_carrier": N_("Lot acheté à un carrier."),
    "carrier_origin_unknown": N_("Origine hors carrier à confirmer."),
    "concurrent_payment_sources": N_("Plusieurs activités peuvent expliquer le paiement."),
    "shared_payment_identity": N_("Paiement partagé entre plusieurs ventes ; aucun double comptage."),
    "cycle_events_missing": N_("Événements de boucle manquants."),
    "cycle_context_changed": N_("Contexte modifié pendant la boucle."),
    "cycle_interrupted": N_("Boucle interrompue par une fin de session ou une reconnexion."),
    "cycle_origin_unknown": N_("Retour au marché d'origine non établi."),
    "cycle_docking_missing": N_("Trajets ou passages au marché incomplets."),
    "incidental_time_included": N_("Trajets, attente et autres temps intermédiaires compris."),
    "invalid_duration": N_("Durée invalide."),
    "coverage_incomplete": N_("Historique reçu incomplet."),
    "known_context_difference": N_("Les conditions actuelles diffèrent des passages observés."),
    "comparison_context_unknown": N_("Certaines conditions actuelles restent inconnues."),
    "historical_cycle_difference": N_("Le repère provient d'un autre cycle Powerplay."),
    "exclusive_combat_payment_unknown": N_("L'origine exclusivement combat des gains reste inconnue."),
    "weekly_exclusion_not_proven": N_("D'autres gains ponctuels peuvent rester compris."),
    "probable_assignment_excluded": N_("Récompense ponctuelle probable retirée du rendement."),
    "noncombat_candidate_excluded": N_("Gains probablement liés à une autre activité retirés du rendement."),
    "some_payments_not_observed": N_("Certains passages n'ont pas de paiement observé."),
    "partial_passages_not_in_rate": N_("Passages incomplets exclus de la cadence horaire."),
    "competing_payment_sources": N_("Plusieurs origines possibles pour certains gains."),
    "unattributed_payments": N_("Certains gains n'ont pas d'origine identifiée."),
    "historical_power_context_unconfirmed": N_("Puissance historique non confirmée par les journaux."),
    "current_equipment_unknown": N_("Équipement de combat actuel inconnu."),
    "nominal_dps_partial": N_("DPS nominal reçu partiel ; DPS soutenu et appliqué inconnus."),
    "synthesis_effect_not_modelled": N_("Effet d'une synthèse non modélisé."),
    "complete_duration_unknown": N_("Durée complète inconnue."),
    "payment_not_observed": N_("Paiement non observé."),
    "selected_gain_unreconciled": N_("Gains sélectionnés non rapprochés avec le compteur."),
    "selected_merit_amount_invalid": N_("Montant de mérites invalide."),
    "selected_rate_not_representable": N_("Cadence non représentable."),
    "numeric_result_unrepresentable": N_("Résultat numérique non représentable."),
    "consulted_system_unknown": N_("Système consulté inconnu."),
    "requested_power_unknown": N_("Puissance du joueur inconnue."),
    "current_activity_family_mismatch": N_("Le mode actuel ne correspond pas à cette activité."),
    "current_power_mismatch": N_("La puissance actuelle diffère de celle du repère."),
    "player_power_not_in_observed_powers": N_("La puissance du joueur ne participe pas au conflit observé."),
    "no_offensive_weapons": N_("Le vaisseau retenu n'a pas d'arme offensive."),
    "confirm_current_typed_zone": N_("Présence d'une zone de conflit Powerplay actuelle à confirmer."),
    "confirm_chosen_camp": N_("Camp choisi à confirmer."),
    "confirm_local_power_context": N_("Puissances du conflit actuel à confirmer."),
    "confirm_observed_context": N_("Même contexte de combat et même équipement à confirmer."),
    "confirm_cycle_stability": N_("Stabilité des conditions entre cycles à confirmer."),
    "event_limit_reached": N_("Limite de lecture des événements atteinte."),
    "event_limit": N_("Limite de lecture des événements atteinte."),
    "sale_limit": N_("Limite de lecture des ventes atteinte."),
    "cycle_limit": N_("Limite de lecture des boucles atteinte."),
    "provenance_limit": N_("Limite de lecture des preuves atteinte."),
    "invalid_events_observed": N_("Certains événements sont invalides."),
    "invalid_event_metadata": N_("Certains événements sont invalides."),
    "invalid_or_duplicate_sale_identity": N_("Certaines ventes sont invalides ou dupliquées."),
    "duplicate_event_identity": N_("Événements dupliqués écartés."),
    "invalid_payload": N_("Certaines données d'événements sont illisibles."),
    "counter_notifications_invalid": N_("Certaines notifications de compteur sont invalides."),
    "invalid_payment_notification": N_("Notification de paiement invalide."),
    "payment_notification_outside_window": N_("Notification de paiement hors de la période lue."),
    "association_limit_reached": N_("Rapprochement des paiements incomplet."),
    "payload_budget_exceeded": N_("Limite de lecture des données atteinte."),
    "counter_block_limit_reached": N_("Limite de rapprochement des compteurs atteinte."),
    "assignment_context_incomplete": N_("Contexte des missions ponctuelles incomplet."),
    "counter_reconciliation_incomplete": N_("Compteurs de mérites non entièrement rapprochés."),
    "retention_replay_not_confirmed": N_("Relecture des anciens événements non confirmée."),
    "retention_coverage_unknown": N_("Couverture des anciens événements inconnue."),
    "history_clipped": N_("Historique limité à la période indiquée."),
    "counter_anchor_incomplete": N_("Point de départ du compteur incomplet."),
    "origin_same_system": N_("Lot acheté dans ce système : aucun mérite rare prévu à la revente ici."),
    "squadron_bonus_unknown": N_("Avantage d'escadron inconnu ; son effet n'est pas isolé dans les observations."),
    "context_seed_limit": N_("Contexte ancien trop dense ; équipement de départ non confirmé."),
    "payment_identity_conflict": N_("Montants contradictoires pour un même paiement ; sous-total incomplet."),
    "rarity_budget_exhausted": N_("Limite de lecture des relevés de rareté atteinte."),
    "rarity_invalid": N_("Relevé de rareté illisible ou invalide."),
    "rarity_conflict": N_("Relevés de rareté contradictoires."),
    "basket_sale_exceeds_remainder": N_("La vente reçue dépasse le reliquat suivi."),
    "basket_inventory_mismatch": N_("L'inventaire reçu ne correspond pas aux quantités suivies."),
    "basket_multiple_purchases_same_commodity": N_(
        "Plusieurs achats de la même marchandise dépassent le suivi à un seul achat."
    ),
    "basket_purchase_after_sales_started": N_(
        "Un nouvel achat après le début des ventes interrompt le suivi du panier."
    ),
    "basket_multiple_origins": N_(
        "Les achats dans ces ports dépassent le suivi admis : deux origines, "
        "une marchandise distincte achetée une fois dans chacune."
    ),
    "basket_multi_origin_cycle_outside_scope": N_(
        "Le panier à plusieurs origines ne fournit pas de durée de tournée ni de cadence horaire."
    ),
    "basket_cargo_provenance_interrupted": N_(
        "Un mouvement de cargaison autre qu'un achat ou une vente interrompt le suivi."
    ),
    "basket_initial_absence_unproven": N_("L'absence initiale de cette marchandise n'est pas établie."),
    "chronological_order_ambiguous": N_("L'ordre des événements ne peut pas être établi à dates égales."),
    "initial_context_unqualified": N_("Contexte initial insuffisamment établi."),
    "basket_quantity_remaining": N_("Les ventes reçues ne couvrent pas toutes les quantités achetées."),
    "stock_prefix_incomplete": N_(
        "Les mouvements entre l'inventaire de départ et le premier achat ne sont pas tous établis."
    ),
    "stock_context_unqualified": N_("Le contexte de conservation n'est pas entièrement établi."),
    "stock_movement_unknown": N_("L'effet de certains mouvements sur la soute est inconnu."),
    "stock_negative_quantity": N_("Les mouvements reçus conduisent à une quantité négative."),
    "stock_inventory_unqualified": N_("L'inventaire de contrôle n'est pas établi."),
    "stock_inventory_contradiction": N_("Un inventaire reçu contredit la conservation des quantités."),
    "stock_observation_stale": N_("Aucun inventaire ne contrôle les derniers mouvements reçus."),
    "stock_lot_allocation_unproven": N_("La répartition des ventes entre les achats n'est pas prouvée."),
    "transfer_lot_origin_unproven": N_("Le transfert n'identifie pas le lot d'achat concerné."),
    "source_compartment_unknown": N_("La soute d'origine de cette entrée n'est pas identifiée."),
    "payment_reference_missing": N_("Certaines ventes n'ont pas de référence de paiement reçue."),
    "payment_external_reference": N_("Une référence de paiement est aussi liée à une vente extérieure au panier."),
    "concurrent_source_present": N_(
        "Une autre activité peut expliquer le paiement ; un lien extérieur au panier n'est pas établi."
    ),
    "payment_amount_unrepresentable": N_("Le total des montants reçus ne peut pas être représenté."),
    "payment_envelope_incomplete": N_("La période reçue ne couvre pas toute la fenêtre de paiement."),
    "payment_chain_incomplete": N_("La suite des notifications de paiement n'est pas entièrement reçue."),
    "payment_membership_incomplete": N_("Les ventes et leurs références ne sont pas entièrement établies."),
    "payment_context_incomplete": N_("Le contexte des ventes et de leurs paiements n'est pas entièrement établi."),
    "union_event_limit": N_("La limite de lecture empêche de vérifier les autres sources de paiement."),
    "union_payload_budget_exceeded": N_("La limite de données empêche de vérifier les autres sources de paiement."),
    "union_provenance_limit": N_("La limite de preuves empêche de vérifier le total des paiements."),
}


def _reasons(codes: Sequence[str], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    """Keep unknown future qualifiers visible without displaying internal keys."""
    tr = i18n.tr if lang is None else lang.tr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    words = [
        tr(REASONS[reason]).format(
            sheet.marked_term("item", "stronghold_carrier")
            if lang is None
            else sheet.marked_term("item", "stronghold_carrier", code)
        )
        if reason == "stronghold_carrier_blocks"
        else tr(REASONS[reason])
        for reason in dict.fromkeys(codes)
        if reason in REASONS
    ]
    if any(code not in REASONS for code in codes):
        words.append(tr("D'autres limites de couverture ou de contexte sont présentes dans le détail."))
    return " ".join(dict.fromkeys(words))


def _rare_group(data: Mapping[str, Any]) -> Mapping[str, Any]:
    """Use the domain's selected reference, never choose the highest rate here."""
    raw = data.get("groups")
    if not isinstance(raw, (list, tuple)):
        return {}
    groups = [
        group for group in raw[: rare_cycle_counts.MAX_RECORDS] if isinstance(group, Mapping) and "group_id" in group
    ]
    proposal = data.get("proposal")
    identity = proposal.get("group_id") if isinstance(proposal, Mapping) else None
    return next((group for group in groups if group.get("group_id") == identity), groups[0] if groups else {})


def _rare_row(data: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> list[str]:
    tr = i18n.tr if lang is None else lang.tr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    duration = _duration if lang is None else partial(_duration, lang=lang)
    reason_words = _reasons if lang is None else partial(_reasons, lang=lang, terms_code=code)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    group = _rare_group(data)
    proposal = data.get("proposal") or {}
    eligibility = data.get("eligibility") or {}
    eligible = eligibility.get("effect_eligibility") == "eligible" and eligibility.get("status") != "blocked"
    current = proposal.get("merits_per_hour") if eligible else None
    historical = group.get("observed_merits_per_hour")
    value = (current if current is not None else historical) if eligible else None
    kind = tr("Estimation conditionnelle") if current is not None else tr("Repère historique")
    if not group and not eligible:
        kind = tr("Évaluation des conditions")
    if {"reader_failed", "scenario_context_changed"}.intersection(data.get("reason_codes", [])):
        kind = tr("Repère historique non actualisé")
    reasons = [
        *data.get("reason_codes", []),
        *((data.get("eligibility") or {}).get("reasons") or []),
        *proposal.get("reasons", []),
        *group.get("limitations", []),
    ]
    explanation = kind + " · " + stamp(group.get("last_at")) + ". "
    if group:
        explanation += marked("commodity", group.get("commodity") or "?") + " · "
        explanation += (
            tr("{0} → {1}.").format(
                group.get("source_station") or tr("marché d'origine inconnu"),
                group.get("sale_station") or tr("marché de vente inconnu"),
            )
            + " "
        )
        explanation += (
            tr("{0} ventes · {1} boucles complètes · {2}.").format(
                number(group.get("lot_count")),
                number(group.get("cycle_count")),
                duration(group.get("complete_seconds")),
            )
            + " "
        )
        explanation += (
            tr("Lot observé : {0} t · {1} mérites/lot · {2} mérites/t.").format(
                number(group.get("quantity")),
                number(group.get("observed_merits_per_lot")),
                number(group.get("observed_merits_per_ton"), 1),
            )
            + " "
        )
    if proposal.get("status") == "blocked":
        explanation += tr("Conditions incompatibles") + ". "
    explanation += reason_words(reasons) or tr("Pas encore mesuré")
    if current is not None:
        explanation += " " + tr("À lot, prix, trajet, disponibilité à l'achat et conditions de paiement identiques.")
    if "reader_failed" in data.get("reason_codes", []):
        explanation += " " + tr("Le calcul local reprendra à la prochaine mise à jour de la fiche.")
    return [
        marked("activity", "sell_rare_goods"),
        "≈ " + number(value)
        if value is not None
        else tr("Aucune proposition actuelle")
        if not eligible
        else tr("Cadence inconnue")
        if group
        else tr("Pas encore mesuré"),
        tr("limitée") if value is not None else tr("inconnue"),
        explanation,
    ]


def _combat_row(data: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None) -> list[str]:
    tr = i18n.tr if lang is None else lang.tr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    duration = _duration if lang is None else partial(_duration, lang=lang)
    reason_words = _reasons if lang is None else partial(_reasons, lang=lang, terms_code=code)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    current = data.get("current_estimate") or {}
    reference = data.get("historical_reference") or {}
    sample = data.get("sample") or {}
    value = current.get("value") if current.get("value") is not None else reference.get("value")
    kind = tr("Estimation conditionnelle") if current.get("value") is not None else tr("Repère historique")
    if {"reader_failed", "scenario_context_changed"}.intersection(data.get("reason_codes", [])):
        kind = tr("Repère historique non actualisé")
    explanation = kind + " · " + stamp(sample.get("last_complete_at") or sample.get("last_at")) + ". "
    explanation += (
        tr("{0} passages complets · {1} incomplets · {2} sans récompense · {3} en zone.").format(
            number(sample.get("complete_count")),
            number(sample.get("partial_count")),
            number(sample.get("zero_reward_count")),
            duration(sample.get("duration_seconds")),
        )
        + " "
    )
    if data.get("eligibility") == "unavailable" or current.get("context_fit") == "different":
        explanation += tr("Conditions incompatibles") + ". "
    else:
        explanation += tr("À confirmer sur place") + ". "
    context = reference.get("context") or {}
    explanation += (
        tr("Mode {0} · équipe {1} · camp {2}.").format(
            context.get("social_mode") or tr("inconnu"),
            tr(combat_present.STATE_WORDS.get(context.get("team_state"), N_("inconnue"))),
            context.get("camp") or tr("inconnu"),
        )
        + " "
    )
    explanation += reason_words([*data.get("conditions", []), *data.get("reason_codes", [])])
    if "reader_failed" in data.get("reason_codes", []):
        explanation += " " + tr("Le calcul local reprendra à la prochaine mise à jour de la fiche.")
    return [
        marked("activity", "powerplay_cz"),
        "≈ " + number(value)
        if value is not None
        else tr("Cadence inconnue")
        if sample.get("complete_count") or sample.get("partial_count")
        else tr("Pas encore mesuré"),
        tr("limitée") if value is not None else tr("inconnue"),
        explanation,
    ]


def rows(
    data: Sequence[Mapping[str, Any]],
    *,
    evaluations: Sequence[Mapping[str, Any]] = (),
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[list[str]]:
    """Present local evaluations with rare-goods and combat references, independently of ranking."""
    tr = i18n.tr if lang is None else lang.tr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    by_key = {item["activity_key"]: item for item in data}
    references = (
        [
            _rare_row(by_key["sell_rare_goods"], lang=lang, terms_code=code),
            _combat_row(by_key["powerplay_cz"], lang=lang, terms_code=code),
        ]
        if by_key
        else []
    )
    if not evaluations:
        return references
    from emerit import activity_scenario_present

    previous = dict(zip(("sell_rare_goods", "powerplay_cz"), references, strict=bool(references)))
    result = []
    for evaluation in evaluations:
        family = evaluation["activity_key"]
        figure, source, decision = activity_scenario_present.summary(evaluation, lang=lang, terms_code=code)
        automatic = evaluation.get("automatic") or {}
        forecast = automatic.get("forecast") or {}
        conditions = evaluation.get("conditions") or {}
        if family == "sell_rare_goods" and (
            activity_scenario_present.admitted_remote(evaluation) is not None
            or activity_scenario_present.admitted_remote_first(evaluation) is not None
            or activity_scenario_present.admitted_remote_unestimated(evaluation) is not None
            or activity_scenario_present.admitted_remote_purchase(evaluation) is not None
            or activity_scenario_present.admitted_remote_empty(evaluation)
            or activity_scenario_present.admitted_role_budget_refusal(evaluation) is not None
        ):
            result.append([marked("activity", family), figure, source, decision])
            continue
        if (
            family == "sell_rare_goods"
            and not evaluation.get("scenario")
            and not automatic.get("stale")
            and forecast.get("status") == "conditional"
            and forecast.get("duration_seconds") is not None
            and conditions.get("rare_eligibility") == "eligible"
            and conditions.get("status") != "blocked"
        ):
            # Historical cycle qualifications remain in their existing detail;
            # they do not describe this separate prospective duration.
            result.append([marked("activity", family), figure, source, decision])
            continue
        old = previous.get(family)
        value = figure
        if old is not None:
            native = by_key[family]
            current_conditions = evaluation.get("conditions") or {}
            if family == "sell_rare_goods" and (
                current_conditions.get("rare_eligibility") != "eligible"
                or current_conditions.get("status") == "blocked"
            ):
                group = _rare_group(native)
                if group:
                    source += " · " + tr("Repère historique")
                    decision += " " + tr("Repère historique") + " · " + stamp(group.get("last_at")) + "."
                result.append([marked("activity", family), figure, source, decision])
                continue
            if family == "sell_rare_goods":
                group = _rare_group(native)
                current_rate = (native.get("proposal") or {}).get("merits_per_hour")
                historical_rate = group.get("observed_merits_per_hour")
            else:
                current_rate = (native.get("current_estimate") or {}).get("value")
                historical_rate = (native.get("historical_reference") or {}).get("value")
            has_rate = current_rate is not None or historical_rate is not None
            scenario = evaluation.get("scenario") or {}
            if scenario and (scenario.get("conditions") or {}).get("status") == "blocked":
                from copy import deepcopy

                historical = deepcopy(native)
                if family == "sell_rare_goods":
                    historical.setdefault("proposal", {})["merits_per_hour"] = None
                    old = _rare_row(historical, lang=lang, terms_code=code)
                else:
                    historical.setdefault("current_estimate", {})["value"] = None
                    old = _combat_row(historical, lang=lang, terms_code=code)
                has_rate = historical_rate is not None
            if not scenario and has_rate and "automatic" not in evaluation:
                value = old[1]
            elif has_rate and "automatic" not in evaluation:
                value += " · " + tr("Repère personnel : {0} mérites/h").format(old[1])
            elif has_rate and historical_rate is not None:
                decision += " " + tr("Repère personnel : {0} mérites/h").format(number(historical_rate))
            source += " · " + tr("Repère personnel") if has_rate else ""
            decision += " " + old[3]
        result.append([marked("activity", family), value, source, decision])
    return result


def _rare_details(
    data: Mapping[str, Any], section: sheet.Section, *, lang: Lang | None = None, terms_code: str | None = None
) -> None:
    """Keep dated lots, cycle boundaries and alternatives, including unknowns."""
    tr = i18n.tr if lang is None else lang.tr
    ntr = i18n.ntr if lang is None else lang.ntr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    duration = _duration if lang is None else partial(_duration, lang=lang)
    reasons = _reasons if lang is None else partial(_reasons, lang=lang, terms_code=code)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    damaged = False
    remaining_ids = rare_cycle_counts.MAX_REFERENCES

    def text_or(value: Any, fallback: str) -> str:
        nonlocal damaged
        if value is None or value == "":
            return fallback
        if type(value) is not str:
            damaged = True
            return fallback
        return value

    def safe_duration(value: Any) -> str:
        nonlocal damaged
        if value is None:
            return duration(None)
        try:
            if type(value) in (int, float) and math.isfinite(value):
                return duration(value)
        except (OverflowError, ValueError):
            pass
        damaged = True
        return duration(None)

    def records(value: Any) -> list[dict[str, Any]]:
        nonlocal damaged
        if type(value) not in (list, tuple):
            damaged = True
            return []
        if len(value) > rare_cycle_counts.MAX_RECORDS:
            damaged = True
        visible = value[: rare_cycle_counts.MAX_RECORDS]
        if any(type(item) is not dict for item in visible):
            damaged = True
        return [item for item in visible if type(item) is dict]

    def words(value: Any) -> list[str]:
        nonlocal damaged
        if type(value) not in (list, tuple):
            damaged = True
            return []
        if len(value) > 256 or any(type(item) is not str for item in value[:256]):
            damaged = True
        return [item for item in value[:256] if type(item) is str]

    def mapping(value: Any) -> dict[str, Any]:
        nonlocal damaged
        if type(value) is not dict:
            damaged = True
            return {}
        return value

    def identities(value: Any) -> list[int]:
        nonlocal damaged, remaining_ids
        if type(value) not in (list, tuple):
            damaged = True
            return []
        if len(value) > remaining_ids:
            damaged = True
        bounded = value[:remaining_ids]
        remaining_ids -= len(bounded)
        if any(type(item) is not int for item in bounded):
            damaged = True
        return [item for item in bounded if type(item) is int]

    section.strong(marked("activity", "sell_rare_goods"))
    section.note(tr("Le lot observé n'est pas augmenté pour remplir la soute."))
    section.note(tr("La cadence est mesurée de vente à vente, trajets et attente compris."))
    section.note(tr("À lot, prix, trajet, disponibilité à l'achat et conditions de paiement identiques."))
    current = mapping(data.get("current") or {})
    section.p(
        tr("Vaisseau retenu {0} · soute {1} t · portée maximale native {2} AL · équipement reçu {3}.").format(
            text_or(current.get("ship_name"), ship_name(text_or(current.get("ship"), "")) or tr("inconnu")),
            number(current.get("cargo_capacity")),
            number(current.get("maximum_jump_range"), 1),
            stamp(current.get("loadout_at")),
        )
    )
    section.note(tr("La portée maximale native ne permet pas de connaître la portée avec cette cargaison."))
    groups = records(data.get("groups", []))
    lots = records(data.get("lots", []))
    cycles = records(data.get("cycles", []))
    group_count, sale_count, cycle_count = len(groups), len(lots), len(cycles)
    counts = (
        ntr("{0} groupe", "{0} groupes", group_count).format(number(group_count)),
        ntr("{0} vente", "{0} ventes", sale_count).format(number(sale_count)),
        ntr("{0} boucle reçue", "{0} boucles reçues", cycle_count).format(number(cycle_count)),
    )
    section.p(" · ".join(counts) + ".")
    cycle_counts = rare_cycle_counts.summarize(data)
    if cycle_counts is None:
        section.note(tr("Nombre de cycles indisponible"))
    else:
        section.p(
            ntr(
                "{0} cycle complet de vente à vente dans les données de cette activité",
                "{0} cycles complets de vente à vente dans les données de cette activité",
                cycle_counts.total,
            ).format(number(cycle_counts.total))
        )
        section.p(
            ntr(
                "Parmi eux, {0} remplit les deux critères.",
                "Parmi eux, {0} remplissent les deux critères.",
                cycle_counts.qualified,
            ).format(number(cycle_counts.qualified))
        )
        section.note(
            tr(
                "Les deux ventes indiquent le même marché. La rareté de la marchandise était attestée "
                "au moment de chaque vente."
            )
        )
        if cycle_counts.qualified < cycle_counts.total:
            section.note(
                tr(
                    "Les autres cycles ne remplissent pas tous ces critères, ou les données ne permettent "
                    "pas de le vérifier."
                )
            )
        if cycle_counts.duplicate:
            section.note(tr("Pour ce compte de cycles, les ventes ou cycles répétés ne sont comptés qu’une fois."))
        section.note(tr("Toutes les marchandises et tous les vaisseaux représentés dans ces données"))
        coverage = data["coverage"]
        section.p(tr("Système de cette fiche · du {0} au {1}").format(stamp(coverage["start"]), stamp(coverage["end"])))
        section.note(
            tr("Aucune limite de lecture signalée ; des données peuvent manquer.")
            if coverage["complete"]
            else tr("Historique reçu incomplet.")
        )
        if {"reader_failed", "scenario_context_changed"}.intersection(words(data.get("reason_codes", []))):
            section.note(tr("Repère historique non actualisé"))
    if groups:
        section.table(
            sheet.Table(
                (
                    tr("Marchandise"),
                    tr("Marchés origine → vente"),
                    tr("Lot (t)"),
                    tr("Mérites/lot"),
                    tr("Mérites/h"),
                    tr("Contexte et limites"),
                ),
                [
                    [
                        marked("commodity", text_or(g.get("commodity"), "?")),
                        text_or(g.get("source_station"), tr("inconnu"))
                        + " ("
                        + number(g.get("source_market_id"))
                        + ") → "
                        + text_or(g.get("sale_station"), tr("inconnu"))
                        + " ("
                        + number(g.get("sale_market_id"))
                        + ")",
                        number(g.get("quantity")),
                        number(g.get("observed_merits_per_lot")),
                        number(g.get("observed_merits_per_hour")),
                        stamp(g.get("first_at"))
                        + " → "
                        + stamp(g.get("last_at"))
                        + " · "
                        + tr("vaisseau {0} · {1} ventes · {2} boucles").format(
                            number(g.get("ship_id")), number(g.get("lot_count")), number(g.get("cycle_count"))
                        )
                        + ". "
                        + tr("Puissance {0} · rang du premier lot {1} · achat {2} cr/t · vente {3} cr/t.").format(
                            mapping(g.get("context") or {}).get("player_power") or tr("inconnue"),
                            number(mapping(g.get("context") or {}).get("rank")),
                            number(g.get("avg_price_paid")),
                            number(g.get("unit_price")),
                        )
                        + " "
                        + reasons(words(g.get("limitations") or [])),
                    ]
                    for g in groups
                ],
                numeric=frozenset({2, 3, 4}),
            )
        )
    if lots:
        section.table(
            sheet.Table(
                (
                    tr("Vente · date"),
                    tr("Marchandise"),
                    tr("Lot (t)"),
                    tr("Crédits reçus"),
                    tr("Mérites reçus"),
                    tr("Preuves et limites"),
                ),
                [
                    [
                        number(lot.get("sale_event_id")) + " · " + stamp(lot.get("sold_at")),
                        marked("commodity", text_or(lot.get("commodity"), "?")),
                        number(lot.get("quantity")),
                        number(lot.get("sale_credits")),
                        number(lot.get("merits")),
                        tr("Paiement {0} · relevés {1} · {2}.").format(
                            number(lot.get("merits_event_id")),
                            ", ".join(
                                number(identity)
                                for identity in identities(mapping(lot.get("rarity") or {}).get("snapshot_ids") or [])
                            )
                            or tr("inconnus"),
                            stamp(mapping(lot.get("rarity") or {}).get("observed_at")),
                        )
                        + " "
                        + tr("Rang reçu pour cette vente : {0}.").format(
                            number(mapping(lot.get("context") or {}).get("rank"))
                        )
                        + " "
                        + reasons(words(lot.get("limitations") or [])),
                    ]
                    for lot in lots
                ],
                numeric=frozenset({2, 3, 4}),
            )
        )
    if cycles:
        section.table(
            sheet.Table(
                (tr("Ventes de début → fin"), tr("Durée"), tr("Mérites reçus"), tr("Preuves et limites")),
                [
                    [
                        number(c.get("start_sale_event_id")) + " → " + number(c.get("end_sale_event_id")),
                        safe_duration(c.get("seconds")),
                        number(c.get("merits")),
                        stamp(c.get("started_at"))
                        + " → "
                        + stamp(c.get("ended_at"))
                        + " · "
                        + (
                            tr("complète")
                            if c.get("complete") is True
                            else tr("incomplète")
                            if c.get("complete") is False
                            else tr("inconnu")
                        )
                        + " · "
                        + ", ".join(number(identity) for identity in identities(c.get("source_refs", [])))
                        + ". "
                        + reasons(words(c.get("limitations") or [])),
                    ]
                    for c in cycles
                ],
                numeric=frozenset({2}),
            )
        )
    section.note(
        reasons(
            [
                *words(mapping(data.get("coverage") or {}).get("reasons") or []),
                *words(mapping(data.get("proposal") or {}).get("reasons") or []),
                *words(data.get("reason_codes") or []),
            ]
        )
    )
    if damaged:
        section.note(tr("Données incomplètes"))


def _basket_records(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list | tuple) else []


def _basket_refs(value: Any) -> str:
    if not isinstance(value, list | tuple):
        return ""
    return ", ".join(_number(item) for item in value if type(item) is int and item >= 0)


def _basket_port(value: Any) -> str:
    port = value if isinstance(value, Mapping) else {}
    return " · ".join(
        (port.get("station_name") or tr("Port inconnu"), port.get("system_name") or tr("Système inconnu"))
    )


def _basket_origins(basket: Mapping[str, Any]) -> list[tuple[Any, Any]]:
    """Read distinct received purchase ports without substituting a global origin."""
    origins = []
    for line in _basket_records(basket.get("lines")):
        key = line.get("origin_key")
        if isinstance(key, list | tuple) and len(key) == 2 and tuple(key) not in origins:
            origins.append(tuple(key))
    return origins


def _basket_origin_summary(basket: Mapping[str, Any]) -> str:
    count = len(_basket_origins(basket))
    if count > 1:
        return ntr("{0} origine", "{0} origines", count).format(_number(count))
    return _basket_port((basket.get("source_context") or {}).get("origin_port_observation"))


def _basket_proofs(group: Mapping[str, Any], basket: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Compose only this admitted basket's received proofs, never an attribution or rate."""

    def payment_reasons(codes):
        if "payment_union" not in basket or "payment_total_incomplete" not in codes:
            return _reasons(codes)
        remaining = [code for code in codes if code != "payment_total_incomplete"]
        return " ".join(
            part
            for part in (
                _reasons(remaining),
                tr("Le total attribuable exclusivement aux ventes de marchandises rares reste inconnu."),
            )
            if part
        )

    blocks: list[tuple[str, str]] = []
    context = basket.get("source_context") or {}
    for label, key, native in (
        (tr("Origine A observée"), "origin_port_observation", "origin_key"),
        (tr("Vente B observée"), "sale_port_observation", "sale_key"),
    ):
        if native == "origin_key" and len(_basket_origins(basket)) > 1:
            continue
        port = context.get(key) or {}
        identities = basket.get(native)
        address, market = identities if isinstance(identities, list | tuple) and len(identities) == 2 else (None, None)
        blocks.append(
            (
                "p",
                tr("{0} : {1} · adresse système {2} · marché {3} · relevé {4} · journal {5}.").format(
                    label,
                    _basket_port(port),
                    _number(address),
                    _number(market),
                    _stamp(port.get("observed_at")),
                    _number(port.get("event_id")),
                ),
            )
        )
    blocks.append(
        (
            "p",
            tr("Équipement : journal {0} · {1} · soute {2} t · portée maximale native {3} AL.").format(
                _number(context.get("loadout_event_id")),
                _stamp(context.get("loadout_at")),
                _number(context.get("cargo_capacity")),
                _number(context.get("maximum_jump_range"), 1),
            ),
        )
    )
    blocks.append(("note", tr("La portée maximale native ne permet pas de connaître la portée avec cette cargaison.")))
    lines = _basket_records(basket.get("lines"))
    blocks.append(
        (
            "strong",
            ntr("{0} ligne de marchandise", "{0} lignes de marchandises", len(lines)).format(_number(len(lines))),
        )
    )
    parts = [part for line in lines for part in _basket_records(line.get("sale_parts"))]
    blocks.append(
        ("strong", ntr("{0} vente détaillée", "{0} ventes détaillées", len(parts)).format(_number(len(parts))))
    )
    for line in lines:
        blocks.append(("strong", sheet.marked_term("commodity", line.get("commodity") or "?")))
        port = line.get("origin_port_observation") or {}
        key = line.get("origin_key")
        address, market = key if isinstance(key, list | tuple) and len(key) == 2 else (None, None)
        blocks.append(
            (
                "p",
                tr("{0} : {1} · adresse système {2} · marché {3} · relevé {4} · journal {5}.").format(
                    tr("Origine de cet achat"),
                    _basket_port(port),
                    _number(address),
                    _number(market),
                    _stamp(port.get("observed_at")),
                    _number(port.get("event_id")),
                ),
            )
        )
        blocks.append(
            (
                "p",
                tr("Achat : journal {0} · {1}.").format(
                    _number(line.get("purchase_event_id")),
                    _stamp(line.get("purchase_at")),
                ),
            )
        )
        blocks.append(
            (
                "p",
                tr("Inventaire initial : {0} t · journal {1}.").format(
                    _number(line.get("initial_quantity")),
                    _number(line.get("initial_inventory_event_id")),
                ),
            )
        )
        blocks.append(
            (
                "p",
                tr("Quantités : acheté {0} t · vendu {1} t · reliquat {2} t.").format(
                    *(_number(line.get(key)) for key in ("purchased_quantity", "sold_quantity", "remaining_quantity")),
                ),
            )
        )
        for part in _basket_records(line.get("sale_parts")):
            blocks.append(
                (
                    "p",
                    tr("Vente : journal {0} · {1} · {2} t · {3} cr reçus · achat moyen {4} cr/t.").format(
                        _number(part.get("sale_event_id")),
                        _stamp(part.get("sold_at")),
                        _number(part.get("quantity")),
                        _number(part.get("total_sale")),
                        _number(part.get("avg_price_paid")),
                    ),
                )
            )
            proof = part.get("rarity") or {}
            value = (
                tr("oui") if proof.get("value") is True else tr("non") if proof.get("value") is False else tr("inconnu")
            )
            blocks.append(("p", tr("Rareté du relevé : {0} · {1}.").format(value, _stamp(proof.get("observed_at")))))
            refs = _basket_refs(proof.get("snapshot_ids"))
            if refs:
                blocks.append(("p", tr("Relevés de marché : {0}.").format(refs)))
            hashes = proof.get("sha256s")
            if isinstance(hashes, list | tuple) and any(type(item) is str and item for item in hashes):
                blocks.append(
                    (
                        "p",
                        tr("Empreintes des relevés : {0}.").format(
                            ", ".join(item for item in hashes if type(item) is str and item),
                        ),
                    )
                )
            reasons = []
            if proof.get("value") is None:
                reasons.append("rarity_unknown")
            if proof.get("status") in {"invalid", "conflict", "budget_exhausted"}:
                reasons.append("rarity_" + proof["status"])
            if proof.get("relation") == "after":
                reasons.append("rarity_observed_after")
            if reasons:
                blocks.append(("note", _reasons(reasons)))
        if line.get("limitations"):
            blocks.append(("note", _reasons(line["limitations"])))
    identities = basket.get("payment_event_ids") or []
    wanted = {identity for identity in identities if type(identity) is int and identity >= 0}
    payments = [item for item in _basket_records(group.get("payments")) if item.get("merits_event_id") in wanted]
    blocks.append(
        (
            "strong",
            ntr("{0} paiement détaillé", "{0} paiements détaillés", len(payments)).format(_number(len(payments))),
        )
    )
    for payment in payments:
        blocks.append(
            (
                "p",
                tr("Paiement : journal {0} · {1} · montant corrigé reçu {2} mérites.").format(
                    _number(payment.get("merits_event_id")),
                    _stamp(payment.get("payment_at")),
                    _number(payment.get("assigned_merits")),
                ),
            )
        )
        refs = _basket_refs(payment.get("sale_event_ids"))
        if refs:
            blocks.append(("p", tr("Ventes liées : {0}.").format(refs)))
        if payment.get("status") == "assigned":
            blocks.append(("note", tr("Paiement associé aux ventes reçues.")))
        else:
            reason = {"shared": "shared_payment_identity", "conflict": "payment_identity_conflict"}.get(
                payment.get("status"),
                "payment_unmeasured",
            )
            blocks.append(("note", _reasons([reason])))
        if payment.get("limitations"):
            blocks.append(("note", payment_reasons(payment["limitations"])))
    for cycle in _basket_records(group.get("cycles")):
        if cycle.get("end_basket_id") != basket.get("basket_id"):
            continue
        blocks.append(
            (
                "p",
                tr("Intervalle de ventes finales : {0} → {1} · {2}.").format(
                    _stamp(cycle.get("started_at")),
                    _stamp(cycle.get("ended_at")),
                    _duration(cycle.get("seconds") if cycle.get("complete") is True else None),
                ),
            )
        )
        blocks.append(
            (
                "p",
                tr("Ventes de borne : {0} → {1}.").format(
                    _number(cycle.get("start_sale_event_id")),
                    _number(cycle.get("end_sale_event_id")),
                ),
            )
        )
        blocks.append(("note", tr("Trajets, attente et autres temps intermédiaires compris.")))
        refs = _basket_refs(cycle.get("source_refs"))
        if refs:
            blocks.append(("p", tr("Références des journaux : {0}.").format(refs)))
        if cycle.get("limitations"):
            blocks.append(("note", payment_reasons(cycle["limitations"])))
    refs = _basket_refs(basket.get("cargo_event_ids"))
    if refs:
        blocks.append(("p", tr("Références des journaux : {0}.").format(refs)))
    if basket.get("limitations"):
        blocks.append(("note", payment_reasons(basket["limitations"])))
    stock = basket.get("stock_balance")
    if isinstance(stock, Mapping):
        for key in _basket_records(stock.get("keys")):
            blocks.append(
                ("strong", tr("Stock reçu · {0}").format(sheet.marked_term("commodity", key.get("commodity") or "?")))
            )
            blocks.append(
                (
                    "p",
                    tr("Inventaire de départ : {0} t · journal {1}. Variation avant le premier achat : {2} t.").format(
                        _number(key.get("initial_quantity")),
                        _number(key.get("initial_inventory_event_id")),
                        _number(key.get("prefix_ship_delta")),
                    ),
                )
            )
            blocks.append(
                (
                    "p",
                    tr("Conservation : achats {0} t · ventes {1} t · entrées {2} t · sorties {3} t.").format(
                        *(
                            _number(key.get(field))
                            for field in (
                                "purchased_quantity",
                                "sold_quantity",
                                "transfer_in_quantity",
                                "transfer_out_quantity",
                            )
                        ),
                    ),
                )
            )
            blocks.append(
                (
                    "p",
                    tr("Stock attendu {0} t · reçu {1} t · {2} · journal {3} · {4}.").format(
                        _number(key.get("expected_ship_quantity")),
                        _number(key.get("observed_ship_quantity")),
                        _stock_status(key.get("balance_status")),
                        _number(key.get("inventory_event_id")),
                        _stamp(key.get("observed_at")),
                    ),
                )
            )
            blocks.append(
                (
                    "p",
                    tr("Achats : journaux {0} · ventes : journaux {1}.").format(
                        _basket_refs(key.get("purchase_event_ids")),
                        _basket_refs(key.get("sale_event_ids")),
                    ),
                )
            )
            for movement in _basket_records(key.get("movements")):
                if movement.get("kind") in ("PowerplayCollect", "PowerplayDeliver"):
                    label = (
                        tr("Collecte Powerplay")
                        if movement["kind"] == "PowerplayCollect"
                        else tr("Livraison Powerplay")
                    )
                    blocks.append(
                        (
                            "p",
                            tr("{0} · journal {1} · {2} · variation en soute {3} t · {4}.").format(
                                label,
                                _number(movement.get("event_id")),
                                _stamp(movement.get("at")),
                                _number(movement.get("ship_delta")),
                                tr("avant le premier achat")
                                if movement.get("phase") == "prefix"
                                else tr("depuis le premier achat"),
                            ),
                        )
                    )
                    continue
                blocks.append(
                    (
                        "p",
                        tr("Mouvement : journal {0}, entrée {1} · {2} · variation en soute {3} t · {4}.").format(
                            _number(movement.get("event_id")),
                            _number(movement.get("transfer_index")),
                            _stamp(movement.get("at")),
                            _number(movement.get("ship_delta")),
                            tr("avant le premier achat")
                            if movement.get("phase") == "prefix"
                            else tr("depuis le premier achat"),
                        ),
                    )
                )
                if movement.get("limitations"):
                    blocks.append(("note", _reasons(movement["limitations"])))
            if key.get("limitations"):
                blocks.append(("note", _reasons(key["limitations"])))
            for control in _basket_records(key.get("contradictions")):
                blocks.append(
                    (
                        "p",
                        tr("Contrôle contradictoire : journal {0} · {1} · attendu {2} t · reçu {3} t.").format(
                            _number(control.get("inventory_event_id")),
                            _stamp(control.get("at")),
                            _number(control.get("expected_ship_quantity")),
                            _number(control.get("observed_ship_quantity")),
                        ),
                    )
                )
        endpoint = stock.get("endpoint")
        if isinstance(endpoint, Mapping):
            blocks.append(
                (
                    "p",
                    tr(
                        "Marchandises suivies à zéro : journal {0} · {1}. "
                        "D'autres marchandises peuvent rester en soute."
                    ).format(
                        _number(endpoint.get("inventory_event_id")),
                        _stamp(endpoint.get("at")),
                    ),
                )
            )
    return blocks


def _stock_status(status):
    return tr({"balanced": N_("équilibré"), "contradiction": N_("contradictoire")}.get(status, N_("inconnu")))


def _basket_payment_summary(section: sheet.Section, value: Any) -> None:
    """Display the admitted canonical-reference scope without inferring exclusive attribution."""

    def amount_valid(amount: Any) -> bool:
        try:
            return type(amount) is int and amount >= 0 and math.isfinite(amount)
        except OverflowError:
            return False

    def identities_valid(identities: Any) -> bool:
        return (
            isinstance(identities, list | tuple)
            and all(type(identity) is int and identity > 0 for identity in identities)
            and len(set(identities)) == len(identities)
        )

    valid = (
        isinstance(value, Mapping)
        and type(value.get("version")) is int
        and value["version"] == 1
        and value.get("basis") == "canonical_pairing"
        and value.get("scope") == "retained_basket_sales"
        and type(value.get("complete")) is bool
        and value.get("branch_exclusive") is False
        and value.get("external_status") in ("known_external", "not_established")
        and identities_valid(value.get("sale_event_ids"))
        and identities_valid(value.get("payment_event_ids"))
        and (value.get("known_merits") is None or amount_valid(value["known_merits"]))
        and isinstance(value.get("limitations"), list | tuple)
        and all(type(reason) is str and reason for reason in value["limitations"])
    )
    if valid:
        valid = (
            bool(value["sale_event_ids"])
            and bool(value["payment_event_ids"])
            and amount_valid(value.get("merits"))
            and value["merits"] == value["known_merits"]
            and value["external_status"] == "not_established"
            and set(value["limitations"]).issubset({"payment_branch_not_exclusive", "shared_payment_identity"})
            if value["complete"]
            else value.get("merits") is None
        )
    if not valid:
        section.p(tr("Total des paiements rapprochés des ventes retenues : inconnu."))
        section.note(tr("Données incomplètes"))
    elif value["complete"]:
        section.p(
            tr("Total des paiements rapprochés des ventes retenues : {0} mérites.").format(
                _number(value["merits"]),
            )
        )
        section.note(tr("Complet uniquement pour les références de paiement des ventes retenues."))
    else:
        section.p(tr("Total des paiements rapprochés des ventes retenues : inconnu."))
        section.p(
            tr("Sous-total inconnu · total incomplet.")
            if value["known_merits"] is None
            else tr("Sous-total connu : {0} mérites · total incomplet.").format(_number(value["known_merits"]))
        )
        reasons = [reason for reason in value["limitations"] if reason != "payment_branch_not_exclusive"]
        if reasons:
            section.note(_reasons(reasons))
    section.note(tr("Cadence horaire inconnue."))


def basket_projection(
    data: Sequence[Mapping[str, Any]],
    *,
    basket_id: str | None = None,
    basket_details: bool = False,
) -> dict[str, Any]:
    """Project one private historical basket and its bounded selector from admitted RAM values."""
    output: dict[str, Any] = {
        "section": None,
        "options": (),
        "selected_id": None,
        "basket_count": None,
        "proof_line_count": None,
        "details_open": False,
        "selection_message": "",
    }
    rare = next((item for item in data if item.get("activity_key") == "sell_rare_goods"), {})
    if "basket_observations" not in rare:
        return output
    section = sheet.Section(tr("Panier observé"), key=BASKET_DETAIL_KEY)
    output["section"] = section
    group = rare.get("basket_observations")
    if not isinstance(group, Mapping):
        section.note(tr("Données incomplètes"))
        return output
    raw_baskets = group.get("baskets")
    if not isinstance(raw_baskets, list | tuple) or any(not isinstance(item, Mapping) for item in raw_baskets):
        section.note(tr("Données incomplètes"))
        return output
    baskets = _basket_records(raw_baskets)
    coverage = group.get("coverage") or {}
    count = coverage.get("basket_count") if isinstance(coverage, Mapping) else None
    ids = [item.get("basket_id") for item in baskets]
    if (
        type(count) is not int
        or count < 0
        or count != len(baskets)
        or any(type(identity) is not str or not identity for identity in ids)
        or len(set(ids)) != len(ids)
    ):
        section.note(tr("Données incomplètes"))
        return output
    output["basket_count"] = count
    if not baskets:
        section.p(tr("Aucun panier disponible dans cette lecture."))
    else:
        output["options"] = tuple(
            (
                item["basket_id"],
                tr("{0} · {1} → {2}").format(
                    _stamp(item.get("last_sale_at")),
                    _basket_origin_summary(item),
                    _basket_port((item.get("source_context") or {}).get("sale_port_observation")),
                ),
            )
            for item in baskets
        )
        selected = next((item for item in baskets if item["basket_id"] == basket_id), None)
        if selected is None:
            dated = [item for item in baskets if _date_key(item.get("last_sale_at")).year > 1]
            if dated:
                moment = max(_date_key(item.get("last_sale_at")) for item in dated)
                choices = [item for item in dated if _date_key(item.get("last_sale_at")) == moment]
                selected = choices[0]
                if len(choices) > 1:
                    output["selection_message"] = tr("Plusieurs paniers ont la même date de vente reçue.")
            else:
                selected = baskets[0]
                output["selection_message"] = tr("Dates de vente inconnues ; ordre de lecture conservé.")
        output["selected_id"] = selected["basket_id"]
        proofs = _basket_proofs(group, selected)
        output["proof_line_count"] = sum(kind in {"p", "note"} for kind, _text in proofs)
        output["details_open"] = basket_details is True and output["proof_line_count"] > 0
        context = selected.get("source_context") or {}
        section.p(
            tr("Premier achat reçu {0} · dernière vente reçue {1}.").format(
                _stamp(selected.get("first_purchase_at")),
                _stamp(selected.get("last_sale_at")),
            )
        )
        if output["selection_message"]:
            section.note(output["selection_message"])
        if len(_basket_origins(selected)) > 1:
            section.p(
                tr("Achats : {0} · vente B : {1}.").format(
                    _basket_origin_summary(selected),
                    _basket_port(context.get("sale_port_observation")),
                )
            )
            section.note(_reasons(["basket_multi_origin_cycle_outside_scope"]))
        else:
            section.p(
                tr("Origine A : {0} · vente B : {1}.").format(
                    _basket_port(context.get("origin_port_observation")),
                    _basket_port(context.get("sale_port_observation")),
                )
            )
        section.p(
            tr("Quantités : acheté {0} t · vendu {1} t · reliquat {2} t.").format(
                *(_number(selected.get(key)) for key in ("purchased_quantity", "sold_quantity", "remaining_quantity")),
            )
        )
        status = selected.get("quantity_status")
        section.note(
            tr(
                {
                    "complete": N_("Quantités entièrement revendues."),
                    "partial": N_("Suivi des quantités incomplet."),
                    "excluded": N_("Quantités hors du suivi admis."),
                }.get(status, N_("Données incomplètes"))
            )
        )
        if status in {"partial", "excluded"}:
            limits = selected.get("limitations") or []
            section.note(_reasons(limits[:1]) if limits else tr("Données incomplètes"))
        section.note(tr("Reliquat daté après les ventes reçues ; ce n'est pas la soute actuelle."))
        stock = selected.get("stock_balance")
        if isinstance(stock, Mapping):
            keys = _basket_records(stock.get("keys"))
            statuses = {key.get("balance_status") for key in keys}
            status = (
                "contradiction"
                if "contradiction" in statuses
                else "balanced"
                if statuses == {"balanced"}
                else "unknown"
            )
            section.p(tr("Stock des marchandises suivies : {0}.").format(_stock_status(status)))
            if any(key.get("lot_allocation_status") != "unique" for key in keys):
                section.note(tr("Le solde du stock ne répartit pas les ventes entre les achats."))
        if "payment_union" in selected:
            _basket_payment_summary(section, selected["payment_union"])
        else:
            section.p(
                tr("Sous-total associé connu : {0} mérites · total inconnu · cadence horaire inconnue.").format(
                    _number(selected.get("known_assigned_merits")),
                )
            )
        section.note(tr("Relations reçues seulement ; origine exclusivement rare non prouvée."))
        if selected.get("payment_status") == "conflict":
            section.note(_reasons(["payment_identity_conflict"]))
        section.p(
            tr("Voyage observé : vaisseau {0} · équipement reçu {1}.").format(
                ship_name(context.get("ship")) or _number(context.get("ship_id")),
                _stamp(context.get("loadout_at")),
            )
        )
        cycles = [
            item
            for item in _basket_records(group.get("cycles"))
            if item.get("end_basket_id") == selected["basket_id"] and item.get("complete") is True
        ]
        section.p(
            tr("Durée entre ventes finales : {0}.").format(
                _duration(cycles[0].get("seconds") if len(cycles) == 1 else None),
            )
        )
        if output["details_open"]:
            section.blocks.extend(proofs)
    omitted = coverage.get("omitted_count")
    if type(omitted) is int and omitted > 0:
        section.note(
            ntr(
                "{0} panier dont le détail n'est pas émis", "{0} paniers dont le détail n'est pas émis", omitted
            ).format(_number(omitted))
        )
    if coverage.get("reasons"):
        section.note(_reasons(coverage["reasons"]))
    return output


def details(
    data: Sequence[Mapping[str, Any]],
    *,
    basket_id: str | None = None,
    basket_details: bool = False,
    evaluations: Sequence[Mapping[str, Any]] = (),
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> list[sheet.Section]:
    """Keep decision references compact; the full combat report has its own facet."""
    if not data:
        return []
    tr = i18n.tr if lang is None else lang.tr
    ntr = i18n.ntr if lang is None else lang.ntr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    reasons = _reasons if lang is None else partial(_reasons, lang=lang, terms_code=code)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    by_key = {item["activity_key"]: item for item in data}
    rare_groups = by_key["sell_rare_goods"].get("groups")
    groups_known = (
        type(rare_groups) in (list, tuple)
        and len(rare_groups) <= rare_cycle_counts.MAX_RECORDS
        and all(type(group) is dict for group in rare_groups)
    )
    groups = (len(rare_groups) if groups_known else 0) + sum(
        group.get("kind") == "powerplay_cz"
        for group in (by_key["powerplay_cz"].get("detail_data") or {}).get("groups", [])
    )
    title = (
        ntr("Détail des repères personnels · {0} groupe", "Détail des repères personnels · {0} groupes", groups).format(
            number(groups)
        )
        if groups_known
        else tr("Détail des repères personnels")
    )
    section = sheet.Section(title, key=DETAIL_KEY)
    _rare_details(
        by_key["sell_rare_goods"], section, **({"lang": lang, "terms_code": code} if lang is not None else {})
    )
    from emerit import activity_scenario_present

    rare = by_key["sell_rare_goods"]
    if _rare_group(rare) and any(
        activity_scenario_present.admitted_role_budget_refusal(evaluation) is not None for evaluation in evaluations
    ):
        summary = _rare_row(rare, lang=lang, terms_code=code)[3]
        if summary:
            section.note(summary)
    combat = by_key["powerplay_cz"]
    section.strong(marked("activity", "powerplay_cz"))
    section.p(
        tr("Le chiffre décrit des gains reçus pendant les passages ; leur origine exclusivement combat reste inconnue.")
    )
    section.note(tr("Les exclusions connues ou probables sont retirées ; d'autres gains ponctuels restent possibles."))
    section.p(reasons(combat.get("reason_codes") or []))
    result = [section]
    if combat.get("detail_data") is not None:
        section.p(
            tr("Observations du {0} au {1} · calcul local du {2}").format(
                stamp(combat["detail_data"].get("start")),
                stamp(combat["detail_data"].get("end")),
                stamp(combat["detail_data"].get("computed_at")),
            )
        )
        passages = (combat.get("selection") or {}).get("passage_ids")
        if isinstance(passages, list | tuple):
            count = len(passages)
            section.p(
                ntr("{0} passage retenu pour ce repère.", "{0} passages retenus pour ce repère.", count).format(
                    number(count)
                )
            )
        else:
            section.p(tr("Nombre de passages retenus pour ce repère : inconnu."))
        section.note(tr("Retrouve la synthèse et les conditions de combat dans « Mes mesures »."))
    basket = basket_projection(data, basket_id=basket_id, basket_details=basket_details)
    if basket["section"] is not None:
        result.append(basket["section"])
    return result
