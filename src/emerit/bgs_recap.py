# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Present recorded faction work from the existing personal recap snapshot.

This projection neither reads journals nor estimates BGS outcomes. The observed
influence is collective context and is deliberately absent from the personal
report. The report belongs to the existing Recap webhook, never the public BGS
digest or its automatic reports.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from dataclasses import fields
from datetime import datetime
from typing import Any

from emerit.contribution import FactionWork
from emerit.i18n import N_, THIN_SPACE, Lang, Nn_
from emerit.powerplay import iso_utc, parse_timestamp

FIELDS = tuple(item.name for item in fields(FactionWork))
COLUMNS = (
    N_("Système"),
    N_("Missions et crans"),
    N_("Crédits relevés"),
    N_("Autres actions"),
    N_("Influence observée"),
)
COLUMN_HELP = (
    N_("Systèmes où des actions ont été relevées pour la faction suivie, quel que soit leur groupe Powerplay."),
    N_(
        "Missions terminées et crans favorables ou défavorables écrits dans leurs effets. Une mission peut toucher"
        " plusieurs systèmes sans être comptée plusieurs fois ; les crans ne sont pas des points d'influence."
    ),
    N_(
        "Primes et obligations remises pour la faction, bénéfice commercial positif et données vendues à ses"
        " stations. Les pertes commerciales ne sont pas comptées. Aucun effet sur l'influence n'est calculé."
    ),
    N_(
        "Missions échouées ou abandonnées et meurtres enregistrés dans la juridiction de la faction. Les agents"
        " identifiés par scan sont séparés ; la faction des autres victimes n'est pas établie par ce compteur."
    ),
    N_(
        "Dernier relevé connu ; date du relevé inconnue. L'évolution en points d'influence est une différence entre"
        " pourcentages ; elle est collective et ne mesure pas ton effet BGS."
    ),
)
LIMITS_NOTE = N_(
    "D'après les journaux disponibles et les actions que le bilan existant peut attribuer. Les crans de mission ne"
    " sont pas des points d'influence. Les crédits ne mesurent pas un effet BGS. Les autres meurtres dans la"
    " juridiction peuvent comprendre des victimes dont la faction est inconnue."
)
INFLUENCE_NOTE = N_(
    "L'influence est un contexte collectif observé, pas ton résultat personnel. La date du relevé est inconnue."
)
NO_FACTION = N_("Aucune faction suivie : choisis la faction dans l'écran Stratégie ou renseigne ton escadron.")
NO_ACTIONS = N_("Aucune action relevée pour cette faction sur la période dans les journaux disponibles.")
UNKNOWN = N_("inconnu")
MISSION_COUNT = N_("Missions terminées : {0}")
UP_COUNT = N_("Crans favorables : {0}")
DOWN_COUNT = N_("Crans défavorables : {0}")
CREDIT_LABELS = (
    ("bounties", N_("Primes et obligations remises : {0}")),
    ("trade", N_("Bénéfice commercial : {0}")),
    ("exploration", N_("Données d'exploration vendues : {0}")),
    ("organic", N_("Données biologiques vendues : {0}")),
)
OTHER_LABELS = (
    ("failed", N_("Missions échouées ou abandonnées : {0}")),
    ("power_kills", N_("Agents de puissance abattus dans la juridiction : {0}")),
    ("faction_kills", N_("Autres meurtres dans la juridiction : {0}")),
)
REPORT_LABEL = N_("Bilan BGS")
PERIOD_LABELS = {"tick": N_("ce cycle Powerplay"), "previous": N_("cycle Powerplay précédent")}
REPORT_FACTION = N_("Faction suivie : {0}")
REPORT_SYSTEMS = N_("Systèmes avec actions relevées ({0})")
REPORT_MORE = Nn_("{0} autre système dans Emerit.", "{0} autres systèmes dans Emerit.")
INFLUENCE_VALUE = N_("Influence relevée : {0}")
INFLUENCE_CHANGE = N_("Évolution observée : {0}")
INFLUENCE_DATE = N_("Date du relevé inconnue")


