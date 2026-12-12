# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Pure, source-bounded personal BGS projections for every recorded faction."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from emerit import bgs_missions, bgs_recap, market_law, terms
from emerit.bgs import faction_key as canonical_key
from emerit.i18n import N_, Lang
from emerit.powerplay import parse_timestamp

CREDIT_KINDS = ("bond", "bounties", "purchase", "trade", "exploration", "organic")
KINDS = ("mission", "failed", *CREDIT_KINDS, "power_kills", "faction_kills")
COLUMNS = (N_("Faction"), N_("Système"), N_("Missions et crans"), N_("Crédits relevés"), N_("Autres actions"))
COLUMN_HELP = (
    N_("Faction nommée par les faits relevés ; ce choix ne change pas la faction suivie."),
    N_("Lieu reçu de l'action ou de son effet ; une localisation incomplète reste distincte."),
    N_("Remises distinctes et crans relevés, sans mesure de ton effet sur l'influence."),
    N_("Achats, bénéfices positifs et remises. Les obligations obtenues peuvent aussi figurer dans les remises."),
    N_("Échecs ou abandons et meurtres dans la juridiction ; la victime n'est pas attribuée à cette faction."),
)
DETAIL_COLUMNS = (N_("Date relevée"), N_("Action"), N_("Factions"), N_("Systèmes"), N_("Relevés et réserves"))
DETAIL_COLUMN_HELP = (
    N_("Date de l'événement relevé, pas un tick BGS."),
    N_("Type de fait écrit dans les journaux disponibles."),
    COLUMN_HELP[0],
    COLUMN_HELP[1],
    N_("Unités, donneur et réserves des seuls faits du périmètre consulté."),
)
UNKNOWN = N_("inconnu")
UNLOCATED = N_("Localisation incomplète")
EMPTY = N_("Aucune action BGS relevée dans les journaux disponibles sur la période.")
EMPTY_ATTRIBUTABLE = N_("Aucune action BGS attribuable à une faction dans les journaux disponibles sur la période.")
NONADDITIVE = N_("Une action peut toucher plusieurs factions ou systèmes : leurs comptes ne s'additionnent pas.")
LIMITS = N_(
    "Les faits relevés ne mesurent pas ton effet sur l'influence "
    "et n'établissent pas une intention de soutien ou d'opposition."
)
LABELS = {
    "mission": N_("Mission terminée"),
    "failed": N_("Mission échouée ou abandonnée"),
    "bond": N_("Obligations de combat obtenues"),
    "bounties": N_("Primes et obligations remises"),
    "purchase": N_("Achats à la station"),
    "trade": N_("Bénéfice commercial positif"),
    "exploration": N_("Données d'exploration vendues"),
    "organic": N_("Données biologiques vendues"),
    "power_kills": N_("Agents de puissance abattus dans la juridiction"),
    "faction_kills": N_("Autres meurtres dans la juridiction"),
}
EXTRA_REASONS = {
    "unknown_giver": N_("Donneur inconnu."),
    "unknown_station_faction": N_("Propriétaire de la station non établi."),
    "unknown_jurisdiction": N_("Faction de juridiction inconnue."),
    "unknown_amount": N_("Montant inconnu."),
    "invalid_amount": N_("Montant illisible."),
    "no_influence_entry": N_("Aucune entrée d'influence relevée pour cet effet."),
}
REASONS = {**bgs_missions.REASON_WORDS, **EXTRA_REASONS}
COVERAGE = (
    "event_count",
    "attributed_event_count",
    "events_without_named_faction",
    "unattributed_event_count",
    "unlocated_event_count",
    "unknown_amount_event_count",
    "unknown_date_event_count",
    "incomplete_event_count",
    "unresolved_name_event_count",
)
EVENT_FIELDS = {"key", "kind", "at", "giver", "assignments", "reasons"}
ASSIGNMENT_FIELDS = {
    "index",
    "faction_key",
    "faction_name",
    "system_address",
    "system_name",
    "quantity_state",
    "amount",
    "direction",
    "effect_index",
    "entry_index",
    "reasons",
}


