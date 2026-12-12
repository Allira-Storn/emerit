# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Present private combat facts without deriving rates or attributing payments."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from emerit import combat, i18n, sheet
from emerit.catalog import BGS_ZONE_CLASSES, LOCAL_COMBAT_SITES, ship_name
from emerit.i18n import N_, Lang, ntr, tr
from emerit.powerplay import parse_timestamp

STATE_WORDS = {
    "present": N_("présente"),
    "absent": N_("absence établie"),
    "unknown": N_("inconnue"),
    "mixed": N_("variable pendant le passage"),
}
ELIGIBILITY_WORDS = {
    "applicable": N_("contexte reçu compatible"),
    "conditional": N_("à vérifier sur place"),
    "unavailable": N_("conditions incompatibles"),
    "unknown": N_("conditions inconnues"),
}
LEDGER_WORDS = {
    "combat_candidate": N_("combat possible, association temporelle"),
    "crime_candidate": N_("gain probablement lié au meurtre"),
    "ambiguous": N_("plusieurs origines possibles"),
    "noncombat_candidate": N_("autre origine probable"),
    "assignment_probable": N_("récompense ponctuelle probable"),
    "unattributed": N_("origine inconnue"),
    "reconciled_zero": N_("notification corrigée à zéro"),
    "reward": N_("récompense reçue"),
    "voucher": N_("encaissement, séparé des récompenses"),
    "invalid_gain": N_("notification invalide, mérites inconnus"),
    "counter_unreconciled": N_("compteur non rapproché, mérites inconnus"),
}


def _number(value: Any, decimals: int = 0, *, lang: Lang | None = None) -> str:
    """Preserve unknown values, including an unknown sum, rather than showing zero."""
    tr = i18n.tr if lang is None else lang.tr
    if value is None:
        return tr("inconnu")
    ui = i18n.interface() if lang is None else lang
    try:
        if isinstance(value, int) and not isinstance(value, bool) and not decimals:
            text = f"{value:,}"
            return text.replace(",", i18n.THIN_SPACE) if ui.source else text
        number = float(value)
        if not math.isfinite(number):
            return tr("inconnu")
        return ui.decimal(number, decimals) if decimals else ui.num(number)
    except (OverflowError, ValueError, TypeError):
        return tr("inconnu")


def _stamp(value: Any, *, lang: Lang | None = None) -> str:
    """Keep a complete observation date and its timezone in each evidence row."""
    if not value:
        return tr("date inconnue") if lang is None else lang.tr("date inconnue")
    try:
        moment = parse_timestamp(str(value)).astimezone(UTC)
    except ValueError:
        return tr("date inconnue") if lang is None else lang.tr("date inconnue")
    clock = moment.strftime("%H:%M:%S")
    if moment.microsecond:
        clock += f".{moment.microsecond:06d}".rstrip("0")
    return (lang or i18n.interface()).date(moment) + f" {clock} UTC"


def _date_key(value: Any) -> datetime:
    """Compare instants, including fractional seconds, without ordering ISO text."""
    try:
        return parse_timestamp(str(value)).astimezone(UTC)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)


def _duration(value: Any, *, lang: Lang | None = None) -> str:
    """Format the supplied interval; the domain owns its boundaries."""
    if lang is None:
        return tr("durée inconnue") if value is None else tr("{0} min").format(_number(float(value) / 60, 1))
    return (
        lang.tr("durée inconnue")
        if value is None
        else lang.tr("{0} min").format(_number(float(value) / 60, 1, lang=lang))
    )


def _kind(key: str) -> str:
    """Resolve activity labels through the game terms owner."""
    if key == "operation":
        return sheet.marked_term("activity", "combat_operations")
    if key == "powerplay_cz":
        return sheet.marked_term("activity", "powerplay_cz")
    if key in LOCAL_COMBAT_SITES:
        name = sheet.marked_term("site", key)
        return f"{name} · BGS" if key in BGS_ZONE_CLASSES.values() else name
    return tr("lieu de combat non établi")


_LOCAL_KINDS = LOCAL_COMBAT_SITES | {"powerplay_cz", "unclassified"}


