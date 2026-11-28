# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Private BGS goal presentation, with explicit language and game term ownership."""

from __future__ import annotations

from typing import Any

from emerit import bgs_goals, i18n, sheet
from emerit.i18n import N_, Lang
from emerit.msg import Ctx, Msg, Pct, Pts, Term, say
from emerit.rules import GameRules, StateKnowledge

_MESSAGES = {
    "BGO-M01": N_("Objectif pour {faction} dans {system} : {goal}."),
    "BGO-M02": N_(
        "Au dernier relevé, l’écart avec {opponent} est de {gap} points d’influence. Un "
        "conflit peut survenir si des factions éligibles se rejoignent ; cet écart n’est "
        "pas le nombre de points d’influence que ta faction doit gagner seule."
    ),
    "BGO-M03": N_(
        "Le plancher de {floor} provient d’un guide communautaire. La frontière exacte et "
        "les autres conditions de déclenchement restent à confirmer."
    ),
    "BGO-M04": N_("Le conflit reçu est {type}, en phase {phase}. Il prime sur une estimation de son type."),
    "BGO-M05": N_("Ce conflit est déjà actif : l’éviter n’est plus possible à cette phase. Ton objectif est conservé."),
    "BGO-M06": N_(
        "Cette action favorise {direction} pour {faction}. La position de la jauge, le "
        "seuil et le progrès vers {state} ne sont pas connus."
    ),
    "BGO-M07": N_("Soutenir l’économie peut aussi augmenter l’influence et rapprocher une rivale."),
    "BGO-M08": N_("L’état {state} est déjà annoncé ou actif. Baisser l’influence ne garantit pas son annulation."),
    "BGO-M09": N_(
        "Les bornes et la marge de veille sont ta politique de suivi, pas des seuils du "
        "jeu ni une garantie d’éviter un conflit."
    ),
    "BGO-M10": N_(
        "Pour cette action, bénéficiaire : {beneficiary} ; victime : {victim}. Vérifie {missing} avant d’agir."
    ),
    "BGO-M11": N_("Propriétaire ou service non confirmé : cherche un lieu tenu par {faction} proposant {service}."),
    "BGO-M12": N_(
        "Cet état reste consultable. Les connaissances disponibles ne permettent pas de "
        "proposer une méthode fiable pour le provoquer."
    ),
    "BGO-M13": N_("Ce relevé est ancien ou incomplet : {missing}. Le conseil reste conditionnel."),
    "BGO-M14": N_(
        "Cet état est en récupération ou seulement historique. Sa présence dans les "
        "données ne prouve pas qu’il est encore actif."
    ),
    "M10-variant1": N_("Pour cette action, bénéficiaire : {beneficiary}. Vérifie {missing} avant d’agir."),
    "M10-variant2": N_("Pour cette action, bénéficiaire : {beneficiary} ; victime : {victim}."),
    "M10-variant3": N_("Pour cette action, bénéficiaire : {beneficiary}."),
}
_MODE_LABELS = {
    "avoid_conflict": N_("Éviter un conflit"),
    "prepare_conflict": N_("Préparer un conflit"),
    "favor_state": N_("Favoriser un état"),
    "resolve_state": N_("Répondre à un état reçu"),
    "observe_state": N_("Observer un état"),
    "maintain_influence": N_("Maintenir une plage d’influence"),
}
_PHASES = {
    "active": Ctx("bgs_goal_phase", "Actif"),
    "pending": Ctx("bgs_goal_phase", "En attente"),
    "recovering": Ctx("bgs_goal_phase", "En récupération"),
    "historical": Ctx("bgs_goal_phase", "Historique seulement"),
    "absent": Ctx("bgs_goal_phase", "Aucun état signalé"),
}
_STATUSES = {
    "ready": N_("Conditions remplies pour les actions proposées"),
    "conditional": N_("Conseil conditionnel"),
    "observation": N_("Observation"),
    "blocked": N_("Objectif temporairement bloqué"),
    "unavailable": N_("Conseil indisponible"),
}
_REASONS = {
    "state_phase_unknown": N_(
        "La phase actuelle de cet état n’est pas confirmée. Vérifie-la en jeu avant de choisir une réponse."
    ),
    "choice_required": N_(
        "Les autres paires demandent des stratégies différentes. Choisis une faction "
        "adverse avant de décider quelles actions mener."
    ),
    "observed_response_missing": N_(
        "L’effet d’une réponse adaptée à cet état n’a pas été observé. Vérifie les "
        "missions et leur bénéficiaire avant d’agir."
    ),
    "faction_present": N_("Faction visée non présente dans le dernier relevé."),
    "influence_in_range": N_("Dans la plage choisie : surveiller les autres factions."),
    "stop_faction_support": N_("Au-dessus de la plage choisie : arrêter le soutien à cette faction."),
    "influence_below_range": N_("Sous la plage choisie : envisager un soutien à cette faction."),
    "prepare_pair": N_("Réduire l’écart avec la faction adverse choisie."),
    "avoid_pairs": N_("Augmenter les écarts d’influence en vérifiant toutes les autres paires."),
    "influence_unknown": N_("Influence non connue : vérifier avant d’agir."),
}
_ACTION_LABELS = {
    "BGO-A01": N_("Vendre des marchandises légales avec bénéfice"),
    "BGO-A02": N_("Chercher une mission adaptée à cet objectif"),
    "BGO-A03": N_("Encaisser des primes émises par {faction}"),
    "BGO-A04": N_("Chercher des missions alimentaires adaptées"),
    "BGO-A05": N_("Chercher des missions médicales adaptées"),
    "BGO-A06": N_("Vérifier une livraison de {commodity} adaptée à cet état"),
    "BGO-A07": N_("Vérifier une livraison de {commodity} adaptée à cet état"),
    "BGO-A08": N_("Chercher une mission de restauration de l’alimentation adaptée"),
    "BGO-A09": N_("Chercher une opération contre les pirates adaptée"),
    "BGO-A10": N_("Soutenir le camp de la faction dans le conflit actif"),
    "BGO-A11": N_("Chercher des actions sans combat adaptées à l’état {state} en phase active"),
    "BGO-A12": N_("Vérifier une action négative contre {faction}"),
    "BGO-A13": N_("Soutenir l’influence de la faction {faction}"),
    "BGO-A14": N_("Vérifier les faits sur place avant d’agir"),
}
_CONDITIONS = {
    "strategy_choice": N_("Stratégie compatible avec les autres paires à choisir"),
    "missing_response_effect": N_("Effet observé d’une réponse adaptée"),
    "continued_support_state": N_("Autre état possible sous un soutien prolongé"),
    "system_identity": N_("Système identifié"),
    "faction_present": N_("Faction présente"),
    "mode_supported": N_("Intention prise en charge"),
    "opponent_present": N_("Faction adverse présente et distincte"),
    "conflict_preference_known": N_("Type souhaité connu"),
    "state_capability": N_("Effet ou réponse documenté pour cet état"),
    "state_current": N_("État reçu dans une phase pertinente"),
    "goal_evidence": N_("Relevé récent et attribué"),
    "influence_not_frozen": N_("Influence non bloquée par un conflit actif"),
    "pair_gap": N_("Écart d’influence"),
    "policy_pair_near": N_("Marge de veille personnelle"),
    "community_floor": N_("Plancher communautaire par faction"),
    "type_to_confirm": N_("Éligibilité et type de conflit à vérifier"),
    "received_conflict": N_("Type de conflit reçu"),
    "conflict_phase": N_("Phase du conflit reçu"),
    "conflict_preference_mismatch": N_("Le type reçu diffère du type souhaité"),
    "meeting_unconfirmed": N_("Influences proches : déclenchement à confirmer"),
    "alternative_pair_countereffects": N_("Effets possibles sur les autres paires"),
    "influence_policy": N_("Plage d’influence personnelle"),
    "stop_faction_support": N_("Arrêter le soutien à cette faction"),
    "missing_evidence": N_("Information manquante"),
    "observed_state": N_("État relevé"),
    "station_owner": N_("Propriétaire du lieu"),
    "market_service": N_("Service de marché"),
    "receiving_service": N_("Service de réception adapté"),
    "commodity_legality": N_("Légalité de la marchandise"),
    "commodity_demand": N_("Demande pour la marchandise"),
    "sale_profit": N_("Bénéfice de la vente"),
    "mission_attribution": N_("Bénéficiaire et victime de la mission"),
    "mission_effect": N_("Effet de la mission"),
    "bounty_issuer": N_("Faction émettrice des primes"),
    "bounty_service": N_("Service d’encaissement des primes"),
    "jurisdiction": N_("Juridiction et risque de crime"),
    "government_effect": N_("Effet adapté au gouvernement"),
    "state_active_or_pending": N_("État actif ou annoncé"),
    "food_mission": N_("Mission alimentaire adaptée"),
    "medical_mission": N_("Mission médicale adaptée"),
    "affected_destination": N_("Destination touchée par cet état"),
    "restoration_mission": N_("Mission de restauration de l’alimentation"),
    "anti_pirate_effect": N_("Effet de l’action contre les pirates"),
    "response_attribution": N_("Bénéficiaire et victime de la réponse"),
    "active_received_war": N_("Conflit reçu en phase active compatible avec ces actions"),
    "active_received_election": N_("Conflit reçu en phase active compatible avec ces actions"),
    "conflict_camp": N_("Camp du conflit"),
    "conflict_activity": N_("Action adaptée au conflit"),
    "noncombat_effect": N_("Effet d’une action sans combat"),
    "explicit_negative_goal": N_("Objectif négatif explicitement choisi"),
    "victim_asset_owner": N_("Victime ou propriétaire du bien visé"),
    "negative_effect": N_("Effet négatif de l’action"),
    "influence_support_attribution": N_("Bénéficiaire du soutien d’influence"),
}
_CONDITION_STATUS = {
    "met": Ctx("bgs_goal_condition", "Remplie"),
    "unmet": Ctx("bgs_goal_condition", "Non remplie"),
    "unknown": Ctx("bgs_goal_condition", "Inconnue"),
}
_DIRECTION_LABELS = {
    ("economy", 1): N_("une amélioration de l’économie"),
    ("economy", -1): N_("une dégradation de l’économie"),
    ("security", 1): N_("une amélioration de la sécurité"),
    ("security", -1): N_("une dégradation de la sécurité"),
    ("movement", 1): N_("une hausse d’influence"),
    ("movement", -1): N_("une baisse d’influence"),
}