def _int(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def _text(value: Any) -> bool:
    return value is None or isinstance(value, str) and bool(value.strip())


def _reasons(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(x, str) and x in REASONS for x in value)


def coverage(events: list[dict[str, Any]]) -> dict[str, int]:
    """Count explicitly defined event populations, including overlapping reserves."""
    return {
        "event_count": len(events),
        "attributed_event_count": sum(any(a["faction_key"] for a in e["assignments"]) for e in events),
        "events_without_named_faction": sum(not any(a["faction_key"] for a in e["assignments"]) for e in events),
        "unattributed_event_count": sum(any(a["faction_key"] is None for a in e["assignments"]) for e in events),
        "unlocated_event_count": sum(any(a["system_address"] is None for a in e["assignments"]) for e in events),
        "unknown_amount_event_count": sum(
            any(a["quantity_state"] == "unknown" for a in e["assignments"]) for e in events
        ),
        "unknown_date_event_count": sum(e["at"] is None for e in events),
        "incomplete_event_count": sum(
            bool(e["reasons"]) or any(a["reasons"] for a in e["assignments"]) for e in events
        ),
        "unresolved_name_event_count": sum(
            any(a["system_address"] is not None and a["system_name"] is None for a in e["assignments"]) for e in events
        ),
    }


def validate(snapshot: Mapping[str, Any]) -> None:
    """Refuse malformed received facts rather than manufacture an empty success."""
    if not isinstance(snapshot, Mapping) or set(snapshot) != {
        "schema_version",
        "identity",
        "facts",
        "computed_at",
        "report_lang",
        "signature",
    }:
        raise ValueError("Invalid BGS snapshot")
    if type(snapshot["schema_version"]) is not int or snapshot["schema_version"] != 1:
        raise ValueError("Invalid BGS snapshot version")
    identity = snapshot["identity"]
    if (
        not isinstance(identity, Mapping)
        or set(identity) != {"generation", "snapshot_id"}
        or not _int(identity["generation"])
        or not _int(identity["snapshot_id"], 1)
    ):
        raise ValueError("Invalid BGS identity")
    if not isinstance(snapshot["report_lang"], Lang) or not isinstance(snapshot["signature"], str):
        raise ValueError("Invalid BGS message context")
    facts = snapshot["facts"]
    if not isinstance(facts, Mapping) or (set(facts) - {"deliveries"}) != {
        "schema_version",
        "period",
        "start",
        "end",
        "events",
        "factions",
        "coverage",
    }:
        raise ValueError("Invalid BGS facts")
    deliveries = facts.get("deliveries", [])
    if not isinstance(deliveries, list):
        raise ValueError("Invalid construction deliveries")
    for depot in deliveries:
        if (
            not isinstance(depot, Mapping)
            or set(depot) != {"address", "system", "market", "station", "cargo"}
            or any(depot[k] is not None and not _int(depot[k], 1) for k in ("address", "market"))
            or any(not _text(depot[k]) for k in ("station", "system"))
            or not isinstance(depot["cargo"], Mapping)
            or not depot["cargo"]
            or any(not isinstance(k, str) or not k.strip() or not _int(v, 1) for k, v in depot["cargo"].items())
        ):
            raise ValueError("Invalid construction delivery")
    from emerit.contribution import PERIODS

    if (
        type(facts["schema_version"]) is not int
        or facts["schema_version"] != 1
        or not isinstance(facts["period"], str)
        or facts["period"] not in PERIODS
    ):
        raise ValueError("Invalid BGS facts context")
    if not all(isinstance(x, str) for x in (facts["start"], facts["end"], snapshot["computed_at"])):
        raise ValueError("Invalid BGS dates")
    try:
        start, end, computed = (parse_timestamp(x) for x in (facts["start"], facts["end"], snapshot["computed_at"]))
        if start > end or end > computed:
            raise ValueError("Invalid BGS bounds")
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid BGS dates") from exc
    events, names, keys = facts["events"], {}, set()
    if not isinstance(events, list):
        raise ValueError("Invalid BGS events")
    for event in events:
        if (
            not isinstance(event, Mapping)
            or set(event)
            not in (EVENT_FIELDS, EVENT_FIELDS | {"market"}, EVENT_FIELDS | {"port"}, EVENT_FIELDS | {"opponent"})
            or not _int(event["key"], 1)
            or event["key"] in keys
            or event["kind"] not in KINDS
        ):
            raise ValueError("Invalid BGS event")
        if "opponent" in event and (event["kind"] != "bond" or not _text(event["opponent"])):
            raise ValueError("Invalid combat opponent")
        if "port" in event and (
            event["kind"] != "purchase" or not isinstance(event["port"], str) or not event["port"].strip()
        ):
            raise ValueError("Invalid purchase port")
        if "market" in event:
            market = event["market"]
            if (
                event["kind"] != "trade"
                or not isinstance(market, Mapping)
                or set(market) - {*market_law.FLAGS, "effect", "supplier"}
                or any(type(market[k]) is not bool for k in market_law.FLAGS if k in market)
                or ("effect" in market and market["effect"] not in market_law.EFFECTS)
                or (
                    "supplier" in market
                    and (not isinstance(market["supplier"], str) or market.get("effect") != "lawful_black")
                )
            ):
                raise ValueError("Invalid sale evidence")
        keys.add(event["key"])
        if not _text(event["giver"]) or not _reasons(event["reasons"]):
            raise ValueError("Invalid BGS event fields")
        if event["at"] is not None:
            if not isinstance(event["at"], str):
                raise ValueError("Invalid BGS event date")
            try:
                when = parse_timestamp(event["at"])
                if not start <= when < end:
                    raise ValueError("BGS event outside period")
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("Invalid BGS event date") from exc
        assignments = event["assignments"]
        if not isinstance(assignments, list) or not assignments:
            raise ValueError("Missing BGS assignments")
        indexes = set()
        for a in assignments:
            if (
                not isinstance(a, Mapping)
                or set(a) != ASSIGNMENT_FIELDS
                or not _int(a["index"])
                or a["index"] in indexes
            ):
                raise ValueError("Invalid BGS assignment")
            indexes.add(a["index"])
            if not all(_text(a[k]) for k in ("faction_key", "faction_name", "system_name")) or not _reasons(
                a["reasons"]
            ):
                raise ValueError("Invalid BGS attribution")
            if (a["faction_key"] is None) != (a["faction_name"] is None) or (
                a["faction_key"] is not None and canonical_key(a["faction_name"]) != a["faction_key"]
            ):
                raise ValueError("Invalid BGS faction")
            if a["faction_key"]:
                names.setdefault(a["faction_key"], set()).add(a["faction_name"])
            if a["system_address"] is not None and not _int(a["system_address"], 1):
                raise ValueError("Invalid BGS address")
            if a["quantity_state"] not in ("known", "unknown", "none") or (
                not _int(a["amount"]) if a["quantity_state"] == "known" else a["amount"] is not None
            ):
                raise ValueError("Invalid BGS amount")
            if a["direction"] not in (None, "up", "down") or event["kind"] != "mission" and a["direction"] is not None:
                raise ValueError("Invalid BGS direction")
            if a["quantity_state"] == "none" and (
                event["kind"] != "mission" or a["entry_index"] is not None or a["direction"] is not None
            ):
                raise ValueError("Invalid absent BGS quantity")
            for k in ("effect_index", "entry_index"):
                if a[k] is not None and (not _int(a[k]) or event["kind"] != "mission"):
                    raise ValueError("Invalid BGS source index")
    if events != sorted(events, key=lambda e: (e["at"] is None, e["at"] or "", e["key"])):
        raise ValueError("Unordered BGS events")
    expected = [{"key": k, "name": min(v, key=lambda s: (s.casefold(), s))} for k, v in names.items()]
    expected.sort(key=lambda f: (f["name"].casefold(), f["name"], f["key"]))
    if (
        facts["factions"] != expected
        or not isinstance(facts["coverage"], Mapping)
        or set(facts["coverage"]) != set(COVERAGE)
    ):
        raise ValueError("Invalid BGS populations")
    if any(not _int(facts["coverage"][k]) for k in COVERAGE) or facts["coverage"] != coverage(events):
        raise ValueError("Inconsistent BGS coverage")


def subset_systems(snapshot: Mapping[str, Any], addresses: frozenset[int]) -> dict[str, Any]:
    """Restrict received assignments, counting each retained event once."""
    import copy

    validate(snapshot)
    if not isinstance(addresses, frozenset) or any(not _int(value, 1) for value in addresses):
        raise ValueError("Invalid BGS system subset")
    result = copy.deepcopy(dict(snapshot))
    result["report_lang"] = snapshot["report_lang"]
    events = []
    names: dict[str, set[str]] = {}
    for event in result["facts"]["events"]:
        event["assignments"] = [a for a in event["assignments"] if a["system_address"] in addresses]
        if not event["assignments"]:
            continue
        events.append(event)
        for assignment in event["assignments"]:
            if assignment["faction_key"]:
                names.setdefault(assignment["faction_key"], set()).add(assignment["faction_name"])
    factions = [
        {"key": key, "name": min(values, key=lambda value: (value.casefold(), value))} for key, values in names.items()
    ]
    factions.sort(key=lambda faction: (faction["name"].casefold(), faction["name"], faction["key"]))
    if "deliveries" in result["facts"]:
        result["facts"]["deliveries"] = [
            depot for depot in result["facts"]["deliveries"] if depot["address"] in addresses
        ]
    result["facts"].update(events=events, factions=factions, coverage=coverage(events))
    validate(result)
    return result


def _number(n: int, lang: Lang) -> str:
    return bgs_recap._number(n, lang)


def _credits(n: int, lang: Lang) -> str:
    return lang.tr(N_("{0} cr")).format(_number(n, lang))


def _select(
    snapshot: Mapping[str, Any], faction_key: str | None = None, row_key: str | None = None, unattributed: bool = False
) -> list[tuple[Mapping[str, Any], list[Mapping[str, Any]]]]:
    validate(snapshot)
    keys = {f["key"] for f in snapshot["facts"]["factions"]}
    if faction_key is not None and (not isinstance(faction_key, str) or faction_key not in keys):
        raise ValueError("Unknown BGS faction selection")
    if type(unattributed) is not bool or unattributed and (faction_key is not None or row_key is not None):
        raise ValueError("Invalid BGS detail scope")
    pair = None
    if row_key is not None:
        if not isinstance(row_key, str):
            raise ValueError("Invalid BGS row selection")
        try:
            pair = json.loads(row_key)
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid BGS row selection") from exc
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or not isinstance(pair[0], str)
            or pair[0] not in keys
            or faction_key not in (None, pair[0])
            or pair[1] is not None
            and not _int(pair[1], 1)
        ):
            raise ValueError("Unknown BGS row selection")
        if row_key != _row_key(*pair):
            raise ValueError("Invalid BGS row identity")
    selected = []
    for event in snapshot["facts"]["events"]:
        items = [
            a
            for a in event["assignments"]
            if (a["faction_key"] is None if unattributed else a["faction_key"] is not None)
            and (faction_key is None or a["faction_key"] == faction_key)
            and (pair is None or [a["faction_key"], a["system_address"]] == pair)
        ]
        if items:
            selected.append((event, items))
    if pair is not None and not selected:
        raise ValueError("Unknown BGS row selection")
    return selected