def _count(work: Mapping[str, Any], key: str) -> int | None:
    value = work.get(key)
    return value if type(value) is int else None


def _number(value: int | None, lang: Lang) -> str:
    """Format exact integer counters without a float conversion."""
    if value is None:
        return lang.tr(UNKNOWN)
    text = f"{value:,}"
    return text.replace(",", THIN_SPACE) if lang.source else text


def _finite(value: Any) -> float | int | None:
    if type(value) is int:
        return value
    return value if type(value) is float and math.isfinite(value) else None


def has_work(work: Mapping[str, Any] | None) -> bool:
    """Select all canonical nonzero counters, excluding metadata and booleans."""
    return bool(work) and any(_finite(work.get(key)) not in (None, 0) for key in FIELDS)


def systems(summary: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Flatten every canonical group once, retaining only recorded faction work."""
    if not summary.get("faction"):
        return []
    found: dict[tuple[str, Any], Mapping[str, Any]] = {}
    for group in summary.get("groups") or []:
        for system in group.get("systems") or []:
            if not has_work(system.get("faction")):
                continue
            address = system.get("address")
            key = ("address", address) if type(address) is int else ("name", str(system.get("name") or ""))
            found.setdefault(key, system)
    return sorted(found.values(), key=lambda item: (str(item.get("name") or "").casefold(), str(item.get("address"))))


def _mission_lines(work: Mapping[str, Any], lang: Lang) -> list[str]:
    values = [_number(_count(work, key), lang) for key in ("missions", "influence_up", "influence_down")]
    for index, (key, sign) in enumerate((("influence_up", "+"), ("influence_down", "−")), start=1):
        if _count(work, key) is not None:
            values[index] = sign + values[index]
    return [
        lang.tr(label).format(value) for label, value in zip((MISSION_COUNT, UP_COUNT, DOWN_COUNT), values, strict=True)
    ]


def _credit_lines(work: Mapping[str, Any], lang: Lang) -> list[str]:
    return [
        lang.tr(label).format(lang.credits(value) if (value := _count(work, key)) is not None else lang.tr(UNKNOWN))
        for key, label in CREDIT_LABELS
    ]


def _other_lines(work: Mapping[str, Any], lang: Lang) -> list[str]:
    return [lang.tr(label).format(_number(_count(work, key), lang)) for key, label in OTHER_LABELS]


def summary_lines(summary: Mapping[str, Any], *, lang: Lang) -> list[str]:
    """Render three groups of totals, preserving the counters' separate units."""
    if not summary.get("faction"):
        return [lang.tr(NO_FACTION), "", ""]
    work = (summary.get("totals") or {}).get("faction") or {}
    return [
        "\n".join(_mission_lines(work, lang)),
        "\n".join(_credit_lines(work, lang)),
        "\n".join(_other_lines(work, lang)),
    ]


def _key(work: Mapping[str, Any], *names: str) -> tuple[int, ...]:
    return tuple(value if (value := _count(work, name)) is not None else -1 for name in names)


def _influence(system: Mapping[str, Any], lang: Lang) -> tuple[str, float | int]:
    value = _finite(system.get("influence")) if system.get("faction_present") else None
    delta = _finite(system.get("influence_delta"))
    lines = [lang.tr(INFLUENCE_VALUE).format(lang.pct(value) if value is not None else lang.tr(UNKNOWN))]
    lines.append(lang.tr(INFLUENCE_CHANGE).format(lang.pts(delta, True) if delta is not None else lang.tr(UNKNOWN)))
    lines.append(lang.tr(INFLUENCE_DATE))
    return "\n".join(lines), value if value is not None else -1


def rows(summary: Mapping[str, Any], *, lang: Lang) -> list[dict[str, Any]]:
    """Return five plain-text cells with raw sort keys and complete help."""
    result = []
    for system in systems(summary):
        work = system.get("faction") or {}
        name = str(system.get("name") or "?")
        influence, influence_key = _influence(system, lang)
        result.append(
            {
                "address": system.get("address"),
                "name": name,
                "cells": [
                    [name, name.casefold(), lang.tr(COLUMN_HELP[0])],
                    [
                        "\n".join(_mission_lines(work, lang)),
                        _key(work, "missions", "influence_up", "influence_down"),
                        lang.tr(COLUMN_HELP[1]),
                    ],
                    [
                        "\n".join(_credit_lines(work, lang)),
                        _key(work, "bounties", "trade", "exploration", "organic"),
                        lang.tr(COLUMN_HELP[2]),
                    ],
                    [
                        "\n".join(_other_lines(work, lang)),
                        _key(work, "failed", "power_kills", "faction_kills"),
                        lang.tr(COLUMN_HELP[3]),
                    ],
                    [influence, influence_key, lang.tr(COLUMN_HELP[4])],
                ],
            }
        )
    return result


def report(
    summary: Mapping[str, Any],
    *,
    lang: Lang,
    signature: str,
    now: datetime,
    per_group: int = 6,
    kind: str = "activity",
) -> dict[str, Any]:
    """Compose only recorded faction work for the manual personal-report path."""
    from emerit import share

    if kind not in ("activity", "activity_bgs"):
        raise ValueError("Invalid personal BGS destination")

    start, end = parse_timestamp(str(summary["start"])), parse_timestamp(str(summary["end"]))
    period = PERIOD_LABELS.get(str(summary.get("period") or ""), str(summary.get("period_label") or ""))
    title = f"📋 {share.recap_heading(signature, lang)} · {lang.tr(REPORT_LABEL)}"
    if period:
        title += f" · {lang.tr(period)}"
    lines = [lang.tr(N_("Du {0} au {1}")).format(share._stamp(start, "f"), share._stamp(end, "f"))]
    faction = summary.get("faction")
    chosen = systems(summary)
    if faction:
        lines.append(lang.tr(REPORT_FACTION).format(faction))
        lines.extend(summary_lines(summary, lang=lang))
        if not chosen and not has_work((summary.get("totals") or {}).get("faction")):
            lines.append(lang.tr(NO_ACTIONS))
        lines.append(lang.tr(LIMITS_NOTE))
    else:
        lines.append(lang.tr(NO_FACTION))
    embeds: list[dict[str, Any]] = [
        {"title": title, "description": "\n".join(lines), "color": share.KIND_COLORS["activity"]}
    ]
    if chosen:
        selected = chosen[: max(1, min(per_group, 8))]
        details = []
        for system in selected:
            work = system.get("faction") or {}
            details.append(
                {
                    "name": str(system.get("name") or "?"),
                    "value": "\n".join(
                        [*_mission_lines(work, lang), *_credit_lines(work, lang), *_other_lines(work, lang)]
                    ),
                    "inline": False,
                }
            )
        embeds.append(
            {
                "title": lang.tr(REPORT_SYSTEMS).format(_number(len(chosen), lang)),
                "color": share.KIND_COLORS["activity"],
            }
        )
        while True:
            body = embeds[1]
            body["fields"] = details
            omitted = len(chosen) - len(details)
            if omitted:
                body["description"] = lang.ntr(*REPORT_MORE, omitted).format(_number(omitted, lang))
            else:
                body.pop("description", None)
            share._footer(embeds[-1], iso_utc(now), lang.tr(share.ACTIVITY_FOOTER))
            payload = share._payload(kind, copy.deepcopy(embeds), lang=lang)
            retained = len(payload["embeds"][1].get("fields") or []) if len(payload["embeds"]) > 1 else 0
            if retained == len(details):
                return payload
            details = details[:retained]
    share._footer(embeds[-1], iso_utc(now), lang.tr(share.ACTIVITY_FOOTER))
    return share._payload(kind, embeds, lang=lang)