_SOURCE_STATUSES = {
    "official_historical": N_("Source officielle historique"),
    "community_draft": N_("Guide communautaire provisoire"),
    "community_original": N_("Guide communautaire reçu auparavant"),
}
_CLAIM_LIMITS = {
    "BGO-R01": N_(
        "La dernière réouverture de ce guide a échoué. Une égalité arrondie ne prouve pas "
        "le déclenchement d’un conflit ; l’éligibilité et la tolérance exacte restent à "
        "confirmer."
    ),
    "BGO-R02": _MESSAGES["BGO-M03"],
    "BGO-R03": N_(
        "Le type et la phase reçus priment sur une prédiction. Le gouvernement seul ne "
        "suffit pas à établir l’éligibilité des factions."
    ),
    "BGO-R04": N_(
        "Ces effets économiques sont documentés historiquement. La jauge actuelle, les "
        "seuils, le progrès, l’effort requis et le maintien d’un état ne sont pas établis."
    ),
    "BGO-R05": N_(
        "Ces effets sur la sécurité sont documentés historiquement. Vérifie la faction "
        "émettrice des primes ; le propriétaire du contact ne suffit pas à l’identifier."
    ),
    "BGO-R06": N_(
        "Les actions de conflit exigent une phase actuelle reçue. Les phases annoncée, "
        "active et en récupération sont distinctes ; aucune durée ni quantité nécessaire à "
        "la victoire n’est connue."
    ),
    "BGO-R07": N_(
        "Le seuil d’expansion rapporté est une hypothèse communautaire. Une expansion "
        "annoncée ou active ne peut pas être annulée avec certitude ; le contexte de la "
        "faction au-delà de ce système reste inconnu."
    ),
    "BGO-R08": N_(
        "Le seuil de retrait rapporté est une hypothèse communautaire. L’éligibilité et le "
        "jour décisif restent à confirmer ; un soutien ne garantit aucune date de sortie."
    ),
    "BGO-R09": N_(
        "Le déclenchement d’une prise de contrôle reste à confirmer. Les bornes de suivi "
        "choisies dans Emerit sont une politique personnelle, pas un seuil universel du "
        "jeu."
    ),
    "BGO-R10": N_(
        "Cette réponse historique exige une destination touchée, un propriétaire adapté et "
        "un service de réception vérifié. Elle ne permet pas de provoquer l’état ni de "
        "garantir sa date de disparition."
    ),
    "BGO-R11": N_(
        "Ces réponses sont des pistes communautaires. Vérifie la faction touchée, la "
        "phase, le service, la demande et l’effet réel ; aucune durée ni quantité "
        "d’actions nécessaire n’est établie."
    ),
}