def _row_key(key: str, address: int | None) -> str:
    return json.dumps([key, address], ensure_ascii=False, separators=(",", ":"))


def overview(snapshot: Mapping[str, Any], *, lang: Lang) -> list[str]:
    validate(snapshot)
    facts = snapshot["facts"]
    if not facts["events"]:
        return [lang.tr(EMPTY)]
    c = facts["coverage"]
    lines = [
        lang.tr(N_("Factions nommées : {0}")).format(_number(len(facts["factions"]), lang)),
        lang.tr(N_("Actions relevées attribuables aux factions : {0}")).format(
            _number(c["attributed_event_count"], lang)
        ),
    ]
    if c["unattributed_event_count"]:
        lines.append(
            lang.tr(N_("Actions avec des éléments non attribués : {0}")).format(
                _number(c["unattributed_event_count"], lang)
            )
        )
    if c["incomplete_event_count"] or c["unlocated_event_count"]:
        lines.append(lang.tr(N_("Des données sont inconnues ou incomplètes ; leur détail est disponible.")))
    return lines


def action_count(
    snapshot: Mapping[str, Any],
    *,
    faction_key: str | None = None,
    row_key: str | None = None,
    unattributed: bool = False,
) -> int:
    return len(_select(snapshot, faction_key, row_key, unattributed))