def _recent_site(observation: Mapping[str, Any]) -> list[str]:
    """Describe elapsed time at a site without inferring active fighting or victory."""
    seconds = observation["duration_seconds"]
    presence = (
        tr("{0} min {1} s").format(_number(seconds // 60), _number(seconds % 60))
        if seconds is not None
        else tr("intervalle partiel")
    )
    rewards = []
    if bounties := observation["bounties"]:
        rewards.append(ntr("{0} prime", "{0} primes", bounties).format(_number(bounties)))
    if bonds := observation["bonds"]:
        rewards.append(ntr("{0} obligation de combat", "{0} obligations de combat", bonds).format(_number(bonds)))
    if observation["credits"] is not None:
        rewards.append(tr("{0} cr").format(_number(observation["credits"])))
    if merits := observation["crime_candidate"]:
        rewards.append(ntr("{0} mérite", "{0} mérites", merits).format(_number(merits)))
        rewards.append(tr(LEDGER_WORDS["crime_candidate"]))
    reward = " · ".join(rewards) or tr("Aucune récompense relevée")
    return [_kind(observation["kind"]), _stamp(observation["start"]), presence, reward]


def _vessel(profile: Mapping[str, Any] | None) -> str:
    """Identify the received ship, without substituting a historical armed ship."""
    if not profile:
        return tr("équipement du vaisseau reçu inconnu")
    name = ship_name(str(profile.get("ship") or "")) or tr("vaisseau inconnu")
    return tr("{0} · vaisseau {1}").format(name, _number(profile.get("ship_id")))


def _dps(profile: Mapping[str, Any] | None) -> str:
    """Show native nominal coverage, never sustained or applied damage."""
    if not profile:
        return tr("DPS nominal inconnu : équipement non reçu")
    if profile.get("coverage_complete") and profile.get("weapon_count") == 0:
        return tr("aucune arme offensive reçue")
    if not profile.get("coverage_complete") and not profile.get("weapon_count"):
        return tr("inventaire d'armes incomplet · DPS nominal inconnu")
    known = int(profile.get("known_weapon_count") or 0)
    coverage = ntr("{0}/{1} arme renseignée", "{0}/{1} armes renseignées", known).format(
        _number(profile.get("known_weapon_count")), _number(profile.get("weapon_count"))
    )
    status = tr("couverture complète") if profile.get("coverage_complete") else tr("somme partielle")
    return tr("{0} DPS nominaux · {1} · {2}").format(_number(profile.get("known_nominal_dps"), 1), status, coverage)


def _native(value: Any) -> str:
    """Expose native evidence only in the technical details, preserving missing values."""
    return tr("inconnu") if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _group_equipment(
    group: Mapping[str, Any], profiles: list[Mapping[str, Any]], passages: list[Mapping[str, Any]]
) -> str:
    references = {
        event_id
        for passage in passages
        if passage.get("id") in (group.get("passage_ids") or [])
        for event_id in passage.get("profile_event_ids") or []
    }
    latest: dict[tuple[Any, Any], Mapping[str, Any]] = {}
    for item in profiles:
        signature = item.get("signature")
        key = (item.get("ship_id"), signature)
        if item.get("source_event_id") in references:
            if key not in latest or _date_key(item.get("at")) > _date_key(latest[key].get("at")):
                latest[key] = item
    return "; ".join(tr("{0} · {1}").format(_vessel(item), _stamp(item.get("at"))) for item in latest.values()) or tr(
        "équipement du vaisseau reçu inconnu"
    )


def rules_section() -> sheet.Section:
    """Describe both activity domains independently of the historical ranking model."""
    section = sheet.Section(tr("Combat : conditions et limites"), key="combat-rules")
    section.table(
        sheet.Table(
            (tr("Activité"), tr("Conditions à établir"), tr("Ce qu'Emerit mesure")),
            [
                [
                    _kind("powerplay_cz"),
                    tr("Zone Powerplay reçue, puissances en conflit et camp choisi à vérifier."),
                    tr("Passages locaux par équipement et contexte ; gains du passage, origine incertaine."),
                ],
                [
                    _kind("operation"),
                    tr("Entrée dans le mode Operation reçue ; accès et objectifs à vérifier dans le jeu."),
                    tr("Temps dans ce mode et récompenses de participation ; aucune destination galactique."),
                ],
            ],
        )
    )
    section.note(
        tr(
            "L'équipe peut accélérer les éliminations. Aucun bonus forfaitaire d'équipe, tarif par rang ou"
            " conversion du DPS en mérites n'est appliqué à ces activités."
        )
    )
    section.note(
        tr(
            "Les DPS nominaux reçus ne mesurent ni le tir soutenu ni les dégâts appliqués. Un changement"
            " d'équipement ne réécrit pas les passages précédents ; le chasseur reste un contexte séparé."
        )
    )
    section.note(
        tr(
            "Un combat entre deux commandants de puissances rivales relève de la guerre dans un système tenu par "
            "l’une des deux puissances. La prime de la Fédération des pilotes comporte aussi une exception "
            "en système inhabité."
        )
    )
    return section


def document(
    data: Mapping[str, Any],
    *,
    operations: bool = False,
    include_equipment_history: bool = True,
    summary_only: bool = False,
) -> sheet.Document:
    """Share the useful summary; compose technical evidence only when requested."""
    if not summary_only and combat.CACHE_OMITTED_PASSAGES in data:
        raise ValueError("A complete combat snapshot is required")
    profile = (data.get("profiles") or {}).get("current")
    context = data.get("context") or {}
    kinds = {"operation"} if operations else _LOCAL_KINDS
    proposals = [row for row in data.get("proposals") or [] if row.get("kind") in kinds]
    coverage = data.get("coverage") or {}
    summary = sheet.Section(tr("Ton combat observé"), key="combat-summary")
    compatible = next((row for row in proposals if row.get("rate") is not None), None)
    rate = (
        tr("{0} mérites/h retenus pendant les passages · origine incertaine").format(_number(compatible["rate"]))
        if compatible
        else tr("rendement comparable pas encore mesuré")
    )
    rate += " · " + tr("Les mérites exclusivement combat restent inconnus.")
    dps = _dps(profile) + " · " + tr("DPS soutenu et appliqué inconnus.")
    if context.get("equipment_state") == "synthesis_unknown":
        dps += " · " + tr("Synthèse reçue depuis ce relevé ; son effet sur l'armement reste inconnu.")
    if coverage.get("truncated"):
        rate += " · " + tr("Lecture limitée : couverture incomplète, aucun rendement global certifié.")
    if coverage.get("retention_complete") is False:
        rate += " · " + tr("Contexte historique incomplet ; reprise des journaux au prochain démarrage.")
    summary.table(
        sheet.Table(
            (tr("Information"), tr("Observation")),
            [
                [tr("Équipement reçu"), tr("{0} · {1}").format(_vessel(profile), _stamp((profile or {}).get("at")))],
                [tr("DPS nominal reçu"), dps],
                [tr("Équipe observée"), tr(STATE_WORDS.get(context.get("team_state"), STATE_WORDS["unknown"]))],
                [
                    tr("Repère comparable"),
                    rate,
                ],
                [
                    tr("Proposition locale"),
                    " · ".join(
                        tr("{0} : {1}").format(
                            _kind(str(row["kind"])),
                            tr(ELIGIBILITY_WORDS.get(row.get("eligibility"), ELIGIBILITY_WORDS["unknown"])),
                        )
                        for row in proposals
                    )
                    or tr("conditions inconnues"),
                ],
            ],
        )
    )
    if not operations and data.get("recent_local_sites"):
        summary.table(
            sheet.Table(
                (tr("Lieu de combat"), tr("Dernière entrée"), tr("Temps sur place"), tr("Récompenses")),
                [_recent_site(site) for site in data["recent_local_sites"]],
            )
        )
    sections = [summary]

    conditions = sheet.Section(tr("Conditions de ta proposition"), key="combat-conditions")
    conditions.p(
        tr("Observations du {0} au {1} · calcul local du {2}").format(
            _stamp(data.get("start")), _stamp(data.get("end")), _stamp(data.get("computed_at"))
        )
    )
    for proposal in proposals:
        conditions.p(
            tr("{0} : {1}").format(
                _kind(str(proposal["kind"])),
                tr(ELIGIBILITY_WORDS.get(proposal.get("eligibility"), ELIGIBILITY_WORDS["unknown"])),
            )
        )
        reasons = {
            "operation_access_unknown": N_("L'accès à une opération n'est pas encore établi dans les observations."),
            "current_typed_zone_unknown": N_("Aucune zone Powerplay actuelle n'a été reçue."),
            "chosen_camp_unknown": N_("Ton camp choisi n'est pas établi ; vérifie-le dans le jeu."),
            "power_context_unknown": N_("Les puissances en conflit ne sont pas suffisamment établies."),
            "player_power_not_in_observed_powers": N_("Ta puissance ne figure pas parmi les puissances reçues ici."),
            "observed_zone_not_current_availability_proof": N_(
                "Un ancien passage prouve une visite ; vérifie que la zone est toujours disponible."
            ),
            "comparable_passages_unknown": N_("Aucun passage complet avec un équipement et un contexte comparables."),
            "current_equipment_unknown": N_("L'équipement du vaisseau reçu manque ; attends son prochain relevé."),
            "equipment_comparison_unknown": N_("La configuration reçue ne permet pas une comparaison certaine."),
            "competing_payment_sources": N_("Des scans ou d'autres gains peuvent être inclus dans ces mérites."),
            "some_payments_not_observed": N_("Des passages comparables n'ont pas de paiement reçu."),
            "comparison_context_unknown": N_(
                "Le mode, l'équipe, l'équipage, le chasseur ou le camp manque pour comparer ta situation actuelle."
            ),
            "no_offensive_weapons": N_("Aucune arme offensive n'a été reçue pour ton vaisseau actuel."),
            "event_limit_reached": N_("La couverture des observations ne permet pas une estimation."),
            "association_limit_reached": N_("La couverture des observations ne permet pas une estimation."),
            "payload_budget_exceeded": N_("La couverture des observations ne permet pas une estimation."),
            "counter_block_limit_reached": N_("La couverture des observations ne permet pas une estimation."),
            "assignment_context_incomplete": N_("La couverture des observations ne permet pas une estimation."),
            "invalid_events_observed": N_("Des observations invalides empêchent une estimation comparable."),
            "counter_reconciliation_incomplete": N_(
                "Les compteurs ne permettent pas encore de rapprocher tous les gains reçus."
            ),
            "counter_notifications_invalid": N_("Des notifications de mérites invalides restent à vérifier."),
            "invalid_native_gain": N_("Des notifications de mérites invalides restent à vérifier."),
            "equipment_not_confirmed": N_("L'équipement du vaisseau reçu manque ; attends son prochain relevé."),
            "retention_replay_not_confirmed": N_(
                "La reprise des journaux retenus n'est pas encore confirmée pour le contexte de combat."
            ),
            "synthesis_effect_not_modelled": N_(
                "Une synthèse a été reçue ; un nouveau relevé d'équipement permettra une nouvelle comparaison."
            ),
        }
        conditions.bullets(
            [
                tr(reasons.get(reason, N_("Une condition reste à établir dans le jeu.")))
                for reason in proposal.get("reasons") or []
            ]
        )
    if operations:
        conditions.note(
            tr("Observations d'opérations globales : elles ne sont rattachées à aucun système de la carte.")
        )
    sections.append(conditions)

    if summary_only:
        return sheet.Document(name=tr("Observations de combat"), status="", facts=[], sections=sections)

    passages = [row for row in data.get("passages") or [] if row.get("kind") in kinds]
    groups = [row for row in data.get("groups") or [] if row.get("kind") in kinds]
    history = sheet.Section(tr("Équipements observés"), key="combat-equipment")
    profiles = (data.get("profiles") or {}).get("history") or []
    if include_equipment_history:
        unique: dict[tuple[Any, Any], Mapping[str, Any]] = {}
        aliases: dict[tuple[Any, Any], list[Any]] = {}
        for item in profiles:
            key = (item.get("ship_id"), item.get("signature") or ("source", item.get("source_event_id")))
            aliases.setdefault(key, []).append(item.get("source_event_id"))
            if key not in unique or _date_key(item.get("at")) > _date_key(unique[key].get("at")):
                unique[key] = item
        if unique:
            history.table(
                sheet.Table(
                    (tr("Observation"), tr("Vaisseau"), tr("Dernière observation"), tr("Nominal reçu et couverture")),
                    [
                        [
                            ", ".join(_number(value) for value in aliases[key]),
                            _vessel(item),
                            _stamp(item.get("at")),
                            _dps(item),
                        ]
                        for key, item in unique.items()
                    ],
                )
            )
            history.note(tr("Une ligne par équipement distinct ; sa date ne modifie pas les mesures historiques."))
        else:
            history.p(
                tr(
                    "Aucun équipement reçu. Monte dans le vaisseau concerné :"
                    " son prochain relevé complétera cette lecture locale."
                )
            )
        for key, item in unique.items():
            if not item.get("weapons") and not item.get("unclassified_modules"):
                continue
            history.p(
                tr("Armement de {0} · observations {1} · clés techniques des journaux :").format(
                    _vessel(item), ", ".join(_number(value) for value in aliases[key])
                )
            )
            history.table(
                sheet.Table(
                    (
                        tr("Emplacement d'arme"),
                        tr("Module (clé)"),
                        tr("DPS nominal reçu"),
                        tr("Ingénierie reçue (clés)"),
                        tr("État instantané reçu (clés)"),
                    ),
                    [
                        [
                            str(weapon.get("slot") or tr("inconnu")),
                            str(weapon.get("item") or tr("inconnu")),
                            _number(weapon.get("nominal_dps"), 6),
                            _native(weapon.get("engineering")),
                            _native(weapon.get("operational")),
                        ]
                        for weapon in item.get("weapons") or []
                    ],
                )
            )
            if item.get("unclassified_modules"):
                history.p(tr("Modules non classés (clés) : {0}").format(_native(item["unclassified_modules"])))
        sections.append(history)

    measures = sheet.Section(tr("Groupes par équipement et contexte reçu"), key="combat-groups")
    if groups:
        measures.table(
            sheet.Table(
                (
                    tr("Activité"),
                    tr("Équipement reçu"),
                    tr("Équipe"),
                    tr("Intervalles complets"),
                    tr("Partiels"),
                    tr("Durée complète"),
                    tr("Récompenses/h"),
                    tr("Mérites retenus/h (passage)"),
                ),
                [
                    [
                        _kind(str(row["kind"])),
                        _group_equipment(row, profiles, passages),
                        tr(STATE_WORDS.get(row.get("team_state"), STATE_WORDS["unknown"])),
                        _number(row.get("complete_count")),
                        _number(row.get("partial_count")),
                        _duration(row.get("duration_seconds") if row.get("complete_count") else None),
                        _number((row.get("rates") or {}).get("reward_events_per_hour"), 1),
                        _number((row.get("rates") or {}).get("passage_merits_per_hour")),
                    ]
                    for row in groups
                ],
            )
        )
        measures.note(
            tr(
                "Sommes divisées par la durée des seuls intervalles complets, passages vides inclus."
                " Récompenses de participation, sans preuve de destructions personnelles."
                " Mérites après exclusions probables ; scans et autres gains peuvent rester inclus."
            )
        )
    else:
        measures.p(
            tr(
                "Aucun intervalle comparable. Un passage avec début et sortie reçus permettra de mesurer sa durée ;"
                " les fragments restent consultables ci-dessous."
            )
        )
    sections.append(measures)

    details = sheet.Section(tr("Passages et bornes"), key="combat-passages")
    if passages:
        details.table(
            sheet.Table(
                (
                    tr("Activité"),
                    tr("Début"),
                    tr("Fin"),
                    tr("Durée"),
                    tr("Équipement (observations)"),
                    tr("Équipe"),
                    tr("Récompenses"),
                    tr("Mérites reçus"),
                    tr("Attribution ambiguë"),
                ),
                [
                    [
                        _kind(str(row["kind"])),
                        _stamp(row.get("start")),
                        _stamp(row.get("end")),
                        _duration(row.get("duration_seconds"))
                        if row.get("closed") and not row.get("partial")
                        else tr("intervalle partiel"),
                        ", ".join(_number(value) for value in row.get("profile_event_ids") or []) or tr("inconnu"),
                        tr(STATE_WORDS.get(row.get("team_state"), STATE_WORDS["unknown"])),
                        _number(sum((row.get("counts") or {}).values())),
                        _number((row.get("merits") or {}).get("reconciled"))
                        if (row.get("merits") or {}).get("has_observed_payment")
                        else tr("paiement inconnu"),
                        _number((row.get("merits") or {}).get("ambiguous")),
                    ]
                    for row in passages
                ],
            )
        )
    else:
        details.p(
            tr(
                "Aucun passage reçu dans cette période."
                " Les nouvelles entrées et sorties complèteront tes observations locales."
            )
        )
    sections.append(details)

    evidence = sheet.Section(tr("Contexte et sources des passages"), key="combat-evidence")
    if passages:
        evidence.table(
            sheet.Table(
                (
                    tr("Passage"),
                    tr("Sources et bornes"),
                    tr("Mode, équipe, équipage et chasseur"),
                    tr("Zone, puissances et camp (clés)"),
                    tr("Crédits et partage reçus"),
                ),
                [
                    [
                        _number(row.get("id")),
                        tr("Début {0} · fin {1} · borne de lecture {2} · motifs {3}").format(
                            _number(row.get("start_event_id")),
                            _number(row.get("end_event_id")),
                            _stamp(row.get("observed_until")),
                            _native(row.get("reasons")),
                        ),
                        " · ".join(
                            [str(row.get("social_mode") or tr("inconnu"))]
                            + [
                                tr(STATE_WORDS.get(row.get(field), STATE_WORDS["unknown"]))
                                for field in ("team_state", "crew_state", "fighter_state")
                            ]
                        )
                        + " · "
                        + str(row.get("player_role") or tr("inconnu")),
                        _native(
                            {
                                field: row.get(field)
                                for field in (
                                    "zone_type",
                                    "powers",
                                    "state",
                                    "camp",
                                    "cycle",
                                    "awarding_factions",
                                    "victim_factions",
                                    "equipment_state",
                                    "synthesis_event_ids",
                                    "context_changes",
                                )
                            }
                        ),
                        tr(
                            "Crédits reçus : {0} · récompenses avec montant : {1}/{2} · partagées : {3} ·"
                            " partage inconnu : {4}"
                        ).format(
                            _number(row.get("credits") if row.get("credit_known_count") else None),
                            _number(row.get("credit_known_count")),
                            _number(sum((row.get("counts") or {}).values())),
                            _number(row.get("shared_reward_count")),
                            _number(row.get("sharing_unknown_count")),
                        ),
                    ]
                    for row in passages
                ],
            )
        )
    sections.append(evidence)

    passage_ids = {row["id"] for row in passages}
    ledger = [row for row in data.get("ledger") or [] if row.get("passage_id") in passage_ids]
    payments = sheet.Section(tr("Récompenses et origine des mérites"), key="combat-payments")
    if ledger:
        payments.table(
            sheet.Table(
                (
                    tr("Observation"),
                    tr("Date"),
                    tr("Événement du journal"),
                    tr("Mérites réconciliés"),
                    tr("Qualification"),
                    tr("Candidats et concurrents (observations)"),
                    tr("Crédits et preuve native (clés)"),
                ),
                [
                    [
                        _number(row.get("event_id")),
                        _stamp(row.get("at")),
                        str(row.get("event") or ""),
                        _number(row.get("reconciled_merits")),
                        tr(LEDGER_WORDS.get(row.get("classification"), LEDGER_WORDS["unattributed"])),
                        _native(
                            {
                                field: row.get(field)
                                for field in (
                                    "candidate_event_ids",
                                    "competing_event_ids",
                                    "source_details",
                                    "reason",
                                    "raw_merits",
                                    "association_complete",
                                    "payload_unavailable",
                                )
                            }
                        ),
                        _native(
                            {
                                field: row.get(field)
                                for field in (
                                    "credits",
                                    "shared_with_others",
                                    "target",
                                    "awarding_faction",
                                    "victim_faction",
                                )
                            }
                        ),
                    ]
                    for row in ledger
                ],
            )
        )
        payments.note(
            tr(
                "Les exclusions probables restent des hypothèses."
                " Les missions hebdomadaires ne sont jamais reconnues par un montant supposé."
                " Crédits gagnés et bons encaissés restent séparés."
            )
        )
    else:
        payments.p(tr("Aucun paiement lié à ces passages n'a été reçu ; cela ne prouve pas une activité sans gain."))
    sections.append(payments)

    cycles = [row for row in data.get("cycles") or [] if passage_ids.intersection(row.get("passage_ids") or [])]
    trips = sheet.Section(tr("Sorties départ–retour"), key="combat-cycles")
    trips.note(tr("La durée inclut trajets et attentes ; elle ne mesure pas le temps de tir actif."))
    if cycles:
        trips.table(
            sheet.Table(
                (
                    tr("Sources et passages"),
                    tr("Début"),
                    tr("Fin"),
                    tr("Durée complète"),
                    tr("Mérites retenus/h (sortie)"),
                ),
                [
                    [
                        _native(
                            {
                                field: row.get(field)
                                for field in ("start_event_id", "end_event_id", "passage_ids", "reasons")
                            }
                        ),
                        _stamp(row.get("start")),
                        _stamp(row.get("end")),
                        _duration(row.get("duration_seconds"))
                        if row.get("closed") and not row.get("partial")
                        else tr("intervalle partiel"),
                        _number((row.get("rates") or {}).get("passage_merits_per_hour")),
                    ]
                    for row in cycles
                ],
            )
        )
    else:
        trips.p(tr("Aucune sortie complète départ–retour liée à ces passages n'est établie."))
    sections.append(trips)
    checks = sheet.Section(tr("Couverture et rapprochement des compteurs"), key="combat-coverage")
    checks.p(
        tr("Événements lus : {0} · invalides : {1} · motifs de couverture : {2}").format(
            _number(coverage.get("event_count")),
            _number(coverage.get("invalid_event_count")),
            _native(coverage.get("reasons")),
        )
    )
    if coverage.get("counter_checks"):
        checks.table(
            sheet.Table(
                (
                    tr("Début"),
                    tr("Fin"),
                    tr("Puissance (clé)"),
                    tr("Variation du compteur"),
                    tr("Mérites réconciliés"),
                    tr("Écart non attribué"),
                ),
                [
                    [
                        _stamp(row.get("start")),
                        _stamp(row.get("end")),
                        str(row.get("power") or tr("inconnu")),
                        _number(row.get("snapshot_delta")),
                        _number(row.get("reconciled_sum")),
                        _number(row.get("residual")),
                    ]
                    for row in coverage["counter_checks"]
                ],
            )
        )
    else:
        checks.p(tr("Aucune paire de compteurs ne permet de contrôler cette période."))
    sections.append(checks)
    return sheet.Document(name=tr("Observations de combat"), status="", facts=[], sections=sections)


def render_summary_html(
    data: Mapping[str, Any],
    *,
    operations: bool = False,
    colors: Mapping[str, str] | None = None,
) -> str:
    """Render UI observations without reading or building technical evidence tables."""
    return sheet.render_html_doc(document(data, operations=operations, summary_only=True), header=False, colors=colors)


def render_html(
    data: Mapping[str, Any],
    *,
    operations: bool = False,
    colors: Mapping[str, str] | None = None,
    include_equipment_history: bool = True,
) -> str:
    """Render native section anchors as local links, with the current theme roles."""
    if combat.CACHE_OMITTED_PASSAGES in data:
        raise ValueError("A complete combat snapshot is required")
    import html

    doc = (
        document(data, operations=operations)
        if include_equipment_history
        else document(data, operations=operations, include_equipment_history=False)
    )
    count = sum(
        1 for row in data.get("passages") or [] if row.get("kind") in ({"operation"} if operations else _LOCAL_KINDS)
    )
    label = ntr("Détail de {0} passage", "Détail des {0} passages", count).format(_number(count))
    roles = colors or sheet.HTML_COLORS
    link = (
        '<p><a href="#combat-passages" style="color:'
        + html.escape(roles["heading"], quote=True)
        + '; text-decoration:underline">'
        + html.escape(label)
        + "</a></p>"
    )
    rendered = sheet.render_html_doc(doc, header=False, colors=colors)
    first_end = rendered.find("</table>")
    return rendered[: first_end + 8] + link + rendered[first_end + 8 :] if first_end >= 0 else rendered