def _lang(value: Lang | str) -> Lang:
    return value if isinstance(value, Lang) else i18n.lang(value)


def _message(key: str, language: Lang, code: str, **values: Any) -> str:
    return say(Msg(_MESSAGES[key], **values), language, code)


def _term(family: str, key: str, language: Lang, code: str, marked: bool) -> str:
    return sheet.marked_term(family, key, code) if marked else say(Term(family, key), language, code)


def _entry(context: bgs_goals.GoalContext) -> bgs_goals.GoalEntry | None:
    selected = context.document.selected_faction
    return context.document.entry(selected) if selected is not None else None


def _advice(context: bgs_goals.GoalContext, rules: GameRules) -> bgs_goals.Advice | None:
    entry, advice = _entry(context), context.advice
    if (
        entry is None
        or advice is None
        or advice.entry != entry
        or context.facts is None
        or advice.facts_stamp != context.facts.facts_stamp
        or advice.rules_stamp != rules.bgs_goals.stamp
    ):
        return None
    return advice


def _goal_title(goal: bgs_goals.Goal, language: Lang, code: str, marked: bool = False) -> str:
    text = language.tr(_MODE_LABELS[goal.mode])
    if goal.state_key is not None:
        text += " · " + _term("bgs_state", goal.state_key, language, code, marked)
    if goal.opponent is not None:
        text += " · " + goal.opponent
    if goal.influence_bounds is not None:
        text += (
            " · "
            + say(Pct(goal.influence_bounds[0]), language, code)
            + "–"
            + say(Pct(goal.influence_bounds[1]), language, code)
        )
    return text