def faction_options(snapshot: Mapping[str, Any], *, lang: Lang) -> list[dict[str, Any]]:
    validate(snapshot)
    counts: dict[str, int] = {}
    for event in snapshot["facts"]["events"]:
        for key in {a["faction_key"] for a in event["assignments"] if a["faction_key"]}:
            counts[key] = counts.get(key, 0) + 1
    return [{**f, "action_count": counts[f["key"]]} for f in snapshot["facts"]["factions"]]


def _summaries(selected: list[tuple[Mapping[str, Any], list[Mapping[str, Any]]]], lang: Lang) -> list[str]:
    if not selected:
        return [lang.tr(EMPTY), "", ""]
    count = sum(e["kind"] == "mission" for e, _ in selected)
    missions = [lang.tr(bgs_recap.MISSION_COUNT).format(_number(count, lang))]
    for direction, label, sign in (
        ("up", bgs_recap.UP_COUNT, "+"),
        ("down", bgs_recap.DOWN_COUNT, "−"),
        (None, bgs_missions.UNDIRECTED, ""),
    ):
        entries = [
            a
            for e, items in selected
            if e["kind"] == "mission"
            for a in items
            if a["direction"] == direction and a["quantity_state"] != "none"
        ]
        known = sum(a["amount"] for a in entries if a["quantity_state"] == "known")
        missing = sum(a["quantity_state"] == "unknown" for a in entries)
        if entries:
            line = lang.tr(label).format(sign + _number(known, lang))
            if missing:
                line += " · " + lang.tr(N_("Montants inconnus : {0}")).format(_number(missing, lang))
            missions.append(line)
    credits, others = [], []
    for kind in KINDS[1:]:
        entries = [a for e, items in selected if e["kind"] == kind for a in items]
        if not entries:
            continue
        amount = sum(a["amount"] for a in entries if a["quantity_state"] == "known")
        missing = sum(a["quantity_state"] == "unknown" for a in entries)
        value = _credits(amount, lang) if kind in CREDIT_KINDS else _number(amount, lang)
        if kind in {"purchase", "bond"} and missing == len(entries):
            value = lang.tr(UNKNOWN)
        text = lang.tr(N_("{0} : {1}")).format(lang.tr(LABELS[kind]), value)
        if kind == "bond":
            awards = sum(e["kind"] == kind for e, _items in selected)
            text = lang.tr(N_("Obligations de combat obtenues ({0}) : {1}")).format(_number(awards, lang), value)
        if missing:
            text += " · " + lang.tr(N_("Montants inconnus : {0}")).format(_number(missing, lang))
        (credits if kind in CREDIT_KINDS else others).append(text)
    return ["\n".join(missions) if count else "", "\n".join(credits), "\n".join(others)]


