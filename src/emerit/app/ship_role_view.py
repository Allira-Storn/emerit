# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Pure role labels and presentation of received calculation contexts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from emerit import candidates, i18n, ship_role_reader, ship_roles, terms
from emerit.catalog import ship_name
from emerit.combat_present import _stamp
from emerit.i18n import N_, Lang, tr

ROLE_LABELS = {
    "laser_mining": N_("Minage en anneau"),
    "planetary_mining": N_("Minage planétaire"),
    "bulk_cargo": N_("Gros cargo"),
    "medium_cargo": N_("Moyen cargo"),
    "long_range_cargo": N_("Cargo longue portée"),
}
MODE_LABELS = {
    "automatic": N_("Réglage actuel — automatique"),
    "follow_latest": N_("Suivre le dernier équipement reçu"),
    "pinned": N_("Garder un équipement observé"),
    "custom": N_("Configuration déclarée"),
}
ASSIGNMENTS = ("ring_mining", "planetary_mining", "power_transport", "flood")


def _ship_label(model: Any, identity: Any, mode: Any, *, lang: Lang | None = None) -> str:
    ui = lang or i18n.interface()
    label = (
        ship_name(model) if isinstance(model, str) and model else ui.tr(MODE_LABELS.get(mode, N_("source inconnue")))
    )
    if type(identity) in (tuple, list) and len(identity) == 4 and type(identity[2]) is int:
        return ui.tr("{0} · exemplaire {1}").format(label, identity[2])
    return label


@dataclass(frozen=True, slots=True)
class RoleProfile:
    """A RAM-only current-profile projection, never attached to an old row."""

    status: str
    fingerprint: str | None = None
    summaries: tuple[str, ...] = ()
    by_assignment: tuple[tuple[str, str], ...] = ()


def role_profile(snapshot: ship_role_reader.Snapshot | None) -> RoleProfile:
    """Keep pending distinct from the genuinely absent legacy document."""
    if snapshot is None:
        return RoleProfile("pending")
    compared = snapshot.fleet_assignments
    if snapshot.document.status == "absent" and not compared:
        return RoleProfile("absent")
    if snapshot.document.status not in ("valid", "absent"):
        return RoleProfile("invalid")
    summaries = []
    by_assignment = []
    for assignment in ASSIGNMENTS:
        context = snapshot.context(assignment)
        if assignment in compared:
            count = len({item.role.ship_key for item in snapshot.fleet_for(assignment)})
            title = (
                terms.term(
                    "activity", "transport_power_commodities" if assignment == "power_transport" else "flood_markets"
                )
                if assignment in ship_roles.CARGO_ASSIGNMENTS
                else tr(ROLE_LABELS["laser_mining" if assignment == "ring_mining" else "planetary_mining"])
            )
            text = (
                tr("{0} · flotte comparée ({1})").format(title, count)
                if count
                else tr("{0} · aucun montage compatible reçu").format(title)
            )
            by_assignment.append((assignment, text))
            summaries.append(text)
            continue
        if context is None:
            if snapshot.document.status == "absent":
                continue
            return RoleProfile("invalid")
        role = context.role
        capacity = ship_role_reader.effective_capacity(context)
        quantity = tr("{0} t").format(capacity) if capacity is not None else tr("soute inconnue")
        pad = role.field("pad").value
        access = tr("pad {0}").format(pad) if pad is not None else tr("pad inconnu")
        title = tr(ROLE_LABELS[role.role])
        if role.mode == "automatic":
            declared = assignment in ship_roles.CARGO_ASSIGNMENTS and any(
                role.field(name).origin == "user" for name in ("capacity", "pad")
            )
            ship = tr("Configuration déclarée") if declared else tr("profil de secours hérité")
        else:
            ship = _ship_label(role.field("model").value, role.ship_key, role.mode)
        text = tr("{0} : {1}, {2}, {3}").format(title, ship, quantity, access)
        by_assignment.append((assignment, text))
        if text not in summaries:
            summaries.append(text)
    return RoleProfile("current", candidates.ranking_role_fingerprint(snapshot), tuple(summaries), tuple(by_assignment))


def freshness_difference(parameters: Mapping[str, Any], profile: RoleProfile | None) -> tuple[str, str] | None:
    """Compare stored calculation ownership without interpreting stored prose."""
    activities = parameters.get("activities")
    if (
        isinstance(activities, (list, tuple))
        and activities
        and all(isinstance(key, str) and key in candidates.SCOREABLE_ACTIVITIES for key in activities)
        and not candidates.requires_fleet(activities)
    ):
        return None
    if profile is None:
        return None
    if profile.status == "pending":
        return tr("configurations en préparation"), tr("Le contexte des vaisseaux n'est pas encore reçu.")
    if profile.status == "invalid":
        return tr("configurations à vérifier"), tr("Le profil de vaisseaux conservé n'est pas lisible.")
    recorded = parameters.get("ship_role_fingerprint")
    if (profile.status == "current" and recorded != profile.fingerprint) or (
        profile.status == "absent" and recorded is not None
    ):
        return (
            tr("classement avant le choix des vaisseaux"),
            tr(
                "Les chiffres conservés utilisent d'autres configurations. "
                "Le prochain calcul local appliquera ton choix."
            ),
        )
    return None


def option_role_text(
    option: Mapping[str, Any], *, lang: Lang | None = None, missing_model_as_unknown: bool = False
) -> str:
    """Describe only the immutable context stored with this option or activity."""
    metadata = option.get("role_context")
    if not isinstance(metadata, Mapping) or metadata.get("role") not in ROLE_LABELS:
        return ""
    ui = lang or i18n.interface()
    fields = metadata.get("fields")
    fields = fields if isinstance(fields, Mapping) else {}
    key = metadata.get("capacity_field")
    if key not in ("capacity", "useful_capacity"):
        key = "capacity" if metadata.get("legacy") else "useful_capacity"
    capacity = fields.get(key)
    capacity = capacity.get("value") if isinstance(capacity, Mapping) else None
    pad = fields.get("pad")
    pad = pad.get("value") if isinstance(pad, Mapping) else None
    mode = metadata.get("mode")
    model = fields.get("model")
    model = model.get("value") if isinstance(model, Mapping) else None
    identity = metadata.get("ship_key")
    if missing_model_as_unknown and not (isinstance(model, str) and model.strip()):
        ship = ui.tr("modèle inconnu")
        if type(identity) in (tuple, list) and len(identity) == 4 and type(identity[2]) is int:
            ship = ui.tr("{0} · exemplaire {1}").format(ship, identity[2])
    else:
        ship = _ship_label(model, identity, mode, lang=lang)
    text = ui.tr("Configuration du calcul : {0} · {1} · {2} · {3} · {4}.").format(
        ui.tr(ROLE_LABELS[metadata["role"]]),
        ui.tr(MODE_LABELS[mode]) if mode in MODE_LABELS else ui.tr("source inconnue"),
        ship,
        ui.tr("{0} t").format(capacity) if capacity is not None else ui.tr("soute inconnue"),
        ui.tr("pad {0}").format(pad) if pad is not None else ui.tr("pad inconnu"),
    )
    reference = metadata.get("reference")
    if isinstance(reference, Mapping) and isinstance(reference.get("timestamp"), str):
        # The original timestamp stays attached to the original calculation.
        text += " " + ui.tr("Équipement de référence du {0}.").format(_stamp(reference["timestamp"], lang=lang))
    if metadata.get("reasons"):
        text += " " + ui.tr("Cette configuration n'est pas disponible pour le calcul.")
    return text
