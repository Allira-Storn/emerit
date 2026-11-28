# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Compose private scenario facts without recomputing a reward or condition."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any

from emerit import i18n, sheet
from emerit.catalog import ship_name
from emerit.combat_present import _duration, _number, _stamp
from emerit.i18n import N_, Lang
from emerit.powerplay import parse_timestamp

DETAIL_KEY = "activities:scenarios"
WORDS = {
    "possible": N_("Possible sous les conditions reçues"),
    "verify": N_("À vérifier"),
    "blocked": N_("Conditions incompatibles"),
}
REASONS = {
    "selected_ship_unavailable": N_("Le vaisseau choisi ou son équipement n'est pas confirmé dans la flotte reçue."),
    "selected_ship_reference_missing": N_("Aucune boucle comparable n'est reçue pour ce vaisseau et cet équipement."),
    "selected_ship_agents_cadence_missing": N_("La cadence d'agents isolés de ce vaisseau n'est pas encore mesurée."),
    "confirm_rare_origin": N_("Confirme un lot rare acheté hors de ce système et hors carrier."),
    "confirm_rare_stock": N_("Disponibilité à l'achat à confirmer ; le stock n'est pas garanti."),
    "free_cargo_unknown": N_("Espace libre actuel en soute inconnu."),
    "lot_exceeds_free_space": N_("Espace libre actuel insuffisant pour charger ce lot."),
    "agents_no_population": N_("Population reçue nulle ; présence d'agents isolés à confirmer."),
    "agents_population_unknown": N_("Présence locale d'agents isolés à confirmer."),
    "confirm_eligible_target": N_("Vérifie que les cibles et leurs rangs donnent des mérites à ta puissance."),
    "confirm_search_and_crime": N_("Recherche, interdiction et éventuel crime à prévoir dans la durée totale."),
    "local_conditions_incompatible": N_("Les conditions reçues empêchent cette activité avec le contexte courant."),
    "scenario_context_changed": N_("Le contexte a changé ; l'évaluation reprendra avec la prochaine fiche reçue."),
    "rare_purchase_quote_missing": N_("Prix d'achat daté manquant pour ce lot."),
    "rare_sale_quote_missing": N_("Prix de vente daté manquant dans la station proposée."),
    "rare_reward_rule_missing": N_("Modèle de mérites des marchandises rares absent des règles reçues."),
    "rare_rule_context_unknown": N_("Contexte Powerplay ou modificateurs insuffisamment connus pour ce calcul."),
}
EFFORT_REASONS = {
    "effort_capture_unknown": N_("La cohérence des relevés du vaisseau et du combat n'est pas établie."),
    "effort_source_changed": N_("Les données ont changé pendant la lecture des relevés du vaisseau et du combat."),
    "effort_event_limit_reached": N_("La limite de lecture des événements a été atteinte."),
    "effort_event_payload_unknown": N_("Certains événements reçus sont incomplets ou inutilisables."),
    "effort_payload_unknown": N_("Certains événements reçus sont incomplets ou inutilisables."),
    "effort_retention_unknown": N_("La couverture de l'historique nécessaire à la sortie n'est pas établie."),
    "effort_history_clipped": N_("La couverture de l'historique nécessaire à la sortie n'est pas établie."),
    "effort_dataset_unknown": N_("L'identité du vaisseau n'est pas établie sur toute la sortie."),
    "effort_identity_unknown": N_("L'identité du vaisseau n'est pas établie sur toute la sortie."),
    "effort_configuration_not_admitted": N_("La configuration reçue n'est pas confirmée pour le vaisseau choisi."),
    "effort_configuration_unknown": N_("La configuration reçue n'est pas confirmée pour le vaisseau choisi."),
    "effort_configuration_changed_or_unknown": N_("Une même configuration n'est pas établie sur toute la sortie."),
    "effort_departure_profile_unknown": N_("La configuration avant le décollage n'est pas établie."),
    "effort_simultaneous_order_unknown": N_("L'ordre de certains événements reçus au même instant est inconnu."),
    "effort_trip_incomplete": N_("Aucune sortie complète n'est établie entre un décollage et l'amarrage suivant."),
    "effort_complete_trip_missing": N_(
        "Aucune sortie complète n'est établie entre un décollage et l'amarrage suivant."
    ),
    "effort_zone_capture_unknown": N_("Certains passages en zone de cette sortie ne sont pas disponibles."),
}


def reason_text(codes: Sequence[str], *, lang: Lang | None = None, terms_code: str | None = None) -> str:
    tr = i18n.tr if lang is None else lang.tr
    terms_language = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    from emerit.local_activity_present import REASONS as native_reasons

    result = []
    for code in codes:
        word = tr(REASONS.get(code) or native_reasons.get(code) or N_("Condition à confirmer sur place."))
        if code == "stronghold_carrier_blocks":
            word = word.format(sheet.marked_term("item", "stronghold_carrier", terms_language))
        result.append(word)
    return " ".join(dict.fromkeys(result))