DELIVERY_LABEL = N_("Livraisons aux chantiers")


def delivery_lines(depots: list[dict[str, Any]], lang: Lang) -> list[tuple[str, str]]:
    result = []
    for depot in depots:
        station = depot["station"] or (
            lang.tr(N_("Chantier {0}")).format(depot["market"]) if depot["market"] else lang.tr(N_("Chantier inconnu"))
        )
        place = " · ".join(filter(None, (depot["system"], station)))
        quantities = ", ".join(
            f"{terms.term('commodity', key, lang.code)} · {lang.num(n)} t" for key, n in depot["cargo"].items()
        )
        result.append((place, quantities))
    return sorted(result)


def summary_lines(snapshot: Mapping[str, Any], *, lang: Lang, faction_key: str | None = None) -> list[str]:
    selected = _select(snapshot, faction_key)
    if not selected and snapshot["facts"].get("deliveries") and not snapshot["facts"]["events"]:
        return ["", "", ""]
    if not selected and snapshot["facts"]["events"]:
        return [lang.tr(EMPTY_ATTRIBUTABLE), "", ""]
    return _summaries(selected, lang)


def rows(snapshot: Mapping[str, Any], *, lang: Lang, faction_key: str | None = None) -> list[dict[str, Any]]:
    selected = _select(snapshot, faction_key)
    buckets: dict[tuple[str, int | None], list[tuple[Mapping[str, Any], list[Mapping[str, Any]]]]] = {}
    names = {f["key"]: f["name"] for f in snapshot["facts"]["factions"]}
    for event, items in selected:
        pairs = {(a["faction_key"], a["system_address"]) for a in items}
        for pair in pairs:
            buckets.setdefault(pair, []).append(
                (event, [a for a in items if (a["faction_key"], a["system_address"]) == pair])
            )
    result = []
    for (key, address), found in buckets.items():
        candidates = {a["system_name"] for _, items in found for a in items if a["system_name"]}
        name = (
            lang.tr(UNLOCATED)
            if address is None
            else min(candidates, key=lambda s: (s.casefold(), s))
            if candidates
            else str(address)
        )
        texts = [names[key], name, *_summaries(found, lang)]

        def amounts(kind: str, entries_by_event: list = found) -> tuple[int, int]:
            entries = [a for e, items in entries_by_event if e["kind"] == kind for a in items]
            return sum(a["amount"] for a in entries if a["quantity_state"] == "known"), sum(
                a["quantity_state"] == "unknown" for a in entries
            )

        mission_count = sum(e["kind"] == "mission" for e, _ in found)
        sort_keys = [
            names[key].casefold(),
            name.casefold(),
            (mission_count, *amounts("mission")),
            tuple(x for kind in CREDIT_KINDS for x in amounts(kind)),
            tuple(x for kind in ("failed", "power_kills", "faction_kills") for x in amounts(kind)),
        ]
        result.append(
            {
                "key": _row_key(key, address),
                "faction_key": key,
                "faction_name": names[key],
                "address": address,
                "name": name,
                "action_count": len(found),
                "event_keys": sorted(e["key"] for e, _ in found),
                "cells": [
                    [text, sort_key, lang.tr(help_)]
                    for text, sort_key, help_ in zip(texts, sort_keys, COLUMN_HELP, strict=True)
                ],
            }
        )
    return sorted(result, key=lambda r: (r["faction_name"].casefold(), r["name"].casefold(), r["key"]))