def _condition_label(condition: bgs_goals.Condition, language: Lang, code: str, marked: bool = False) -> str:
    if condition.code.startswith("service:"):
        return language.tr(N_("Service requis à vérifier"))
    if condition.code.startswith("commodity:"):
        return _term("commodity", condition.code.split(":", 1)[1], language, code, marked)
    return language.tr(_CONDITIONS.get(condition.code, N_("Vérifier les conditions inconnues avant d’agir.")))


def _action_title(
    action: bgs_goals.Action,
    context: bgs_goals.GoalContext,
    rules: GameRules,
    language: Lang,
    code: str,
    marked: bool = False,
) -> str:
    entry = _entry(context)
    goal = entry.goal if entry else None
    rule = rules.bgs_goals.action(action.rule_id)
    commodity = (
        next((key.split(":", 1)[1] for key in rule.requires if key.startswith("commodity:")), None) if rule else None
    )
    state_key = goal.state_key if goal else None
    if state_key is None and context.facts is not None:
        for conflict in context.facts.conflicts:
            knowledge = rules.bgs_goals.conflict_state(conflict.war_type or "")
            if (
                knowledge is not None
                and action.rule_id in knowledge.action_ids
                and conflict.evidence is not None
                and conflict.evidence.id in action.evidence_ids
            ):
                state_key = knowledge.key
                break
    return say(
        Msg(
            _ACTION_LABELS.get(action.rule_id, N_("Vérifier les faits sur place avant d’agir")),
            faction=action.beneficiary or action.victim or (entry.faction if entry else language.tr(N_("Inconnue"))),
            commodity=_term("commodity", commodity, language, code, marked) if commodity else "?",
            state=_term("bgs_state", state_key, language, code, marked) if state_key else "?",
        ),
        language,
        code,
    )


