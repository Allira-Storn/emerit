# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Private Law & Disorder observations from the player's journals."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from itertools import groupby
from typing import Any

from emerit.i18n import N_, Lang
from emerit.storage import repo

CRIME = {
    "PP2_Fines": N_("Amendes de puissance"),
    "PP2_Total_Fines": N_("Montant cumulé des amendes de puissance (Cr)"),
    "PP2_Bounties_Received": N_("Primes de puissance reçues"),
    "PP2_Total_Bounties": N_("Montant cumulé des primes de puissance (Cr)"),
    "PP2_Highest_Bounty": N_("Plus forte prime de puissance (Cr)"),
    "pfb_received": N_("Primes de la Fédération des pilotes reçues"),
    "pfb_total": N_("Montant cumulé des primes de la Fédération des pilotes (Cr)"),
    "pfb_highest": N_("Plus forte prime de la Fédération des pilotes (Cr)"),
    "Total_Cleared_Unclaimed_Bounties": N_("Primes non réclamées effacées"),
    "Total_Cleared_Unclaimed_Crimes": N_("Infractions non réclamées effacées"),
    "Payoff_shipscan_Count": N_("Règlements lors d’un contrôle"),
    "Payoff_shipscan_Total": N_("Montant réglé lors des contrôles (Cr)"),
    "Payoff_contact_Count": N_("Règlements à un contact"),
    "Payoff_contact_Total": N_("Montant réglé à un contact (Cr)"),
    "Payoff_underworld_Count": N_("Règlements auprès du blanchisseur"),
    "Payoff_underworld_Total": N_("Montant réglé auprès du blanchisseur (Cr)"),
    "Piracy_Demands_Total": N_("Demandes de cargaison"),
    "Piracy_Demands_Trustworthy": N_("Demandes de piraterie classées « Trustworthy » par le journal"),
    "Notoriety": N_("Ancienne notoriété du commandant"),
}
SMUGGLING = {
    "Black_Markets_Traded_With": N_("Marchés noirs fréquentés"),
    "Resources_Smuggled": N_("Ancien total de contrebande"),
    "stolenGoods_Qty": N_("Quantité de marchandises volées"),
    "illegalGoods_Qty": N_("Quantité de marchandises interdites"),
}
SECTIONS = {"Crime": CRIME, "Smuggling": SMUGGLING}
LEVELS = {"PP2_Highest_Bounty", "pfb_highest", "Notoriety"}
EVENTS = ("CommitCrime", "CrimeConfirm", "CrimeBountyPayoff", "Surrender")
EVENT_LABELS = {
    "CommitCrime": N_("Infraction relevée"),
    "CrimeConfirm": N_("Sanction confirmée"),
    "CrimeBountyPayoff": N_("Sanction réglée"),
    "Surrender": N_("Reddition"),
}
AUTHORITY = {"Faction": N_("Faction"), "Power": N_("Puissance")}


