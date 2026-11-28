# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Project one captured mission-faction snapshot without acquiring any data."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from emerit.bgs_recap import _number
from emerit.i18n import N_, Lang, Nn_
from emerit.powerplay import iso_utc, parse_timestamp

FACTION_COLUMNS = (N_("Faction"), N_("Remises"), N_("Crans relevés"), N_("Systèmes connus"))
MISSION_COLUMNS = (N_("Remise"), N_("Donneur"), N_("Effets relevés"), N_("Couverture"))
FACTION_COLUMN_HELP = (
    N_("Factions nommées dans les effets des missions, sans changer la faction suivie."),
    N_("Remises distinctes touchant cette faction. Une même remise peut toucher plusieurs factions."),
    N_("Sous-totaux connus et entrées inconnues séparés ; les crans ne sont pas des points d'influence."),
    N_("Nombre de systèmes nommés dans les effets. Les lieux inconnus restent distincts ; le détail est disponible."),
)
MISSION_COLUMN_HELP = (
    N_("Date de la remise relevée ; ce n'est pas la date d'acceptation ni un tick BGS."),
    N_("Faction donneuse écrite dans la remise ; elle n'est pas nécessairement touchée par ses effets."),
    N_("Direction, montant et système des effets sont connus ou inconnus indépendamment."),
    N_("Réserves des effets disponibles ; un effet sans faction n'est attribué ni au donneur ni à la faction suivie."),
)
UNKNOWN = N_("inconnu")
UNKNOWN_SYSTEM = N_("système inconnu")
UNKNOWN_DATE = N_("Date de remise inconnue")
NO_MISSIONS = N_("Aucune remise relevée sur la période dans les journaux disponibles.")
COMPLETED = Nn_("Remise relevée : {0}", "Remises relevées : {0}")
NAMED = N_("Factions nommées touchées : {0}")
UNATTRIBUTED = Nn_("{0} remise sans faction affectée identifiable.", "{0} remises sans faction affectée identifiable.")
INCOMPLETE = N_("Des effets sont incomplets ou inconnus ; consulte leur couverture dans le détail.")
UP = N_("Favorables relevés : {0}")
DOWN = N_("Défavorables relevés : {0}")
UNDIRECTED = N_("Direction inconnue, crans relevés : {0}")
UNKNOWN_ENTRIES = Nn_("{0} entrée de montant inconnu", "{0} entrées de montant inconnu")
INCOMPLETE_EFFECTS = Nn_("{0} effet incomplet", "{0} effets incomplets")
UNLOCATED = Nn_("{0} entrée non localisée", "{0} entrées non localisées")
UNKNOWN_NAMES = Nn_("{0} nom de système inconnu", "{0} noms de système inconnus")
EFFECT = N_("{0} · {1} · crans relevés : {2}")
DIRECTIONS = {"up": N_("favorable"), "down": N_("défavorable"), None: N_("direction inconnue")}
NO_ENTRIES = N_("Aucune entrée d'influence relevée pour cet effet.")
COMPLETE = N_("Aucune réserve sur les champs relevés ; leur effet réel sur l'influence n'est pas mesuré.")
REASON_WORDS = {
    "invalid_date": UNKNOWN_DATE,
    "missing_effects": N_("Liste des effets absente."),
    "invalid_effects": N_("Liste des effets illisible."),
    "invalid_effect_item": N_("Effet illisible."),
    "unknown_faction": N_("Faction affectée inconnue."),
    "missing_influence": N_("Liste des entrées d'influence absente."),
    "invalid_influence": N_("Liste des entrées d'influence illisible."),
    "invalid_influence_item": N_("Entrée d'influence illisible."),
    "unknown_direction": N_("Direction d'un effet inconnue."),
    "unknown_amount": N_("Montant des crans inconnu."),
    "unknown_system": N_("Système d'un effet inconnu."),
    "unknown_system_name": N_("Nom d'un système inconnu."),
    "unqueryable_system_address": N_("Nom d'un système indisponible localement."),
}
LIMITS = N_(
    "Missions terminées seulement, d'après les journaux disponibles. Le donneur n'est pas une preuve de faction"
    " affectée. Une remise peut toucher plusieurs factions ; leurs comptes ne s'additionnent pas en un total unique."
    " Les crans ne mesurent pas ton effet sur l'influence."
)
REPORT_TITLE = N_("Missions BGS par faction")
REPORT_FACTION = N_("Faction consultée : {0}")
REPORT_DATES = N_("Du {0} au {1}")
REPORT_COMPUTED = N_("Calculé le {0} ; la date d'acquisition des journaux n'est pas établie ici.")
REPORT_COUNT = N_("Remises touchant cette faction : {0}")
REPORT_DETAILS = N_("Remises relevées pour cette faction")
REPORT_MORE = Nn_("{0} autre remise dans Emerit.", "{0} autres remises dans Emerit.")
REPORT_DETAIL_NOTE = N_("Détail complet dans Emerit ; le message peut en abréger les lignes.")
REPORT_GIVER = N_("Donneur : {0}")
_COVERAGE = (
    "completed_events",
    "named_effect_events",
    "events_without_named_effect",
    "absent_effect_lists",
    "invalid_effect_lists",
    "invalid_effect_items",
    "unnamed_effect_items",
    "absent_influence_lists",
    "invalid_influence_lists",
    "invalid_influence_items",
    "unknown_direction_entries",
    "unknown_amount_entries",
    "unlocated_entries",
    "unresolved_system_names",
    "unknown_date_events",
)