def state_limits(state: StateKnowledge, *, lang: Lang | str, terms_code: str) -> tuple[str, ...]:
    """Explain capabilities without displaying untranslated rulebook prose."""
    language = _lang(lang)
    if state.dimension == "dimension-unspecified":
        base = N_("L’absence d’un état principal n’exclut pas d’autres états actifs.")
    elif state.knowledge == "effects_only":
        base = N_("Effets directionnels documentés ; les seuils et la position des jauges restent inconnus.")
    elif state.knowledge == "rules_known":
        base = N_("Règles partiellement documentées ; conditions et phases à vérifier.")
    else:
        base = _MESSAGES["BGO-M12"]
    result = [language.tr(base)]
    if state.favor:
        result.append(language.tr(N_("Favoriser cet état : effet directionnel seulement.")))
    if state.resolve:
        result.append(language.tr(N_("Répondre à cet état : actions conditionnelles à un état reçu.")))
    return tuple(result)


def _warnings(
    context: bgs_goals.GoalContext, rules: GameRules, language: Lang, code: str, marked: bool = False
) -> tuple[str, ...]:
    advice, entry = _advice(context, rules), _entry(context)
    if advice is None or entry is None or entry.goal is None:
        return ()
    goal = entry.goal
    result: list[str] = []
    for condition in advice.conditions:
        if condition.code == "continued_support_state" and condition.state_key and goal.state_key:
            result.append(
                say(
                    Msg(
                        N_(
                            "Si l’état {state} est toujours actif, poursuivre ce soutien peut aussi favoriser "
                            "{other}. Cette direction historique ne garantit pas que l’état {state} se maintienne "
                            "ni qu’une transition se produise."
                        ),
                        state=_term("bgs_state", goal.state_key, language, code, marked),
                        other=_term("bgs_state", condition.state_key, language, code, marked),
                    ),
                    language,
                    code,
                )
            )
    for warning in advice.warning_ids:
        if warning == "BGO-M02":
            for condition in advice.conditions:
                if (
                    condition.code == "pair_gap"
                    and condition.faction == entry.faction
                    and type(condition.value) in (int, float)
                ):
                    result.append(
                        _message(
                            warning,
                            language,
                            code,
                            opponent=condition.opponent,
                            gap=language.decimal(condition.value * 100, 2),
                        )
                    )
        elif warning == "BGO-M03":
            claim = rules.bgs_goals.claim("BGO-R02")
            if claim is not None and claim.value is not None:
                result.append(_message(warning, language, code, floor=Pct(claim.value)))
        elif warning == "BGO-M04":
            for condition in advice.conditions:
                if (
                    condition.code == "received_conflict"
                    and condition.status == "met"
                    and isinstance(condition.value, str)
                ):
                    phase = next(
                        (
                            item.value
                            for item in advice.conditions
                            if item.code == "conflict_phase" and item.opponent == condition.opponent
                        ),
                        "historical",
                    )
                    result.append(
                        _message(
                            warning,
                            language,
                            code,
                            type=_term("war_type", condition.value, language, code, marked),
                            phase=say(_PHASES.get(phase, Ctx("bgs_goal_phase", "Inconnue")), language, code),
                        )
                    )
        elif warning == "BGO-M06":
            if not any(action.rule_id != "BGO-A14" for action in advice.actions):
                continue
            knowledge = rules.bgs_goals.state(goal.state_key or "")
            direction = knowledge.favor_direction if goal.mode == "favor_state" else 1
            label = _DIRECTION_LABELS.get((knowledge.dimension, direction))
            if goal.state_key and label:
                result.append(
                    _message(
                        warning,
                        language,
                        code,
                        faction=entry.faction,
                        state=_term("bgs_state", goal.state_key, language, code, marked),
                        direction=Msg(label),
                    )
                )
        elif warning == "BGO-M08":
            if goal.state_key and warning in rules.bgs_goals.state(goal.state_key).reason_ids:
                result.append(
                    _message(warning, language, code, state=_term("bgs_state", goal.state_key, language, code, marked))
                )
        elif warning == "BGO-M13":
            missing = tuple(
                _condition_label(item, language, code, marked) for item in advice.conditions if item.status == "unknown"
            )
            result.append(
                _message(
                    warning,
                    language,
                    code,
                    missing=" · ".join(dict.fromkeys(missing)) or language.tr(N_("Fraîcheur non établie")),
                )
            )
        elif warning == "BGO-M14":
            if advice.reason_code == "state_current" or any(
                (item.code == "conflict_phase" and item.value == "historical")
                or (item.code == "observed_state" and item.state_key == goal.state_key and item.value == "recovering")
                for item in advice.conditions
            ):
                result.append(_message(warning, language, code))
        elif warning in ("BGO-M05", "BGO-M07", "BGO-M09", "BGO-M12"):
            result.append(_message(warning, language, code))
    return tuple(dict.fromkeys(result))