def _place(assignment: Mapping[str, Any], lang: Lang) -> str:
    return assignment["system_name"] or (
        str(assignment["system_address"]) if assignment["system_address"] is not None else lang.tr(UNLOCATED)
    )


def detail_rows(
    snapshot: Mapping[str, Any],
    *,
    lang: Lang,
    faction_key: str | None = None,
    row_key: str | None = None,
    unattributed: bool = False,
) -> list[dict[str, Any]]:
    result = []
    for event, items in _select(snapshot, faction_key, row_key, unattributed):
        details = []
        for a in items:
            value = _number(a["amount"], lang) if a["quantity_state"] == "known" else lang.tr(UNKNOWN)
            if event["kind"] == "mission":
                value = (
                    lang.tr(bgs_missions.DIRECTIONS[a["direction"]])
                    + " · "
                    + lang.tr(N_("Crans relevés : {0}")).format(value)
                )
            elif event["kind"] in CREDIT_KINDS and a["amount"] is not None:
                value = _credits(a["amount"], lang)
            details.append((a["faction_name"] or lang.tr(UNKNOWN)) + " · " + _place(a, lang) + " · " + value)
            details.extend(lang.tr(REASONS[r]) for r in a["reasons"])
        if event["giver"]:
            details.append(lang.tr(bgs_missions.REPORT_GIVER).format(event["giver"]))
        if "port" in event:
            details.append(event["port"])
        if event.get("opponent"):
            details.append(lang.tr(N_("Faction adverse : {0}")).format(event["opponent"]))
        details.extend(market_law.description(event.get("market", {}), lang))
        details.extend(lang.tr(REASONS[r]) for r in event["reasons"])
        moment = parse_timestamp(event["at"]).astimezone() if event["at"] else None
        texts = [
            lang.date(moment) + f" {moment:%H:%M}" if moment else lang.tr(bgs_missions.UNKNOWN_DATE),
            lang.tr(LABELS[event["kind"]]),
            "\n".join(sorted({a["faction_name"] or lang.tr(UNKNOWN) for a in items})),
            "\n".join(sorted({_place(a, lang) for a in items})),
            "\n".join(details),
        ]
        result.append(
            {
                "key": "event:" + str(event["key"]),
                "event_key": event["key"],
                "cells": [
                    [text, event["at"] or "" if index == 0 else text.casefold(), lang.tr(help_)]
                    for index, (text, help_) in enumerate(zip(texts, DETAIL_COLUMN_HELP, strict=True))
                ],
            }
        )
    return result