def _integer(value: Any, *, positive: bool = False) -> int:
    if type(value) is not int or value < (1 if positive else 0):
        raise ValueError("Invalid mission snapshot integer")
    return value


def integer_text(value: int, *, lang: Lang) -> str:
    """Keep exact nonnegative counters in action labels as well as tables."""
    return _number(_integer(value), lang)


def _reasons(value: Mapping[str, Any]) -> None:
    reasons = value.get("reasons")
    if not isinstance(reasons, list) or any(
        not isinstance(reason, str) or reason not in REASON_WORDS for reason in reasons
    ):
        raise ValueError("Invalid mission coverage reasons")


def _optional_text(value: Any) -> None:
    if value is not None and (not isinstance(value, str) or not value.strip()):
        raise ValueError("Invalid optional mission text")


def _state(value: Any) -> None:
    if not isinstance(value, str) or value not in ("absent", "invalid", "empty", "present"):
        raise ValueError("Invalid mission list state")


def _facts(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """Reject malformed counters rather than silently rendering them as zero."""
    if type(snapshot.get("schema_version")) is not int or snapshot["schema_version"] != 1:
        raise ValueError("Invalid mission snapshot schema")
    identity = snapshot.get("identity")
    if not isinstance(identity, Mapping):
        raise ValueError("Missing mission snapshot identity")
    _integer(identity.get("generation"))
    _integer(identity.get("snapshot_id"), positive=True)
    facts = snapshot.get("facts")
    if not isinstance(facts, Mapping) or type(facts.get("schema_version")) is not int or facts["schema_version"] != 1:
        raise ValueError("Invalid mission facts schema")
    for key in ("period", "start", "end"):
        if not isinstance(facts.get(key), str):
            raise ValueError("Invalid mission period")
    if not isinstance(facts.get("factions"), list) or not isinstance(facts.get("missions"), list):
        raise ValueError("Invalid mission facts lists")
    coverage = facts.get("coverage")
    if not isinstance(coverage, Mapping):
        raise ValueError("Invalid mission coverage")
    for key in _COVERAGE:
        _integer(coverage.get(key))
    keys = set()
    for faction in facts["factions"]:
        if not isinstance(faction, Mapping) or not isinstance(faction.get("key"), str) or not faction["key"]:
            raise ValueError("Invalid mission faction")
        if faction["key"] in keys or not isinstance(faction.get("name"), str) or not faction["name"]:
            raise ValueError("Invalid mission faction name")
        keys.add(faction["key"])
        for key in ("completed_count", "incomplete_effects", "unlocated_entries"):
            _integer(faction.get(key))
        for key in ("up", "down", "undirected"):
            subtotal = faction.get(key)
            if not isinstance(subtotal, Mapping):
                raise ValueError("Invalid mission subtotal")
            _integer(subtotal.get("known"))
            _integer(subtotal.get("unknown_entries"))
        for key in ("mission_keys", "system_addresses"):
            if not isinstance(faction.get(key), list):
                raise ValueError("Invalid mission keys")
            for value in faction[key]:
                _integer(value, positive=True)
    for mission in facts["missions"]:
        if not isinstance(mission, Mapping):
            raise ValueError("Invalid mission")
        _integer(mission.get("key"), positive=True)
        _reasons(mission)
        _state(mission.get("effects_state"))
        _optional_text(mission.get("at"))
        if mission.get("at") is not None:
            try:
                parse_timestamp(mission["at"])
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("Invalid mission timestamp") from exc
        _optional_text(mission.get("giver"))
        if not isinstance(mission.get("effects"), list):
            raise ValueError("Invalid mission effects")
        for effect in mission["effects"]:
            if not isinstance(effect, Mapping) or not isinstance(effect.get("influence"), list):
                raise ValueError("Invalid mission effect")
            _integer(effect.get("index"))
            _state(effect.get("influence_state"))
            _optional_text(effect.get("faction_key"))
            _optional_text(effect.get("faction_name"))
            _reasons(effect)
            for entry in effect["influence"]:
                if not isinstance(entry, Mapping) or entry.get("direction") not in (None, "up", "down"):
                    raise ValueError("Invalid mission influence")
                _integer(entry.get("index"))
                _reasons(entry)
                if entry.get("system_name") is not None and not isinstance(entry["system_name"], str):
                    raise ValueError("Invalid mission system name")
                if entry.get("amount") is not None:
                    _integer(entry["amount"])
                if entry.get("system_address") is not None:
                    _integer(entry["system_address"], positive=True)
    return facts


def _plural(words: tuple[str, str], value: int, lang: Lang) -> str:
    return lang.ntr(*words, value).format(_number(value, lang))


def overview(snapshot: Mapping[str, Any], *, lang: Lang) -> list[str]:
    """Share the same direct-event discovery across both Recap entry points."""
    facts = _facts(snapshot)
    coverage = facts["coverage"]
    count = coverage["completed_events"]
    if not count:
        return [lang.tr(NO_MISSIONS)]
    result = [_plural(COMPLETED, count, lang), lang.tr(NAMED).format(_number(len(facts["factions"]), lang))]
    if coverage["events_without_named_effect"]:
        result.append(_plural(UNATTRIBUTED, coverage["events_without_named_effect"], lang))
    if any(coverage[key] for key in _COVERAGE[3:]):
        result.append(lang.tr(INCOMPLETE))
    return result


def _subtotal_lines(faction: Mapping[str, Any], lang: Lang) -> list[str]:
    result = []
    for key, label in (("up", UP), ("down", DOWN), ("undirected", UNDIRECTED)):
        subtotal = faction[key]
        if key == "undirected" and not any(subtotal.values()):
            continue
        line = lang.tr(label).format(_number(subtotal["known"], lang))
        if subtotal["unknown_entries"]:
            line += " · " + _plural(UNKNOWN_ENTRIES, subtotal["unknown_entries"], lang)
        result.append(line)
    if faction["incomplete_effects"]:
        result.append(_plural(INCOMPLETE_EFFECTS, faction["incomplete_effects"], lang))
    return result


def factions(snapshot: Mapping[str, Any], *, lang: Lang) -> list[dict[str, Any]]:
    """Return four columns whose rows select factions, never navigate systems."""
    facts = _facts(snapshot)
    named: dict[str, set[int]] = {}
    for mission in facts["missions"]:
        for effect in mission["effects"]:
            if effect.get("faction_key"):
                found = named.setdefault(effect["faction_key"], set())
                found.update(entry["system_address"] for entry in effect["influence"] if entry.get("system_name"))
    result = []
    for faction in facts["factions"]:
        named_count = len(named.get(faction["key"], ()))
        system_lines = [_number(named_count, lang)]
        unknown = len(faction["system_addresses"]) - named_count
        if unknown:
            system_lines.append(_plural(UNKNOWN_NAMES, unknown, lang))
        if faction["unlocated_entries"]:
            system_lines.append(_plural(UNLOCATED, faction["unlocated_entries"], lang))
        result.append(
            {
                "key": faction["key"],
                "name": faction["name"],
                "cells": [
                    [faction["name"], faction["name"].casefold(), lang.tr(FACTION_COLUMN_HELP[0])],
                    [
                        _number(faction["completed_count"], lang),
                        faction["completed_count"],
                        lang.tr(FACTION_COLUMN_HELP[1]),
                    ],
                    [
                        "\n".join(_subtotal_lines(faction, lang)),
                        (faction["up"]["known"], faction["down"]["known"]),
                        lang.tr(FACTION_COLUMN_HELP[2]),
                    ],
                    ["\n".join(system_lines), named_count, lang.tr(FACTION_COLUMN_HELP[3])],
                ],
            }
        )
    return result


def _selected(facts: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    for faction in facts["factions"]:
        if faction["key"] == key:
            return faction
    raise ValueError("Faction absent from the mission snapshot")


def _stamp(moment: str | None, lang: Lang) -> tuple[str, tuple[Any, ...]]:
    if moment is None:
        return lang.tr(UNKNOWN_DATE), (1, ())
    at = parse_timestamp(moment)
    return f"{lang.day_month(at)} {at:%H:%M} UTC", (
        0,
        (at.year, at.month, at.day, at.hour, at.minute, at.second, at.microsecond),
    )


def _mission_row(mission: Mapping[str, Any], effects: list[Mapping[str, Any]], lang: Lang) -> dict[str, Any]:
    at, sort_at = _stamp(mission.get("at"), lang)
    lines: list[str] = []
    reasons = list(mission.get("reasons") or ())
    for effect in effects:
        reasons.extend(effect.get("reasons") or ())
        if not effect["influence"]:
            lines.append(lang.tr(NO_ENTRIES))
        for entry in effect["influence"]:
            lines.append(
                lang.tr(EFFECT).format(
                    entry.get("system_name") or lang.tr(UNKNOWN_SYSTEM),
                    lang.tr(DIRECTIONS[entry["direction"]]),
                    _number(entry["amount"], lang),
                )
            )
            reasons.extend(entry.get("reasons") or ())
    # Unnamed effects on the same hand-in remain a reserve, never an allocation.
    if any(not effect.get("faction_key") for effect in mission["effects"]):
        reasons.append("unknown_faction")
    coverage = "\n".join(lang.tr(REASON_WORDS[reason]) for reason in dict.fromkeys(reasons)) or lang.tr(COMPLETE)
    giver = mission.get("giver") or lang.tr(UNKNOWN)
    return {
        "key": str(mission["key"]),
        "name": at,
        "cells": [
            [at, (*sort_at, mission["key"]), lang.tr(MISSION_COLUMN_HELP[0])],
            [giver, giver.casefold(), lang.tr(MISSION_COLUMN_HELP[1])],
            ["\n".join(lines), len(lines), lang.tr(MISSION_COLUMN_HELP[2])],
            [coverage, len(set(reasons)), lang.tr(MISSION_COLUMN_HELP[3])],
        ],
    }


def rows(snapshot: Mapping[str, Any], faction_key: str, *, lang: Lang) -> list[dict[str, Any]]:
    """Present each selected hand-in once and retain every recorded effect."""
    facts = _facts(snapshot)
    _selected(facts, faction_key)
    return [
        _mission_row(
            mission, [effect for effect in mission["effects"] if effect.get("faction_key") == faction_key], lang
        )
        for mission in facts["missions"]
        if any(effect.get("faction_key") == faction_key for effect in mission["effects"])
    ]


def _unattributed(facts: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [
        mission
        for mission in facts["missions"]
        if mission["effects_state"] in ("absent", "invalid", "empty")
        or any(not effect.get("faction_key") for effect in mission["effects"])
    ]


def unattributed_count(snapshot: Mapping[str, Any]) -> int:
    """Count hand-ins with unresolved effects, including partly named hand-ins."""
    return len(_unattributed(_facts(snapshot)))


def unattributed_rows(snapshot: Mapping[str, Any], *, lang: Lang) -> list[dict[str, Any]]:
    """Show unresolved effects without creating an imaginary faction."""
    return [
        _mission_row(mission, [effect for effect in mission["effects"] if not effect.get("faction_key")], lang)
        for mission in _unattributed(_facts(snapshot))
    ]


def report(
    snapshot: Mapping[str, Any],
    faction_key: str,
    *,
    lang: Lang,
    signature: str,
    now: datetime,
    per_report: int = 8,
    kind: str = "activity",
) -> dict[str, Any]:
    """Compose a mission-only manual personal report from the captured facts."""
    from emerit import share

    if kind not in ("activity", "activity_bgs"):
        raise ValueError("Invalid personal BGS destination")

    facts = _facts(snapshot)
    faction = _selected(facts, faction_key)
    chosen = rows(snapshot, faction_key, lang=lang)
    lines = [
        lang.tr(REPORT_FACTION).format(faction["name"]),
        lang.tr(REPORT_DATES).format(
            share._stamp(parse_timestamp(facts["start"]), "f"), share._stamp(parse_timestamp(facts["end"]), "f")
        ),
        lang.tr(REPORT_COMPUTED).format(share._stamp(parse_timestamp(snapshot["computed_at"]), "f")),
        lang.tr(REPORT_COUNT).format(_number(faction["completed_count"], lang)),
        *_subtotal_lines(faction, lang),
        lang.tr(LIMITS),
        lang.tr(REPORT_DETAIL_NOTE),
    ]
    embeds = [
        {
            "title": f"📋 {share.recap_heading(signature, lang)} · {lang.tr(REPORT_TITLE)}",
            "description": "\n".join(lines),
            "color": share.KIND_COLORS["activity"],
        }
    ]
    if chosen:
        details = [
            {
                "name": row["cells"][0][0],
                "value": "\n".join(
                    (lang.tr(REPORT_GIVER).format(row["cells"][1][0]), row["cells"][2][0], row["cells"][3][0])
                ),
                "inline": False,
            }
            for row in chosen[: max(1, min(per_report, 8))]
        ]
        embeds.append({"title": lang.tr(REPORT_DETAILS), "color": share.KIND_COLORS["activity"]})
        while True:
            embeds[1]["fields"] = details
            omitted = len(chosen) - len(details)
            if omitted:
                embeds[1]["description"] = _plural(REPORT_MORE, omitted, lang)
            else:
                embeds[1].pop("description", None)
            share._footer(embeds[-1], iso_utc(now), lang.tr(share.ACTIVITY_FOOTER))
            payload = share._payload(kind, copy.deepcopy(embeds), lang=lang)
            retained = len(payload["embeds"][1].get("fields") or []) if len(payload["embeds"]) > 1 else 0
            if retained == len(details):
                return payload
            details = details[:retained]
    share._footer(embeds[-1], iso_utc(now), lang.tr(share.ACTIVITY_FOOTER))
    return share._payload(kind, embeds, lang=lang)