def _proof_text(proof: bgs_goals.Evidence | None, language: Lang, code: str) -> str:
    """Attribute each received field separately; retained proof never becomes fresh."""
    if proof is None or proof.quality == "missing":
        return language.tr(N_("Provenance de cette information non établie"))
    qualification = (
        N_("Observation reçue")
        if proof.quality == "observation"
        else N_("Information conservée, actualité non confirmée")
    )
    return say(
        Msg(
            N_("{qualification} · relevé : {date} · source : {source}"),
            qualification=Msg(qualification),
            date=proof.last_seen_at or language.tr(N_("Date inconnue")),
            source=proof.source or language.tr(N_("Source inconnue")),
        ),
        language,
        code,
    )


def _states_text(faction: bgs_goals.FactionFacts, language: Lang, code: str) -> str:
    """Show reported phase lists without giving a redundant principal an active phase."""
    parts: list[str] = []
    seen: set[str] = set()
    for phase, keys in (("active", faction.active), ("pending", faction.pending), ("recovering", faction.recovering)):
        if keys:
            seen.update(keys)
            parts.append(
                say(
                    Msg(
                        N_("{phase} : {states}"),
                        phase=_PHASES[phase],
                        states=" · ".join(_term("bgs_state", key, language, code, True) for key in keys),
                    ),
                    language,
                    code,
                )
            )
    if faction.state and faction.state not in seen:
        parts.append(
            say(
                Msg(
                    N_("État principal : {state} · phase non confirmée"),
                    state=_term("bgs_state", faction.state, language, code, True),
                ),
                language,
                code,
            )
        )
    if not parts:
        proof = faction.states_evidence
        known = proof is not None and proof.quality == "observation" and not proof.reason_codes
        parts.append(language.tr(N_("Aucun état signalé") if known else N_("États inconnus")))
    return language.tr(N_(" ; ")).join(parts)


def editor_context(
    context: bgs_goals.GoalContext,
    goal: bgs_goals.Goal,
    rules: GameRules,
    *,
    lang: Lang | str,
    terms_code: str,
) -> tuple[str, ...]:
    """Inspect a draft against already received facts without selecting or saving it."""
    language = _lang(lang)
    if context.facts is None or context.system_address != goal.system_address:
        return (language.tr(N_("Situation du système non connue : le conseil reste conditionnel.")),)
    if goal.mode not in ("avoid_conflict", "prepare_conflict"):
        if goal.state_key:
            return state_limits(rules.bgs_goals.state(goal.state_key), lang=language, terms_code=terms_code)
        return (_message("BGO-M09", language, terms_code),) if goal.mode == "maintain_influence" else ()
    result: list[str] = []
    if goal.preferred_conflict_type:
        result.append(
            say(
                Msg(
                    N_("Type souhaité : {type}. Il ne détermine pas l’éligibilité des factions."),
                    type=Term("war_type", goal.preferred_conflict_type),
                ),
                language,
                terms_code,
            )
        )
    received = tuple(
        item
        for item in context.facts.conflicts
        if goal.faction in (item.faction1, item.faction2)
        and (goal.opponent is None or goal.opponent in (item.faction1, item.faction2))
    )
    for conflict in received:
        phase = conflict.status if conflict.current else "historical"
        if conflict.current:
            result.append(
                _message(
                    "BGO-M04",
                    language,
                    terms_code,
                    type=Term("war_type", conflict.war_type or ""),
                    phase=_PHASES.get(phase, Ctx("bgs_goal_phase", "Inconnue")),
                )
            )
        else:
            result.append(
                say(
                    Msg(
                        N_("Dernier conflit conservé : {type} ; son actualité n’est pas confirmée."),
                        type=Term("war_type", conflict.war_type) if conflict.war_type else Msg(N_("Type inconnu")),
                    ),
                    language,
                    terms_code,
                )
            )
    if not any(item.current for item in received):
        result.append(language.tr(N_("Type et éligibilité à confirmer en jeu.")))
    return tuple(result)