def statistics(data: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """Whitelist fields before any persistence, including during automatic backfill."""
    selected = {}
    for section, keys in SECTIONS.items():
        fields = data.get(section)
        if isinstance(fields, dict):
            values = {k: v for k, v in fields.items() if k in keys and type(v) is int and v >= 0}
            if values:
                selected[section] = values
    return selected


def authorities(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    result = []
    entries = event.get("Jurisdictions")
    if isinstance(entries, list):
        for item in entries:
            if not isinstance(item, dict) or item.get("Type") not in ("Power", "Faction"):
                continue
            name = item.get("Name")
            if not isinstance(name, str) or not name.strip():
                continue
            row = {"Type": item["Type"], "Name": name}
            for field in ("Fine", "Bounty", "ConfirmedFine", "ConfirmedBounty", "CrimeTier"):
                value = item.get(field)
                if type(value) is int and value >= 0 and (field != "CrimeTier" or value <= 5):
                    row[field] = value
            if type(item.get("Confirmed")) is bool:
                row["Confirmed"] = item["Confirmed"]
            result.append(row)
    return result


def faction_issuers(event: Mapping[str, Any]) -> list[str]:
    if "Jurisdictions" in event:
        return list(
            dict.fromkeys(
                r["Name"]
                for r in authorities(event)
                if r["Type"] == "Faction" and r["Name"].casefold() != "$faction_pilotsfederation;"
            )
        )
    legacy = event.get("Faction")
    return [legacy] if isinstance(legacy, str) and legacy.strip() else []


def _dated_object(at: str, payload: str) -> dict[str, Any]:
    try:
        if datetime.fromisoformat(at).tzinfo is None:
            return {}
        value = json.loads(payload)
    except (ValueError, TypeError, OverflowError):
        return {}
    return value if isinstance(value, dict) else {}


def private_recap(conn: sqlite3.Connection, start: str, end: str) -> dict[str, Any]:
    """Only snapshots of the active owner; an unidentified commander cannot inherit another's history."""
    owner = repo.active_journal_scope(conn)
    if not owner:
        return {}
    params = (owner, start, end)
    snapshots = conn.execute(
        "SELECT timestamp,payload FROM journal_events WHERE event='Statistics' AND commander_scope=?"
        " AND timestamp>=? AND timestamp<? ORDER BY timestamp,file_id,line_no",
        params,
    )
    fields: dict[str, dict[str, Any]] = {}
    previous: dict[str, int] = {}
    for at, batch in groupby(snapshots, key=lambda row: row[0]):
        seen: dict[str, set[int]] = {}
        for _, payload in batch:
            for group in statistics(_dated_object(at, payload)).values():
                for key, value in group.items():
                    seen.setdefault(key, set()).add(value)
        current = {key: next(iter(values)) for key, values in seen.items() if len(values) == 1}
        for key in seen.keys() - current.keys():
            fields.pop(key, None)
        for key, value in current.items():
            if key not in previous or value < previous[key] or key in LEVELS:
                fields[key] = {"from": at, "base": value}
            fields[key].update(at=at, value=value)
        previous = current
    recent = list(
        conn.execute(
            "SELECT event,timestamp,payload FROM journal_events WHERE event IN"
            " ('CommitCrime','CrimeConfirm','CrimeBountyPayoff','Surrender')"
            " AND commander_scope=? AND timestamp>=? AND timestamp<? ORDER BY timestamp"
            " DESC,file_id DESC,line_no DESC LIMIT 41",
            params,
        )
    )
    facts = []
    for kind, at, payload in recent[:40]:
        event = _dated_object(at, payload)
        if not event:
            continue
        issuers = authorities(event)
        if not issuers and "Jurisdictions" not in event:
            issuers = [{"Type": "Faction", "Name": name} for name in faction_issuers(event)]
        facts.append(
            {
                "kind": kind,
                "at": at,
                "authorities": issuers,
                "global": event.get("WasGlobalPayoff"),
                "max_tier": event.get("MaxTierPaidOff"),
            }
        )
    return {"fields": fields, "events": facts, "more": len(recent) > 40} if fields or facts else {}


def describe(recap: Mapping[str, Any], lang: Lang) -> str:
    def date(at: str) -> str:
        return lang.date_time(datetime.fromisoformat(at).astimezone(), year=True, seconds=True)

    lines = [lang.tr("Notoriété actuelle du vaisseau et niveau actuel par juridiction inconnus.")]
    for fact in recap.get("events", []):
        lines.append(f"{date(fact['at'])} · {lang.tr(EVENT_LABELS[fact['kind']])}")
        if fact.get("global") == 1:
            lines.append(lang.tr("Règlement global"))
        if fact.get("max_tier") is not None:
            lines.append(lang.tr("Degré maximal réglé {0}").format(fact["max_tier"]))
        for item in fact["authorities"]:
            name = item["Name"]
            if name.casefold() == "$faction_pilotsfederation;":
                authority = lang.tr("Fédération des pilotes")
            else:
                authority = f"{lang.tr(AUTHORITY[item['Type']])} · {name}"
            values = []
            for key, label in (
                ("ConfirmedFine", N_("Amende confirmée")),
                ("ConfirmedBounty", N_("Prime confirmée")),
                ("Fine", N_("Amende")),
                ("Bounty", N_("Prime")),
            ):
                if item.get(key):
                    values.append(f"{lang.tr(label)} {lang.credits(item[key])}")
            if fact["kind"] == "CrimeBountyPayoff" and "CrimeTier" in item:
                values.append(lang.tr("Degré réglé {0}").format(item["CrimeTier"]))
            if fact["kind"] == "CommitCrime" and "Confirmed" in item:
                values.append(lang.tr("Confirmée") if item["Confirmed"] else lang.tr("Non confirmée"))
            lines.append("  " + " · ".join([authority, *values]))
    if recap.get("more"):
        lines.append(lang.tr("Les 40 événements les plus récents de la période sont affichés."))
    for labels in SECTIONS.values():
        for key, label in labels.items():
            field = recap.get("fields", {}).get(key)
            if field is None:
                continue
            line = f"{lang.tr(label)} · {lang.num(field['value'])} · {date(field['at'])}"
            if key not in LEVELS and field["from"] < field["at"]:
                line += " · " + lang.tr("variation depuis {0} : +{1}").format(
                    date(field["from"]), lang.num(field["value"] - field["base"])
                )
            lines.append(line)
    return "\n".join(lines)