def report(
    snapshot: Mapping[str, Any],
    *,
    lang: Lang,
    faction_key: str | None = None,
    per_group: int = 6,
    kind: str = "activity",
    scope_label: str = "",
) -> dict[str, Any]:
    from emerit import share

    if kind not in ("activity", "activity_bgs"):
        raise ValueError("Invalid personal BGS destination")

    selected = _select(snapshot, faction_key)
    if type(per_group) is not int or per_group < 1:
        raise ValueError("Invalid BGS report detail limit")
    if lang.code != snapshot["report_lang"].code:
        raise ValueError("BGS report language mismatch")
    facts = snapshot["facts"]
    title = "📋 " + share.recap_heading(snapshot["signature"], lang) + " · " + lang.tr(bgs_recap.REPORT_LABEL)
    scope = (
        lang.tr(N_("Toutes les factions avec des actions relevées"))
        if faction_key is None
        else next(f["name"] for f in facts["factions"] if f["key"] == faction_key)
    )
    if not isinstance(scope_label, str):
        raise ValueError("Invalid BGS report scope label")
    lines = [
        *([scope_label] if scope_label else []),
        scope,
        lang.tr(bgs_missions.REPORT_DATES).format(
            share._stamp(parse_timestamp(facts["start"]), "f"), share._stamp(parse_timestamp(facts["end"]), "f")
        ),
        lang.tr(N_("Actions relevées attribuables aux factions : {0}")).format(_number(len(selected), lang)),
    ]
    if faction_key is None and facts["coverage"]["unattributed_event_count"]:
        lines.append(
            lang.tr(N_("Actions avec des éléments non attribués : {0}")).format(
                _number(facts["coverage"]["unattributed_event_count"], lang)
            )
        )
    lines.extend(
        [
            *[x for x in summary_lines(snapshot, lang=lang, faction_key=faction_key) if x],
            lang.tr(NONADDITIVE),
            lang.tr(LIMITS),
        ]
    )
    embeds = [
        {
            "title": share._clip(title, 220),
            "description": share._clip("\n".join(lines), 3500),
            "color": share.KIND_COLORS["activity"],
        }
    ]
    records = rows(snapshot, lang=lang, faction_key=faction_key)
    fields = [
        {
            "name": share._clip(r["faction_name"] + " · " + r["name"], share.LIMITS["name"]),
            "value": share._clip("\n".join(c[0] for c in r["cells"][2:]) or "−", share.LIMITS["value"]),
            "inline": False,
        }
        for r in records
    ]
    groups = [(lang.tr(N_("Faction et système ({0})")).format(_number(len(records), lang)), fields)]
    if faction_key is None:
        deliveries = delivery_lines(facts.get("deliveries", []), lang)
        if deliveries:
            groups.append(
                (
                    lang.tr(DELIVERY_LABEL),
                    [
                        {
                            "name": share._clip(place, share.LIMITS["name"]),
                            "value": share._clip(quantities, share.LIMITS["value"]),
                            "inline": False,
                        }
                        for place, quantities in deliveries
                    ],
                )
            )
        unassigned = detail_rows(snapshot, lang=lang, unattributed=True)
        details = [
            {
                "name": share._clip(r["cells"][1][0] + " · " + r["cells"][0][0], share.LIMITS["name"]),
                "value": share._clip(r["cells"][4][0], share.LIMITS["value"]),
                "inline": False,
            }
            for r in unassigned
        ]
        groups.append(
            (
                lang.tr(N_("Actions avec des éléments non attribués : {0}")).format(_number(len(unassigned), lang)),
                details,
            )
        )
    kept = [fields[: max(1, min(per_group, 8))] for _, fields in groups]
    while True:
        candidate = list(embeds)
        for (label, fields), shown in zip(groups, kept, strict=True):
            if not fields:
                continue
            detail = {"title": label, "color": share.KIND_COLORS["activity"]}
            if shown:
                detail["fields"] = list(shown)
            omitted = len(fields) - len(shown)
            if omitted:
                detail["description"] = lang.tr(N_("Lignes supplémentaires dans Emerit : {0}")).format(
                    _number(omitted, lang)
                )
            candidate.append(detail)
        share._footer(candidate[-1], snapshot["computed_at"], lang.tr(bgs_missions.REPORT_DETAIL_NOTE))
        if share._size({"embeds": candidate}) <= share.LIMITS["total"] or not any(kept):
            break
        max(kept, key=len).pop()
    return share._payload(kind, candidate, lang=lang)