def summary(context: bgs_goals.GoalContext, rules: GameRules, *, lang: Lang | str, terms_code: str) -> tuple[str, ...]:
    """At most five plain facts: goal, feasibility, action, warning and freshness."""
    language = _lang(lang)
    entry = _entry(context)
    if entry is None or entry.goal is None:
        return (language.tr(N_("Aucun objectif sélectionné.")),)
    name = context.facts.system_name if context.facts else str(context.system_address)
    lines = [
        _message(
            "BGO-M01",
            language,
            terms_code,
            faction=entry.faction,
            system=name,
            goal=_goal_title(entry.goal, language, terms_code),
        )
    ]
    advice = _advice(context, rules)
    if advice is None:
        lines.append(language.tr(N_("Conseil indisponible")))
        return tuple(lines)
    lines.append(language.tr(_STATUSES.get(advice.status, _STATUSES["unavailable"])))
    reason = _REASONS.get(advice.reason_code)
    main = next((action for action in advice.actions if action.rule_id != "BGO-A14"), None)
    if main is not None:
        action = _action_title(main, context, rules, language, terms_code)
        beneficiary = main.beneficiary or main.victim
        lines.append(
            action
            + (" · " + beneficiary if beneficiary and main.rule_id not in ("BGO-A03", "BGO-A12", "BGO-A13") else "")
        )
    elif reason:
        lines.append(language.tr(reason))
    warnings = _warnings(context, rules, language, terms_code)
    if warnings:
        chosen = _message("BGO-M05", language, terms_code) if "BGO-M05" in advice.warning_ids else None
        lines.append(chosen or warnings[0])
    faction = context.facts.faction(entry.faction)
    proof = (
        (
            faction.influence_evidence
            if entry.goal.mode in ("avoid_conflict", "prepare_conflict", "maintain_influence")
            else faction.states_evidence
        )
        if faction
        else None
    )
    if proof and proof.last_seen_at:
        lines.append(say(Msg(N_("Relevé du {date}"), date=proof.last_seen_at), language, terms_code))
    else:
        lines.append(language.tr(N_("Fraîcheur non établie")))
    return tuple(lines[:5])