def _finite_nonnegative(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _remote_refresh_notice(automatic: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Qualify a retained result without showing implementation failure keys."""
    error = automatic.get("remote_error")
    if not isinstance(error, str) or error not in {
        "remote_deadline",
        "remote_read_failed",
        "remote_ship_unavailable",
        "remote_unavailable",
    }:
        return ""
    translate = i18n.tr if lang is None else lang.tr
    return translate(N_("Dernier résultat conservé ; recherche locale indisponible. Sélectionne Rechercher à nouveau."))


def _personal_coverage_notice(
    remote: Mapping[str, Any], *, has_reference: bool = False, lang: Lang | None = None
) -> str:
    """Describe only received measurement coverage, never infer an absent sale."""
    if remote.get("source_kind") == "role":
        return ""
    coverage = remote.get("coverage")
    measurements = coverage.get("measurements") if isinstance(coverage, Mapping) else None
    if not isinstance(measurements, Mapping):
        return ""
    reasons = measurements.get("reasons")
    codes = set(item for item in reasons if isinstance(item, str)) if isinstance(reasons, (list, tuple)) else set()
    if "personal_read_failed" in codes:
        message = N_("Mesures personnelles indisponibles pour cette recherche.")
    elif "personal_derivation_pending" in codes:
        message = N_("Mesures personnelles en attente de mise à jour.")
    elif "personal_deadline" in codes:
        message = N_("Lecture des mesures personnelles limitée par le délai.")
    elif measurements.get("complete") is False:
        message = N_("Couverture des mesures personnelles incomplète.")
    elif (
        measurements.get("complete") is True
        and type(measurements.get("examined")) is int
        and measurements["examined"] > 0
        and not has_reference
    ):
        message = N_("Aucun repère personnel compatible reçu pour cette proposition.")
    else:
        return ""
    translate = i18n.tr if lang is None else lang.tr
    return translate(message)


def _current_remote(evaluation: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Keep a remote packet only for its exact current request owner."""
    if evaluation.get("activity_key") != "sell_rare_goods" or evaluation.get("scenario"):
        return None
    automatic = evaluation.get("automatic")
    if (
        not isinstance(automatic, Mapping)
        or automatic.get("stale")
        or automatic.get("remote_error") == "remote_quote_changed"
    ):
        return None
    remote = automatic.get("remote")
    if not isinstance(remote, Mapping) or remote.get("stale"):
        return None
    departure = remote.get("departure")
    context = evaluation.get("context")
    if not isinstance(departure, Mapping) or not isinstance(context, (tuple, list)):
        return None
    if (
        len(context) < 2
        or type(departure.get("system_address")) is not int
        or departure["system_address"] <= 0
        or departure["system_address"] != context[0]
        or remote.get("power") != context[1]
    ):
        return None
    if remote.get("source_kind") == "role":
        identity = remote.get("role_identity")
        if not isinstance(identity, tuple) or not identity or identity != automatic.get("role_identity"):
            return None
        if remote.get("ship_key") is not None:
            return None
    elif (
        remote.get("source_kind") not in (None, "session")
        or remote.get("ship_key") is None
        or remote.get("ship_key") != automatic.get("ship_key")
    ):
        return None
    try:
        if parse_timestamp(remote["source_at"]) is None:
            return None
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return None
    return remote


def _local_advice_known(evaluation: Mapping[str, Any]) -> bool:
    automatic, conditions = evaluation["automatic"], evaluation.get("conditions") or {}
    local = automatic.get("forecast") or {}
    return bool(
        conditions.get("rare_eligibility") == "eligible"
        and conditions.get("status") != "blocked"
        and (
            _finite_nonnegative(automatic.get("merits_per_hour"))
            or (
                isinstance(local, Mapping)
                and local.get("status") == "conditional"
                and _finite_nonnegative(local.get("duration_seconds"))
                and local.get("duration_seconds") != 0
            )
        )
    )


def _measured_local_advice(evaluation: Mapping[str, Any]) -> bool:
    """Prefer an admitted local measurement over a separate remote model."""
    if not _local_advice_known(evaluation):
        return False
    automatic = evaluation["automatic"]
    forecast = automatic.get("forecast")
    context = evaluation.get("context")
    if not isinstance(forecast, Mapping) or not isinstance(context, (tuple, list)) or not context:
        return False
    target = forecast.get("destination")
    reference = forecast.get("reference")
    seconds, rate = forecast.get("duration_seconds"), forecast.get("merits_per_hour")
    return bool(
        forecast.get("status") == "conditional"
        and isinstance(reference, Mapping)
        and reference
        and isinstance(target, Mapping)
        and type(target.get("system_address")) is int
        and target["system_address"] == context[0]
        and _finite_nonnegative(seconds)
        and seconds != 0
        and _finite_nonnegative(rate)
    )


def admitted_role_budget_refusal(evaluation: Mapping[str, Any]) -> str | None:
    """Admit only a current role refusal without hiding measured local advice."""
    remote = _current_remote(evaluation)
    if (
        remote is None
        or remote.get("source_kind") != "role"
        or remote.get("status") != "unavailable"
        or remote.get("best") is not None
        or _measured_local_advice(evaluation)
    ):
        return None
    reasons = remote.get("reasons") or ()
    return next(
        (
            reason
            for reason in ("future_budget_unknown", "future_budget_invalid", "future_budget_zero")
            if reason in reasons
        ),
        None,
    )


def _visible_remote_error(evaluation: Mapping[str, Any]) -> str | None:
    automatic = evaluation.get("automatic")
    if (
        evaluation.get("activity_key") != "sell_rare_goods"
        or not isinstance(automatic, Mapping)
        or automatic.get("stale")
        or evaluation.get("scenario")
    ):
        return None
    error = automatic.get("remote_error")
    if not isinstance(error, str) or error not in {
        "remote_deadline",
        "remote_read_failed",
        "remote_ship_unavailable",
        "remote_unavailable",
        "remote_quote_changed",
    }:
        return None
    if _local_advice_known(evaluation) or automatic.get("personal_reference"):
        return None
    if isinstance(automatic.get("plan"), Mapping) and automatic["plan"].get("proposals"):
        return None
    return error


def admitted_remote_purchase(evaluation: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Retain a received purchase without implying an available buyer or reward."""
    remote = _current_remote(evaluation)
    if admitted_role_budget_refusal(evaluation) is not None:
        return None
    if (
        remote is None
        or remote.get("status") not in {"conditional", "unavailable"}
        or admitted_remote(evaluation) is not None
        or admitted_remote_first(evaluation) is not None
        or admitted_remote_unestimated(evaluation) is not None
        or _local_advice_known(evaluation)
    ):
        return None
    purchase = remote.get("purchase")
    if not isinstance(purchase, Mapping) or purchase.get("rarity_source") not in {"catalogue", "observed"}:
        return None
    port, quote = purchase.get("port"), purchase.get("quote")
    if not isinstance(port, Mapping) or not isinstance(quote, Mapping):
        return None
    if (
        type(port.get("system_address")) is not int
        or port["system_address"] <= 0
        or type(port.get("market_id")) is not int
        or port["market_id"] <= 0
        or quote.get("market_id") != port["market_id"]
        or not isinstance(quote.get("commodity"), str)
        or not quote["commodity"]
        or type(quote.get("buy_price")) is not int
        or quote["buy_price"] <= 0
        or type(quote.get("supply")) is not int
        or quote["supply"] <= 0
    ):
        return None
    try:
        quote_at = parse_timestamp(quote["observed_at"])
        received_at = parse_timestamp(remote["source_at"])
        if quote_at is None or received_at is None or quote_at > received_at:
            return None
    except (KeyError, ValueError, TypeError, OverflowError, AttributeError):
        return None
    return purchase


def admitted_remote(evaluation: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return a current remote proposal only when its received identities agree."""
    remote = _current_remote(evaluation)
    if remote is None or remote.get("status") != "conditional" or _measured_local_advice(evaluation):
        return None
    best = remote.get("best")
    if not isinstance(best, Mapping):
        return None
    offer, circuit, forecast, trips = (best.get(key) for key in ("offer", "circuit", "forecast", "trips"))
    if not all(isinstance(value, Mapping) for value in (offer, circuit, forecast, trips)):
        return None
    origin, target, port = forecast.get("origin"), forecast.get("destination"), offer.get("port")
    first, repeat = trips.get("first_sale"), trips.get("repeat")
    if not all(isinstance(value, Mapping) for value in (origin, target, port, first, repeat)):
        return None
    base, buy = circuit.get("base"), circuit.get("buy_port")
    if not isinstance(base, Mapping) or not isinstance(buy, Mapping):
        return None
    seconds = forecast.get("duration_seconds")
    first_seconds = first.get("duration_seconds")
    if (
        offer.get("eligibility") != "eligible"
        or forecast.get("status") != "conditional"
        or circuit.get("status") != "conditional"
        or repeat.get("status") != "conditional"
        or not _finite_nonnegative(seconds)
        or seconds == 0
        or repeat.get("duration_seconds") != seconds
        or (first_seconds is not None and (not _finite_nonnegative(first_seconds) or first_seconds == 0))
        or type(forecast.get("quantity")) is not int
        or forecast["quantity"] <= 0
        or circuit.get("quantity") != forecast["quantity"]
        or (first_seconds is None and first.get("status") != "unavailable")
        or (first_seconds is not None and first.get("status") != "conditional")
    ):
        return None
    rate = forecast.get("merits_per_hour")
    if rate is not None and not _finite_nonnegative(rate):
        return None
    projection = forecast.get("rule_projection")
    if projection is not None:
        if not isinstance(projection, Mapping):
            return None
        for field in ("merits_per_hour", "merits"):
            values = projection.get(field)
            if (
                not isinstance(values, (tuple, list))
                or len(values) != 2
                or any(not _finite_nonnegative(value) for value in values)
            ):
                return None
    historical = forecast.get("historical_projection")
    if historical is not None:
        if not isinstance(historical, Mapping) or not _finite_nonnegative(historical.get("merits_per_hour")):
            return None
        reference = historical.get("reference")
        if (
            not isinstance(reference, Mapping)
            or not {"last_at", "historical_state", "current_state"} <= reference.keys()
        ):
            return None
        if not {"quantity", "merits", "duration_seconds"} <= historical.keys():
            return None
    for field in ("system_address", "market_id"):
        if (
            type(target.get(field)) is not int
            or target[field] <= 0
            or target[field] != port.get(field)
            or target[field] != base.get(field)
            or type(origin.get(field)) is not int
            or origin[field] <= 0
            or origin[field] != buy.get(field)
        ):
            return None
    if origin["system_address"] == target["system_address"]:
        return None
    offer_quote, purchase_quote, sale_quote = (
        offer.get("quote"),
        forecast.get("purchase_quote"),
        forecast.get("sale_quote"),
    )
    evidence = circuit.get("evidence")
    if not all(isinstance(value, Mapping) for value in (offer_quote, purchase_quote, sale_quote, evidence)):
        return None
    commodity = forecast.get("commodity")
    if (
        not isinstance(commodity, str)
        or not commodity
        or purchase_quote != evidence.get("purchase_quote")
        or purchase_quote.get("commodity") != commodity
        or sale_quote.get("commodity") != commodity
        or offer_quote.get("commodity") != commodity
        or offer_quote.get("market_id") != target["market_id"]
    ):
        return None
    if sale_quote.get("source") == "native_personal_sale":
        if sale_quote.get("market_id") != target["market_id"]:
            return None
    elif sale_quote != evidence.get("sale_quote") or sale_quote.get("price") != offer_quote.get("sell_price"):
        return None
    return best


def _admitted_without_repeat(evaluation: Mapping[str, Any], *, first_known: bool) -> Mapping[str, Any] | None:
    """Validate one buyer when the repeat time and merit rate are unavailable."""
    remote = _current_remote(evaluation)
    if remote is None or remote.get("status") != "conditional" or _local_advice_known(evaluation):
        return None
    best = remote.get("best")
    if not isinstance(best, Mapping):
        return None
    offer, circuit, forecast, trips = (best.get(key) for key in ("offer", "circuit", "forecast", "trips"))
    if not all(isinstance(value, Mapping) for value in (offer, circuit, forecast, trips)):
        return None
    origin, target, port, evidence = (
        circuit.get("buy_port"),
        circuit.get("base"),
        offer.get("port"),
        circuit.get("evidence"),
    )
    first, repeat = trips.get("first_sale"), trips.get("repeat")
    if not all(isinstance(value, Mapping) for value in (origin, target, port, evidence, first, repeat)):
        return None
    seconds = first.get("duration_seconds")
    if (
        offer.get("eligibility") != "eligible"
        or circuit.get("status") != "conditional"
        or forecast.get("status") != "unavailable"
        or forecast.get("merits") is not None
        or forecast.get("merits_per_hour") is not None
        or forecast.get("rule_projection") is not None
        or forecast.get("historical_projection") is not None
        or (first_known and (first.get("status") != "conditional" or not _finite_nonnegative(seconds) or seconds == 0))
        or (not first_known and (first.get("status") != "unavailable" or seconds is not None))
        or repeat.get("status") != "unavailable"
        or repeat.get("duration_seconds") is not None
        or type(circuit.get("quantity")) is not int
        or circuit["quantity"] <= 0
    ):
        return None
    for field in ("system_address", "market_id"):
        if (
            type(origin.get(field)) is not int
            or origin[field] <= 0
            or type(target.get(field)) is not int
            or target[field] <= 0
            or target[field] != port.get(field)
        ):
            return None
    if origin["system_address"] == target["system_address"]:
        return None
    offer_quote, purchase_quote, sale_quote = (
        offer.get("quote"),
        evidence.get("purchase_quote"),
        evidence.get("sale_quote"),
    )
    if not all(isinstance(value, Mapping) for value in (offer_quote, purchase_quote, sale_quote)):
        return None
    commodity = purchase_quote.get("commodity")
    if (
        not isinstance(commodity, str)
        or not commodity
        or sale_quote.get("commodity") != commodity
        or offer_quote.get("commodity") != commodity
        or offer_quote.get("market_id") != target["market_id"]
        or sale_quote.get("price") != offer_quote.get("sell_price")
    ):
        return None
    return best


def admitted_remote_first(evaluation: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Admit a first journey without inventing a repeat or an hourly yield."""
    return _admitted_without_repeat(evaluation, first_known=True)


def admitted_remote_unestimated(evaluation: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Keep an admitted buyer while both journey durations remain unknown."""
    return _admitted_without_repeat(evaluation, first_known=False)


def admitted_remote_empty(evaluation: Mapping[str, Any]) -> bool:
    """Expose a bounded empty reading without masking better local advice."""
    remote = _current_remote(evaluation)
    if (
        remote is None
        or remote.get("status") != "empty"
        or remote.get("purchase") is not None
        or remote.get("best") is not None
    ):
        return False
    automatic = evaluation["automatic"]
    if _local_advice_known(evaluation) or automatic.get("personal_reference"):
        return False
    if isinstance(automatic.get("plan"), Mapping) and automatic["plan"].get("proposals"):
        return False
    return True


def summary(
    evaluation: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None
) -> tuple[str, str, str]:
    """Return value, source/effort and decision; unknown and zero stay distinct."""
    tr = i18n.tr if lang is None else lang.tr
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    duration = _duration if lang is None else partial(_duration, lang=lang)
    current_facts = evaluation.get("conditions") or {}
    remote = admitted_remote(evaluation)
    if remote is not None:
        forecast, trips = remote["forecast"], remote["trips"]
        departure = evaluation["automatic"]["remote"]["departure"]
        rate = forecast.get("merits_per_hour")
        figure = (
            tr("Estimation : ≈ {0} mérites/h").format(number(rate)) if rate is not None else tr("Mérites non estimés")
        )
        projection = forecast.get("rule_projection") or {}
        historical = forecast.get("historical_projection") or {}
        if rate is None and projection.get("merits_per_hour"):
            figure = tr("≈ {0} / {1} mérites/h · hypothèses bénéfice / montant vendu").format(
                *(number(value) for value in projection["merits_per_hour"])
            )
        elif rate is None and historical.get("merits_per_hour") is not None:
            figure = tr("Si ce gain historique se répétait : ≈ {0} mérites/h").format(
                number(historical["merits_per_hour"])
            )
        source = tr("{0} t · {1} · première vente : {2} · {3} → {4} → {5}").format(
            number(forecast.get("quantity")),
            sheet.marked_term(
                "commodity",
                forecast.get("commodity") or "",
                terms_code if terms_code is not None else lang.code if lang is not None else None,
            ),
            duration(trips["first_sale"].get("duration_seconds")),
            departure.get("system_name") or tr("départ inconnu"),
            forecast["origin"].get("system_name") or tr("origine inconnue"),
            forecast["destination"].get("system_name") or tr("destination inconnue"),
        )
        if evaluation["automatic"]["remote"].get("source_kind") == "role":
            source = tr("Configuration future") + " · " + source
        decision = tr("Le rendement affiché concerne la boucle répétée ; stock et accès à confirmer.")
        if rate is not None and isinstance(forecast.get("reference"), Mapping):
            decision = (
                tr("Estimation conditionnelle basée sur tes ventes à {0}").format(
                    forecast["destination"].get("station_name") or tr("station inconnue")
                )
                + ". "
                + decision
            )
        elif projection:
            decision = tr("Estimation indicative selon les règles") + ". " + decision
            decision += " " + tr("Classement selon l'hypothèse fondée sur le bénéfice ; aucune borne garantie.")
        if rate is not None or projection:
            decision += " " + tr("Confiance C.")
        personal_notice = _personal_coverage_notice(
            evaluation["automatic"]["remote"], has_reference=isinstance(forecast.get("reference"), Mapping), lang=lang
        )
        if personal_notice:
            decision += " " + personal_notice
        decision += " " + tr("Comparaison limitée aux données examinées") + "."
        if current_facts.get("status") == "blocked":
            decision += " " + tr("Conditions dans le système consulté : {0}.").format(tr("Conditions incompatibles"))
        decision += " " + tr("Données du {0} ; prix et état Powerplay à confirmer.").format(
            stamp(evaluation["automatic"]["remote"]["source_at"])
        )
        return figure, source, decision
    first_remote = admitted_remote_first(evaluation)
    unestimated_remote = admitted_remote_unestimated(evaluation)
    partial_remote = first_remote or unestimated_remote
    if partial_remote is not None:
        circuit, trips = partial_remote["circuit"], partial_remote["trips"]
        departure = evaluation["automatic"]["remote"]["departure"]
        commodity = circuit["evidence"]["purchase_quote"]["commodity"]
        source = tr("{0} t · {1} · première vente : {2} · {3} → {4} → {5}").format(
            number(circuit["quantity"]),
            sheet.marked_term(
                "commodity",
                commodity,
                terms_code if terms_code is not None else lang.code if lang is not None else None,
            ),
            duration(trips["first_sale"]["duration_seconds"]),
            departure.get("system_name") or tr("départ inconnu"),
            circuit["buy_port"].get("system_name") or tr("origine inconnue"),
            circuit["base"].get("system_name") or tr("destination inconnue"),
        )
        if evaluation["automatic"]["remote"].get("source_kind") == "role":
            source = tr("Configuration future") + " · " + source
        decision = tr("Durée et rendement de la boucle répétée inconnus ; stock et accès à confirmer.")
        personal_notice = _personal_coverage_notice(evaluation["automatic"]["remote"], has_reference=True, lang=lang)
        if personal_notice:
            decision += " " + personal_notice
        if current_facts.get("status") == "blocked":
            decision += " " + tr("Conditions dans le système consulté : {0}.").format(tr("Conditions incompatibles"))
        decision += " " + tr("Données du {0} ; prix et état Powerplay à confirmer.").format(
            stamp(evaluation["automatic"]["remote"]["source_at"])
        )
        return (
            tr("Première vente estimée") if first_remote is not None else tr("Durées et mérites inconnus"),
            source,
            decision,
        )
    reason = admitted_role_budget_refusal(evaluation)
    if reason is not None:
        labels = {
            "future_budget_unknown": N_("Soute totale ou réserves inconnues : vérifie la configuration."),
            "future_budget_invalid": N_("Les réserves dépassent la capacité ; ce budget futur est refusé."),
            "future_budget_zero": N_("Aucune place n'est prévue pour l'achat."),
        }
        return tr("Données incomplètes"), tr("Configuration future"), tr(labels[reason])
    purchase = admitted_remote_purchase(evaluation)
    if purchase is not None:
        quote, port = purchase["quote"], purchase["port"]
        source = tr("Stock observé : {0} t · {1} · achat à {2} ({3})").format(
            number(quote["supply"]),
            sheet.marked_term(
                "commodity",
                quote["commodity"],
                terms_code if terms_code is not None else lang.code if lang is not None else None,
            ),
            port.get("system_name") or tr("origine inconnue"),
            stamp(quote.get("observed_at")),
        )
        if evaluation["automatic"]["remote"].get("source_kind") == "role":
            source = tr("Configuration future") + " · " + source
        decision = tr("Aucun lieu de vente trouvé dans les données examinées.")
        personal_notice = _personal_coverage_notice(evaluation["automatic"]["remote"], has_reference=True, lang=lang)
        if personal_notice:
            decision += " " + personal_notice
        if current_facts.get("status") == "blocked":
            decision += " " + tr("Conditions dans le système consulté : {0}.").format(tr("Conditions incompatibles"))
        decision += " " + tr("Données du {0} ; prix et état Powerplay à confirmer.").format(
            stamp(evaluation["automatic"]["remote"]["source_at"])
        )
        return tr("Acheteur à trouver"), source, decision
    if admitted_remote_empty(evaluation):
        source = tr("Données examinées le {0}.").format(stamp(evaluation["automatic"]["remote"]["source_at"]))
        if evaluation["automatic"]["remote"].get("source_kind") == "role":
            source = tr("Configuration future") + " · " + source
        decision = tr("La couverture locale reste partielle.")
        personal_notice = _personal_coverage_notice(evaluation["automatic"]["remote"], has_reference=True, lang=lang)
        if personal_notice:
            decision += " " + personal_notice
        if current_facts.get("status") == "blocked":
            decision += " " + tr("Conditions dans le système consulté : {0}.").format(tr("Conditions incompatibles"))
        return (
            tr("Aucune boucle trouvée dans les données examinées."),
            source,
            decision,
        )
    remote_error = _visible_remote_error(evaluation)
    if remote_error is not None:
        quote_changed = remote_error == "remote_quote_changed"
        decision = (
            tr("Les données de la proposition ont changé. Sélectionne Rechercher à nouveau.")
            if quote_changed
            else tr("Recherche locale indisponible. Sélectionne Rechercher à nouveau.")
        )
        if current_facts.get("status") == "blocked":
            decision += " " + tr("Conditions dans le système consulté : {0}.").format(tr("Conditions incompatibles"))
        return (
            tr("Données de la proposition modifiées") if quote_changed else tr("Recherche indisponible"),
            tr("Évaluation des conditions"),
            decision,
        )
    if evaluation["activity_key"] == "sell_rare_goods" and (
        current_facts.get("rare_eligibility") != "eligible" or current_facts.get("status") == "blocked"
    ):
        automatic = evaluation.get("automatic") or {}
        source = (
            _personal_reference_source(automatic, lang=lang, terms_code=terms_code)
            if automatic.get("personal_reference")
            else tr("Évaluation des conditions")
        )
        decision = (
            tr("Conditions incompatibles")
            if current_facts.get("status") == "blocked"
            else tr("L'éligibilité de cette activité reste inconnue.")
        )
        codes = current_facts.get("reason_codes") or []
        codes = [code for code in codes if code not in {"confirm_rare_origin", "confirm_rare_stock"}]
        if current_facts.get("status") != "blocked":
            codes = [code for code in codes if code != "rare_activity_eligibility_unknown"]
        explanation = reason_text(codes, lang=lang, terms_code=terms_code)
        return (
            tr("Aucune proposition actuelle"),
            source,
            decision.rstrip(".") + (". " + explanation if explanation else "."),
        )
    scenario = evaluation.get("scenario") or {}
    facts = scenario.get("conditions") or evaluation.get("conditions") or {}
    decision = tr(WORDS.get(facts.get("status"), WORDS["verify"]))
    why = reason_text(facts.get("reason_codes") or [], lang=lang, terms_code=terms_code)
    automatic = evaluation.get("automatic") or {}
    forecast = automatic.get("forecast") or {}
    if (
        evaluation["activity_key"] == "sell_rare_goods"
        and not scenario
        and not automatic.get("stale")
        and forecast.get("status") == "conditional"
        and forecast.get("duration_seconds") is not None
    ):
        rate = forecast.get("merits_per_hour")
        figure = (
            tr("Estimation : ≈ {0} mérites/h").format(number(rate)) if rate is not None else tr("Mérites non estimés")
        )
        historical = forecast.get("historical_projection") or {}
        projection = forecast.get("rule_projection") or {}
        if rate is None and projection.get("merits_per_hour"):
            figure = tr("Estimation indicative : ≈ {0}–{1} mérites/h").format(
                *(number(value) for value in projection["merits_per_hour"])
            )
        elif rate is None and historical.get("merits_per_hour") is not None:
            figure = tr("Si ce gain historique se répétait : ≈ {0} mérites/h").format(
                number(historical["merits_per_hour"])
            )
        source = tr("{0} t · {1} · boucle estimée : {2} · {3} → {4}").format(
            number(forecast.get("quantity")),
            sheet.marked_term(
                "commodity",
                forecast.get("commodity") or "",
                terms_code if terms_code is not None else lang.code if lang is not None else None,
            ),
            duration(forecast["duration_seconds"]),
            (forecast.get("origin") or {}).get("system_name") or tr("origine inconnue"),
            (forecast.get("destination") or {}).get("system_name") or tr("destination inconnue"),
        )
        timing = forecast.get("timing") or {}
        assumptions = tr("Hypothèses : {0} s par saut · {1} s par escale · stock à confirmer.").format(
            number(timing.get("jump_seconds")),
            number(timing.get("stop_seconds")),
        )
        if "optimistic_native_range" in forecast.get("assumptions", ()):
            assumptions += " " + tr("Portée maximale native utilisée, estimation optimiste.")
        if "planned_empty_hold" in forecast.get("assumptions", ()):
            assumptions += " " + tr("Soute prévue vide au départ.")
        reference = forecast.get("reference") or historical.get("reference") or {}
        if reference.get("origin_unknown"):
            assumptions += " " + tr("Gain issu de ventes dont l'origine d'achat est inconnue.")
        if "access_and_legality_to_check" in forecast.get("assumptions", ()):
            assumptions += " " + tr("Accès et légalité à confirmer.")
        if projection:
            assumptions = (
                tr("Deux hypothèses : profit ou montant vendu, sans garantie du gain réel.") + " " + assumptions
            )
        elif rate is None and not historical:
            missing = [code for code in forecast.get("reasons", ()) if code in REASONS]
            if missing:
                assumptions = reason_text(missing, lang=lang, terms_code=terms_code) + " " + assumptions
        return figure, source, tr("Confiance C.") + " " + assumptions
    if evaluation.get("rare_plan_owner") == "native_circuit" and not scenario:
        automatic = evaluation.get("automatic") or {}
        reference_rate = automatic.get("merits_per_hour") if not automatic.get("stale") else None
        return (
            tr("Repère personnel conditionnel : ≈ {0} mérites/h").format(number(reference_rate))
            if reference_rate is not None
            else tr("Circuit détaillé plus bas")
            if (automatic.get("plan") or {}).get("proposals")
            else tr("Cadence inconnue"),
            _personal_reference_source(automatic, lang=lang, terms_code=terms_code)
            if automatic.get("personal_reference")
            else tr("Évaluation des conditions"),
            decision + ". " + why,
        )
    automatic = evaluation.get("automatic")
    if automatic is not None and not scenario:
        value = automatic.get("merits_per_hour")
        figure = "≈ " + tr("{0} mérites/h").format(number(value)) if value is not None else tr("Cadence inconnue")
        reward = automatic.get("reward_reference") if not automatic.get("stale") else None
        if reward and value is None:
            figure = tr("Cadence de mérites inconnue")
        plan = automatic.get("plan") or {}
        if value is None and plan.get("proposals"):
            proposal = plan["proposals"][0]
            figure = tr("Bénéfice calculé : {0} Cr").format(number(proposal.get("profit_credits")))
        elif value is None and plan.get("ranks"):
            figure = tr("Gain par rang au détail")
        source = (
            (tr("Repère historique non actualisé") if automatic.get("stale") else tr("Estimation automatique"))
            + " · "
            + tr("Équipement reçu le {0}.").format(stamp(automatic.get("equipment_at")))
        )
        name = automatic.get("ship_name")
        if automatic.get("stale"):
            figure = tr("Aucune proposition actuelle")
        if name:
            why = tr("Vaisseau : {0}.").format(name) + " " + why
        if evaluation["activity_key"] == "sell_rare_goods":
            why += " " + tr("Capacité : {0} t · portée maximale native : {1} AL.").format(
                number(automatic.get("capacity")), number(automatic.get("maximum_jump_range"), 1)
            )
            why += " " + tr("La portée maximale native ne permet pas de connaître la portée avec cette cargaison.")
        else:
            why += " " + tr("DPS nominal reçu : {0} · armes : {1}.").format(
                number(automatic.get("nominal_dps"), 1), number(automatic.get("weapon_count"))
            )
            why += " " + tr("Le DPS nominal ne prédit pas la cadence d'élimination.")
            if automatic.get("weapon_coverage_complete") is not True:
                why += " " + tr("Armement partiellement connu : les armes non identifiées ne valent pas zéro.")
        if automatic.get("duration_seconds") is not None:
            source += " · " + tr("Durée totale : {0}").format(duration(automatic["duration_seconds"]))
        if reward:
            source += " · " + _reward_figure(reward, lang=lang)
            source += " · " + tr("Observation du {0}.").format(stamp(reward.get("observed_at")))
        effort = automatic.get("effort_reference") if not automatic.get("stale") else None
        if effort:
            source += " · " + _effort_figure(effort, lang=lang)
        return figure, source, decision + ". " + why
    value = scenario.get("proposed_merits_per_hour")
    figure = (
        tr("Scénario : ≈ {0} mérites/h").format(number(value))
        if value is not None
        else tr("Aucune proposition actuelle")
        if facts.get("status") == "blocked"
        else tr("Gain à définir")
    )
    source = tr("Scénario — hypothèses saisies") if scenario else tr("Évaluation des conditions")
    effort = scenario.get("effort_per_hour")
    if effort is not None:
        source += " · " + (
            tr("{0} t/h supposées")
            if evaluation["activity_key"] == "sell_rare_goods"
            else tr("{0} éliminations/h supposées")
        ).format(number(effort, 1))
    if scenario.get("total_seconds") is not None:
        source += " · " + tr("Durée totale : {0}").format(duration(scenario["total_seconds"]))
    source += " · " + (
        tr("Saisie du {0}").format(stamp(scenario.get("entered_at")))
        if scenario
        else tr("Calcul du {0}").format(stamp(evaluation.get("computed_at")))
    )
    if scenario and "assumed_gain" in scenario.get("missing", []):
        why += " " + (
            tr("Renseigne le gain supposé du lot pour chiffrer les mérites.")
            if evaluation["activity_key"] == "sell_rare_goods"
            else tr("Renseigne le gain supposé par élimination pour chiffrer les mérites.")
        )
    cargo = facts.get("cargo")
    if cargo is not None:
        why += " " + tr("Soute : {0} t au total · {1} t occupées · {2} t libres.").format(
            number(cargo.get("capacity")), number(cargo.get("occupied")), number(cargo.get("free"))
        )
    return figure, source, decision + ". " + why


def _personal_reference_source(
    automatic: Mapping[str, Any], *, lang: Lang | None = None, terms_code: str | None = None
) -> str:
    """The retained group's dates and ship never borrow the current or future loadout."""
    tr = i18n.tr if lang is None else lang.tr
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    reference = automatic.get("personal_reference") or {}
    model = ship_name(reference.get("ship")) or tr("vaisseau inconnu")
    parts = [reference.get("ship_name"), model, reference.get("ship_ident")]
    identity = " · ".join(dict.fromkeys(value for value in parts if isinstance(value, str) and value.strip()))
    first, last = reference.get("first_at"), reference.get("last_at")
    period = stamp(first) if first == last else tr("{0} → {1}").format(stamp(first), stamp(last))
    result = tr("Repère historique · {0} · {1} · lot {2} t.").format(
        identity, period, number(reference.get("quantity"))
    )
    if reference.get("commodity"):
        language = terms_code if terms_code is not None else lang.code if lang is not None else None
        result += " · " + sheet.marked_term("commodity", reference["commodity"], language)
    return result


def _reward_figure(reference: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    tr = i18n.tr if lang is None else lang.tr
    number = _number if lang is None else partial(_number, lang=lang)
    value = reference.get("reward_events_per_hour")
    return (
        tr("Notifications de récompense reçues : {0}/h.").format(number(value))
        if value is not None
        else tr("Cadence des notifications de récompense inconnue.")
    )


def _effort_figure(reference: Mapping[str, Any], *, lang: Lang | None = None) -> str:
    """Keep the latest trip distinct from the notification cohort's denominator."""
    tr = i18n.tr if lang is None else lang.tr
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    duration = _duration if lang is None else partial(_duration, lang=lang)
    if reference.get("elapsed_seconds") is None:
        return tr("Dernière sortie de cette configuration : durée inconnue.")
    return tr("Dernière sortie : {0} du départ à l'amarrage, dont {1} en zones reçues · {2}.").format(
        duration(reference.get("elapsed_seconds")),
        duration(reference.get("in_zone_seconds")),
        stamp(reference.get("observed_at")),
    )


def _effort_details(reference: Mapping[str, Any], section: sheet.Section, *, lang: Lang | None = None) -> None:
    tr = i18n.tr if lang is None else lang.tr
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    format_duration = _duration if lang is None else partial(_duration, lang=lang)
    section.p(_effort_figure(reference, lang=lang))
    reasons = dict.fromkeys(
        tr(EFFORT_REASONS[code])
        for code in (reference.get("coverage") or {}).get("reason_codes") or []
        if code in EFFORT_REASONS
    )
    for message in reasons:
        section.note(message)
    if reference.get("elapsed_seconds") is None:
        if not reasons:
            section.note(
                tr(
                    "Identité, configuration, bornes ou couverture de lecture insuffisantes "
                    "pour attribuer une sortie complète."
                )
            )
        return
    section.p(
        tr("Sortie : journaux {0} → {1} · {2} → {3}.").format(
            number(reference.get("start_event_id")),
            number(reference.get("end_event_id")),
            stamp(reference.get("started_at")),
            stamp(reference.get("ended_at")),
        )
    )
    for interval in reference.get("zone_intervals") or []:
        section.p(
            tr("Zone de la sortie : journaux {0} → {1} · {2} → {3} · {4}.").format(
                number(interval.get("start_event_id")),
                number(interval.get("end_event_id")),
                stamp(interval.get("started_at")),
                stamp(interval.get("ended_at")),
                format_duration(interval.get("seconds")),
            )
        )
    if reference.get("in_zone_seconds") is None:
        section.note(tr("Intervalle de zone incomplet ou hors des bornes : le temps total en zone reste inconnu."))
    section.note(
        tr(
            "Cette sortie datée est distincte des passages du repère de notifications ; "
            "elle ne produit aucun nouveau taux."
        )
    )
    section.note(
        tr(
            "L'amarrage ne prouve pas un retour au port de départ ; "
            "recherche, attente et réparations ne sont pas séparées."
        )
    )


def _reward_details(reference: Mapping[str, Any], section: sheet.Section, *, lang: Lang | None = None) -> None:
    """Present the owner's zone denominator and native references, without arithmetic."""
    tr = i18n.tr if lang is None else lang.tr
    ntr = i18n.ntr if lang is None else lang.ntr
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    format_duration = _duration if lang is None else partial(_duration, lang=lang)
    duration = reference.get("duration") or {}
    count = reference.get("reward_event_count") or 0
    section.p(
        ntr("{0} notification reçue sur {1} en zone.", "{0} notifications reçues sur {1} en zone.", count).format(
            number(count), format_duration(duration.get("seconds"))
        )
    )
    passages = duration.get("complete_count") or 0
    section.p(
        ntr(
            "{0} passage complet, dont {1} sans notification de récompense.",
            "{0} passages complets, dont {1} sans notification de récompense.",
            passages,
        ).format(number(passages), number(duration.get("zero_reward_count")))
    )
    section.p(
        tr("Configuration : journal {0} · observation du {1}.").format(
            number((reference.get("loadout_ref") or {}).get("event_id")), stamp(reference.get("observed_at"))
        )
    )
    for interval in duration.get("intervals") or []:
        section.p(
            tr("Passage : journaux {0} → {1} · {2} → {3} · {4}.").format(
                number(interval.get("start_event_id")),
                number(interval.get("end_event_id")),
                stamp(interval.get("started_at")),
                stamp(interval.get("ended_at")),
                format_duration(interval.get("seconds")),
            )
        )
    section.p(
        tr("Notifications : journaux {0}.").format(
            ", ".join(number(identity) for identity in reference.get("reward_event_ids") or []) or tr("aucun")
        )
    )
    if (reference.get("coverage") or {}).get("complete") is not True:
        section.note(tr("Couverture des notifications incomplète ; la cadence reste inconnue."))
    if duration.get("partial_count"):
        section.note(tr("Les passages partiels restent hors du dénominateur."))
    section.note(tr("Nombre de victimes distinctes : inconnu."))
    section.note(tr("Temps de recherche : inconnu."))
    section.note(tr("Durée du décollage à l'appontage pour les passages de ce repère : inconnue."))
    section.note(tr("Ce repère décrit les passages reçus ; il ne prouve pas une activité en cours."))


def details(
    evaluations: Sequence[Mapping[str, Any]], *, lang: Lang | None = None, terms_code: str | None = None
) -> list[sheet.Section]:
    """Count all evaluations opened, with entered assumptions counted separately."""
    tr = i18n.tr if lang is None else lang.tr
    ntr = i18n.ntr if lang is None else lang.ntr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    format_duration = _duration if lang is None else partial(_duration, lang=lang)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    if not evaluations:
        return []
    count = len(evaluations)
    title = ntr(
        "Détail des évaluations locales · {0} évaluation", "Détail des évaluations locales · {0} évaluations", count
    )
    section = sheet.Section(title.format(number(count)), key=DETAIL_KEY)
    assumptions = sum(item.get("scenario") is not None for item in evaluations)
    section.p(ntr("{0} hypothèse saisie", "{0} hypothèses saisies", assumptions).format(number(assumptions)))
    section.note(
        tr(
            "Les hypothèses restent en mémoire pour ce contexte et disparaissent à la fermeture d'Emerit "
            "ou lors d'un changement de contexte."
        )
    )
    section.note(tr("Ces évaluations ne changent pas le classement, le bandeau ou les partages."))
    for item in evaluations:
        family = item["activity_key"]
        section.strong(sheet.BlockText(marked("activity", family), f"activity:{family}"))
        figure, source, decision = summary(item, lang=lang, terms_code=code)
        section.p(decision)
        current = item.get("conditions") or {}
        if current.get("status") == "blocked" and (
            admitted_remote(item) is not None
            or admitted_remote_first(item) is not None
            or admitted_remote_unestimated(item) is not None
            or admitted_remote_purchase(item) is not None
            or admitted_remote_empty(item)
            or _visible_remote_error(item) is not None
        ):
            local_reasons = reason_text(current.get("reason_codes") or [], lang=lang, terms_code=code)
            if local_reasons:
                section.p(tr("Conditions du système consulté : {0}").format(local_reasons))
        section.p(figure + " · " + source)
        facts = (item.get("scenario") or {}).get("conditions") or item.get("conditions") or {}
        automatic = item.get("automatic") or {}
        received_remote = _current_remote(item)
        role_source = received_remote is not None and received_remote.get("source_kind") == "role"
        if not role_source:
            section.p(tr("Équipement reçu le {0}.").format(stamp(facts.get("equipment_at"))))
        reward = automatic.get("reward_reference") if not automatic.get("stale") else None
        if reward and not item.get("scenario"):
            _reward_details(reward, section, lang=lang)
        effort = automatic.get("effort_reference") if not automatic.get("stale") else None
        if effort and not item.get("scenario"):
            _effort_details(effort, section, lang=lang)
        remote = admitted_remote(item)
        partial_remote = admitted_remote_first(item) or admitted_remote_unestimated(item)
        if remote is not None or partial_remote is not None:
            route = (remote or partial_remote)["circuit"]
            identity = (route.get("evidence") or {}).get("rarity") or {}
            if identity.get("status") == "catalogue":
                section.p(tr("Marchandise rare du catalogue EDCD/EDDI."))
            elif identity.get("status") == "explicit":
                section.p(tr("Marché du relevé de rareté : {0}.").format(identity.get("market_id")))
                section.p(
                    tr("Rareté relevée dans une capture locale : {0}.").format(stamp(identity.get("observed_at")))
                )
            if identity.get("conflicting_report"):
                section.note(
                    tr("Relevé contraire au marché {0}, le {1}.").format(
                        identity.get("conflicting_market_id"), stamp(identity.get("conflicting_at"))
                    )
                )
        if role_source and (remote is not None or partial_remote is not None):
            route = (remote or partial_remote)["circuit"]
            context = route.get("source_context") or {}
            budget = context.get("future_budget") or {}
            limit = (route.get("limits") or {}).get("future_purchase_budget")
            if type(limit) is int and limit >= 0:
                section.p(
                    tr("Budget d'achat prévu : {0} t · charge et place actuelles inconnues.").format(number(limit))
                )
            for name, label in (("capacity", N_("Soute totale")), ("reserves", N_("Tonnes réservées"))):
                proof = budget.get(name) or {}
                if type(proof.get("value")) is int and proof["value"] >= 0:
                    section.p(tr("{0} : {1} t").format(tr(label), number(proof["value"])))
            section.note(
                tr(
                    "Le budget d'achat ne prouve pas la place libre actuelle ; "
                    "les réserves ne prouvent pas la masse embarquée."
                )
            )
        if partial_remote is not None:
            route = partial_remote["circuit"]
            departure = automatic["remote"]["departure"]
            section.p(
                tr("Trajet jusqu'à la première vente : {0} → {1} → {2} · {3}.").format(
                    departure.get("system_name") or tr("départ inconnu"),
                    route["buy_port"].get("system_name") or tr("origine inconnue"),
                    route["base"].get("system_name") or tr("destination inconnue"),
                    format_duration(partial_remote["trips"]["first_sale"].get("duration_seconds")),
                )
            )
            section.note(tr("Durée et rendement de la boucle répétée inconnus ; stock et accès à confirmer."))
        forecast = remote["forecast"] if remote is not None else automatic.get("forecast") or {}
        if forecast.get("status") == "conditional" and not automatic.get("stale") and not item.get("scenario"):
            origin, target = forecast.get("origin") or {}, forecast.get("destination") or {}
            if remote is not None:
                departure = automatic["remote"]["departure"]
                section.p(
                    tr("Trajet jusqu'à la première vente : {0} → {1} → {2} · {3}.").format(
                        departure.get("system_name") or tr("départ inconnu"),
                        origin.get("system_name") or tr("origine inconnue"),
                        target.get("system_name") or tr("destination inconnue"),
                        format_duration(remote["trips"]["first_sale"].get("duration_seconds")),
                    )
                )
            section.p(
                tr("Boucle prévue : {0} → {1} → {0}.").format(
                    target.get("system_name") or tr("destination inconnue"),
                    origin.get("system_name") or tr("origine inconnue"),
                )
            )
            section.p(
                tr("Prix d'achat du {0} · prix de vente du {1}.").format(
                    stamp((forecast.get("purchase_quote") or {}).get("observed_at")),
                    stamp((forecast.get("sale_quote") or {}).get("observed_at")),
                )
            )
            reference = forecast.get("reference")
            historical = forecast.get("historical_projection") or {}
            projection = forecast.get("rule_projection") or {}
            if (forecast.get("sale_quote") or {}).get("source") == "native_personal_sale":
                section.note(tr("Prix de vente observé lors d'une transaction personnelle."))
            if reference:
                section.p(
                    tr("Repère de ventes avec mérites appariés du {0} au {1} : {2} mérites/t.").format(
                        stamp(reference.get("first_at")),
                        stamp(reference.get("last_at")),
                        number(reference.get("merits_per_ton"), 2),
                    )
                )
                section.note(tr("Le gain suppose les mêmes prix et conditions de paiement ; il n'est pas garanti."))
                comparison = forecast.get("comparison_rule_projection") or {}
                comparison_rates = comparison.get("merits_per_hour") if isinstance(comparison, Mapping) else None
                if (
                    isinstance(comparison_rates, (list, tuple))
                    and len(comparison_rates) == 2
                    and all(_finite_nonnegative(value) for value in comparison_rates)
                ):
                    section.p(
                        tr("≈ {0} / {1} mérites/h · hypothèses bénéfice / montant vendu").format(
                            *(number(value) for value in comparison_rates)
                        )
                    )
                    section.note(tr("Ces deux hypothèses ne garantissent pas le gain réel."))
                if reference.get("origin_unknown"):
                    section.note(
                        tr("L'origine des lots vendus n'est pas connue ; leur gain sert seulement d'hypothèse.")
                    )
            elif projection:
                section.p(
                    tr("Achat : {0} Cr/t à {1} · vente : {2} Cr/t à {3}.").format(
                        number((forecast.get("purchase_quote") or {}).get("price")),
                        origin.get("station_name") or tr("station inconnue"),
                        number((forecast.get("sale_quote") or {}).get("price")),
                        target.get("station_name") or tr("station inconnue"),
                    )
                )
                section.p(
                    tr(
                        "Hypothèse profit : {0} mérites par boucle · hypothèse montant vendu : {1} mérites par boucle."
                    ).format(*(number(value) for value in projection["merits"]))
                )
                section.note(tr("Cette plage compare deux hypothèses ; elle ne garantit pas le gain réel."))
                section.p(
                    tr(
                        "Hypothèse communautaire : 1 mérite pour {0} Cr, avant modificateurs. Source du {1} : {2}"
                    ).format(
                        number(projection.get("credits_per_merit")),
                        projection.get("source_date"),
                        projection.get("source"),
                    )
                )
                section.p(
                    tr("Facteurs appliqués : effet Powerplay ×{0} · éthique de puissance ×{1} · escadron ×{2}.").format(
                        number(projection.get("effect_factor"), 2),
                        number(projection.get("ethos_factor"), 2),
                        number(projection.get("squadron_factor"), 2),
                    )
                )
                if "squadron_bonus_not_included" in projection.get("assumptions", ()):
                    section.note(tr("Bonus d'escadron inconnu : aucun bonus ajouté."))
                if "variable_defence_modifiers_not_included" in projection.get("assumptions", ()):
                    section.note(tr("Les modificateurs variables de défense du système ne sont pas inclus."))
            elif historical:
                reference = historical["reference"]
                section.p(
                    tr("Vente observée le {0} : {1} t · {2} mérites attribués.").format(
                        stamp(reference["last_at"]),
                        number(historical["quantity"]),
                        number(historical["merits"]),
                    )
                )
                section.p(
                    tr("État Powerplay : {0} lors de la vente → {1} pour cette prévision.").format(
                        marked("pp_state", reference["historical_state"]),
                        marked("pp_state", reference["current_state"]),
                    )
                )
                section.p(
                    tr("Scénario pour la même quantité, sur une durée de boucle prévue de {0}.").format(
                        format_duration(historical["duration_seconds"])
                    )
                )
                section.note(
                    tr("Le rendement actuel n'est pas estimé. Rien ne garantit que ce gain historique se répéterait.")
                )
                if reference.get("origin_unknown"):
                    section.note(
                        tr("L'origine des lots vendus n'est pas connue ; leur gain sert seulement d'hypothèse.")
                    )
            else:
                missing = [code for code in forecast.get("reasons", ()) if code in REASONS]
                section.note(
                    reason_text(missing, lang=lang, terms_code=code)
                    if missing
                    else tr(
                        "Aucune vente appariée compatible pour estimer les mérites ; "
                        "quantité et durée restent estimées."
                    )
                )
            handling = (forecast.get("timing") or {}).get("purchase_handling_seconds")
            if (forecast.get("timing") or {}).get("jump_basis") == "received":
                section.note(tr("Le temps par saut provient des trajets reçus pour cette configuration."))
            if handling is not None:
                section.p(
                    tr("Temps d'achat observé de l'amarrage au départ : {0}, ajouté à l'escale prévue.").format(
                        format_duration(handling)
                    )
                )
            section.note(tr("Le stock daté ne garantit ni ton allocation personnelle ni sa disponibilité au retour."))
            if remote is None:
                section.note(tr("La durée ne comprend pas le trajet initial jusqu'à la base de cette boucle."))
        plan = automatic.get("plan")
        current = item.get("conditions") or {}
        rare_admitted = item["activity_key"] != "sell_rare_goods" or (
            current.get("rare_eligibility") == "eligible" and current.get("status") != "blocked"
        )
        if plan is not None and item.get("rare_plan_owner") != "native_circuit" and rare_admitted:
            _plan_details(item["activity_key"], plan, section, lang=lang, terms_code=code)
        scenario = item.get("scenario") or {}
        if scenario:
            section.p(
                tr("Quantité envisagée : {0} · gain supposé : {1} mérites · durée totale : {2}.").format(
                    number(scenario.get("quantity")),
                    number(scenario.get("assumed_gain")),
                    format_duration(scenario.get("total_seconds")),
                )
            )
            section.p(
                tr("Gain supposé du lot : {0} mérites · arithmétique : {1} mérites/h.").format(
                    number(scenario.get("assumed_lot_merits")), number(scenario.get("arithmetic_merits_per_hour"))
                )
            )
            section.note(
                tr("Le gain saisi concerne tout le lot ; il n'est pas multiplié par le tonnage.")
                if scenario.get("gain_basis") == "lot"
                else tr(
                    "Le gain saisi est une hypothèse moyenne par élimination ; "
                    "l'équipe et le DPS ne le multiplient pas."
                )
            )
        if reward and not scenario:
            section.note(tr("La durée du repère couvre seulement les passages complets dans la zone typée."))
            continue
        if partial_remote is not None:
            continue
        section.note(
            tr("La durée comprend retour, achat, trajet, attente et vente.")
            if item["activity_key"] == "sell_rare_goods"
            else tr("La durée comprend combat ou recherche, trajets, attente, réarmement et réparation.")
        )
    return [section]


def _plan_details(
    family: str,
    plan: Mapping[str, Any],
    section: sheet.Section,
    *,
    lang: Lang | None = None,
    terms_code: str | None = None,
) -> None:
    """Present the calculation owner's dated local plans, without new arithmetic."""
    tr = i18n.tr if lang is None else lang.tr
    ntr = i18n.ntr if lang is None else lang.ntr
    code = (terms_code if terms_code is not None else lang.code) if lang is not None else None
    number = _number if lang is None else partial(_number, lang=lang)
    stamp = _stamp if lang is None else partial(_stamp, lang=lang)
    marked = sheet.marked_term if lang is None else partial(sheet.marked_term, lang=code)
    if family == "sell_rare_goods":
        proposals = plan.get("proposals") or []
        section.strong(tr("Propositions de ventes rares · {0}").format(number(len(proposals))))
        if not proposals:
            from emerit.rare_circuit_present import empty_summary

            section.p(empty_summary(plan, lang=lang))
            return
        if plan.get("scenario") in {"empty_hold_plan", "empty_hold_assumption"}:
            section.note(tr("Plan avec une soute vide ; le chargement réel de ce vaisseau reste inconnu."))
        section.note(tr("Le stock reçu ne garantit pas ton allocation personnelle ni sa disponibilité à l'arrivée."))
        section.note(tr("Le bénéfice calculé suppose que les prix relevés seront encore proposés à l'arrivée."))
        section.note(tr("Accès aux marchés et légalité à confirmer pour le vaisseau choisi."))
        from emerit.rare_circuit_present import REASONS as CIRCUIT_REASONS
        from emerit.rare_circuit_present import proposal_payload

        for proposal in proposals:
            section.p(tr("Origine : {0}").format(proposal.get("origin_system") or tr("inconnu")))
            section.p(
                tr("Stock : {0} t · demande : {1} t").format(
                    number(proposal.get("stock")), number(proposal.get("demand"))
                )
            )
            section.p(
                tr("{0} : {1} → {2} · {3} t · bénéfice calculé : {4} Cr.").format(
                    marked("commodity", proposal.get("commodity")),
                    proposal.get("origin_station") or tr("marché d'origine inconnu"),
                    proposal.get("sale_station") or tr("marché de vente inconnu"),
                    number(proposal.get("quantity")),
                    number(proposal.get("profit_credits")),
                )
            )
            payload = proposal_payload(proposal)
            if (
                payload is not None
                and payload[0] == "circuit"
                and any(
                    reason in (payload[1].get("reasons") or ())
                    for reason in ("cargo_load_unknown", "cargo_load_inconsistent")
                )
            ):
                section.note(tr(CIRCUIT_REASONS["cargo_load_unknown"]))
            section.p(
                tr("Prix d'achat du {0} · prix de vente du {1} · rareté relevée le {2}.").format(
                    stamp(proposal.get("purchase_price_at")),
                    stamp(proposal.get("sale_price_at")),
                    stamp(proposal.get("rarity_at")),
                )
            )
            jumps = proposal.get("optimistic_standard_jumps")
            section.p(tr("Distance entre ces systèmes : {0} AL").format(number(proposal.get("distance_ly"), 1)))
            if jumps is not None:
                section.p(
                    ntr(
                        "Minimum optimiste : {0} saut standard", "Minimum optimiste : {0} sauts standards", jumps
                    ).format(number(jumps))
                )
        section.note(tr("Sauts calculés à la portée maximale native ; trajet réel, portée chargée et durée inconnus."))
    elif family == "power_kills":
        ranks = plan.get("ranks") or []
        if not ranks:
            section.p(tr("Aucun gain local exploitable par élimination ; armement et conditions restent évalués."))
            return
        samples = (plan.get("coverage") or {}).get("samples", 0)
        section.p(
            ntr(
                "Gain de base local mesuré le {0} · {1} observation · confiance C.",
                "Gain de base local mesuré le {0} · {1} observations · confiance C.",
                samples,
            ).format(stamp(plan.get("unit_at")), number(samples))
        )
        section.note(tr("Ces paiements locaux sont communs aux vaisseaux et peuvent provenir d'un autre vaisseau."))
        section.p(
            tr("Référence de la règle : {0}.").format(
                tr(plan["law_source"]) if plan.get("law_source") else tr("inconnue")
            )
        )
        for rank in ranks:
            section.p(
                marked("combat_rank", rank["rank"])
                + " · "
                + tr("Gain conditionnel par élimination, selon le rang de la cible · {0} mérites.").format(
                    number(rank.get("merits"))
                )
                + " · "
                + (
                    tr("Rang couvert par les mesures documentées de la règle")
                    if rank.get("measured_rank") is True
                    else tr("Gain extrapolé selon la règle")
                )
            )
        sources = plan.get("unit_sources") or []
        shown = sources[:3]
        section.strong(tr("Aperçu des paiements retenus"))
        section.p(tr("Paiements affichés : {0} sur {1} retenus.").format(number(len(shown)), number(len(sources))))
        for source in shown:
            merits_id = source.get("merits_event_id")
            reference = (
                tr("référence de mérites {0}").format(merits_id)
                if merits_id is not None
                else tr("référence de mérites indisponible dans ces relevés")
            )
            section.p(
                tr("{0} · {1} · rang {2} · {3} mérites · entrée de journal {4} · {5}.").format(
                    stamp(source.get("at")),
                    tr("Meurtre") if source.get("murder") is True else tr("Prime de chasse"),
                    marked("combat_rank", source.get("rank")),
                    number(source.get("merits")),
                    source.get("event_id") if source.get("event_id") is not None else tr("inconnue"),
                    reference,
                )
            )
        omitted = len(sources) - len(shown)
        if omitted:
            section.note(
                ntr("{0} autre paiement non affiché.", "{0} autres paiements non affichés.", omitted).format(
                    number(omitted)
                )
            )
        section.note(tr("Le calcul utilise tous les paiements retenus."))
        section.note(tr("Les rangs non mesurés sont extrapolés par la règle ; aucun paiement n'est garanti."))
        section.note(tr("Cette mesure ne prédit ni la cadence de ce vaisseau ni le gain d'un combat en zone."))