def document(context: bgs_goals.GoalContext, rules: GameRules, *, lang: Lang | str, terms_code: str) -> sheet.Document:
    """Compose inspectable dated facts, qualified conditions and attributed actions."""
    language = _lang(lang)
    entry, advice = _entry(context), _advice(context, rules)
    header = sheet.Section(language.tr(N_("Objectif BGS")), key="card:bgs_goal")
    if entry is None or entry.goal is None:
        header.p(language.tr(N_("Aucun objectif sélectionné.")))
        return sheet.Document("", "", [], [header], kind="cards")
    name = context.facts.system_name if context.facts else str(context.system_address)
    header.p(
        _message(
            "BGO-M01",
            language,
            terms_code,
            faction=entry.faction,
            system=name,
            goal=_goal_title(entry.goal, language, terms_code, True),
        )
    )
    if advice is None:
        header.note(language.tr(N_("Conseil indisponible")))
        return sheet.Document("", "", [], [header], kind="cards")
    header.p(language.tr(_STATUSES.get(advice.status, _STATUSES["unavailable"])))
    if advice.reason_code in _REASONS:
        header.p(language.tr(_REASONS[advice.reason_code]))
    header.bullets(list(_warnings(context, rules, language, terms_code, True)))
    observed = sheet.Section(language.tr(N_("Situation observée")), key="card:bgs_goal:facts")
    rows: list[list[str]] = []
    for faction in context.facts.factions:
        rows.append(
            [
                faction.name,
                say(Pct(faction.influence), language, terms_code)
                + " · "
                + _proof_text(faction.influence_evidence, language, terms_code),
                _states_text(faction, language, terms_code)
                + " · "
                + _proof_text(faction.states_evidence, language, terms_code),
            ]
        )
    observed.table(
        sheet.Table(
            tuple(
                language.tr(text)
                for text in (N_("Faction"), N_("Influence et son relevé"), N_("États, phases et leur relevé"))
            ),
            rows,
        )
    )
    conditions = sheet.Section(language.tr(N_("Conditions")), key="card:bgs_goal:conditions")
    for condition in advice.conditions:
        detail = _condition_label(condition, language, terms_code, True)
        if condition.faction:
            detail += " · " + condition.faction
        if condition.opponent:
            detail += " / " + condition.opponent
        if condition.code == "pair_gap" and type(condition.value) in (int, float):
            detail += " · " + say(Pts(condition.value, signed=False), language, terms_code)
        elif condition.code == "observed_state" and condition.state_key:
            detail += " · " + _term("bgs_state", condition.state_key, language, terms_code, True)
            detail += " · " + say(_PHASES.get(condition.value, Ctx("bgs_goal_phase", "Inconnue")), language, terms_code)
        elif condition.code == "continued_support_state" and condition.state_key:
            detail += " · " + _term("bgs_state", condition.state_key, language, terms_code, True)
        elif condition.code == "received_conflict" and isinstance(condition.value, str):
            detail += " · " + _term("war_type", condition.value, language, terms_code, True)
        conditions.p(
            detail
            + " — "
            + say(_CONDITION_STATUS.get(condition.status, _CONDITION_STATUS["unknown"]), language, terms_code)
        )
    actions = sheet.Section(language.tr(N_("Propositions d’actions")), key="card:bgs_goal:actions")
    actions.note(
        language.tr(N_("Les actions de cette liste visent la faction nommée ; les autres paires restent à vérifier."))
    )
    for action in advice.actions:
        actions.strong(_action_title(action, context, rules, language, terms_code, True))
        unknown = tuple(
            _condition_label(item, language, terms_code, True) for item in action.conditions if item.status != "met"
        )
        rule = rules.bgs_goals.action(action.rule_id)
        beneficiary = action.beneficiary or language.tr(N_("Inconnue"))
        victim = action.victim or language.tr(N_("Inconnue"))
        both = bool(rule and rule.victim_role)
        key = (
            "BGO-M10" if both and unknown else "M10-variant1" if unknown else "M10-variant2" if both else "M10-variant3"
        )
        if action.rule_id != "BGO-A14":
            actions.p(
                _message(
                    key,
                    language,
                    terms_code,
                    beneficiary=beneficiary,
                    victim=victim,
                    missing=" · ".join(dict.fromkeys(unknown)),
                )
            )
        if action.location_id:
            location = next((item for item in context.facts.locations if item.id == action.location_id), None)
            if location:
                actions.p(location.name + (" · " + location.body if location.body else ""))
        actions.p(language.tr(_STATUSES.get(action.status, _STATUSES["conditional"])))
    sources = sheet.Section(language.tr(N_("Sources et limites des règles")), key="card:bgs_goal:rules")
    claim_ids = {claim for condition in advice.conditions for claim in condition.claim_ids}
    claim_ids.update(claim for action in advice.actions for claim in action.claim_ids)
    for key in sorted(claim_ids):
        claim = rules.bgs_goals.claim(key)
        if claim:
            sources.strong(claim.id + " · " + claim.source_id)
            sources.p(language.tr(_SOURCE_STATUSES.get(claim.status, N_("Statut de la source non confirmé"))))
            sources.p(
                say(
                    Msg(
                        N_("Publication : {published} · Lecture : {read}"),
                        published=claim.published_on or language.tr(N_("Date inconnue")),
                        read=claim.read_on,
                    ),
                    language,
                    terms_code,
                )
            )
            sources.p(
                say(Msg(N_("Passage cité dans la source : {locator}"), locator=claim.locator), language, terms_code)
            )
            sources.p(claim.url)
            limit = _CLAIM_LIMITS.get(claim.id)
            if limit:
                sources.note(
                    say(Msg(limit, floor=Pct(claim.value) if claim.value is not None else "?"), language, terms_code)
                )
    return sheet.Document("", "", [], [header, observed, conditions, actions, sources], kind="cards")
