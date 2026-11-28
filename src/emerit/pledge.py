# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Dated evidence of the commander's allegiance, independent of the power controlling a system."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from emerit.powerplay import canonical_power, iso_utc, parse_timestamp
from emerit.rules import FocusRules

EVENTS = ("LoadGame", "Powerplay", "PowerplayJoin", "PowerplayDefect", "PowerplayLeave", "PowerplayMerits")


class MeritAccounts:
    """Track independent merit counters across pledges, including late repeats from the previous power."""

    def __init__(self) -> None:
        self.current = 0
        self.power: str | None = None
        self.owners: dict[str, int] = {}

    def observe(self, event: str, payload: Mapping[str, Any]) -> int:
        """Return the counter to which this snapshot or payment belongs."""
        if event == "LoadGame":
            return self.current
        if event in ("PowerplayLeave", "PowerplayDefect") and self.power is None:
            departed = payload.get("Power" if event == "PowerplayLeave" else "FromPower")
            if isinstance(departed, str) and (old := canonical_power(departed.strip())):
                self.owners.setdefault(old, self.current)
        name = affiliation(event, payload)
        if name is None:
            return self.current
        if event == "PowerplayMerits" and name in self.owners:
            return self.owners[name]
        if name != self.power:
            if self.power is not None or event in ("PowerplayJoin", "PowerplayLeave", "PowerplayDefect"):
                self.current += 1
            self.power = name
            if name:
                self.owners[name] = self.current
        return self.current


def affiliation(event: str, payload: Mapping[str, Any]) -> str | None:
    """Return the reported allegiance, an explicit reset, or None for an inconclusive line."""
    if event in ("LoadGame", "PowerplayLeave"):
        return ""
    value = payload.get("ToPower" if event == "PowerplayDefect" else "Power")
    return canonical_power(value.strip()) if isinstance(value, str) and value.strip() else None


def merit_lines(conn: sqlite3.Connection, begin: str, end: str) -> tuple[dict[int, int], dict[int, tuple[int, ...]]]:
    """Admit real merit changes and their breakdown from the last counter snapshot before the period."""
    from emerit import trials

    anchor = conn.execute(
        "SELECT MAX(timestamp) FROM journal_events WHERE event = 'Powerplay' AND timestamp < ?", (begin,)
    ).fetchone()[0]
    marks = ", ".join("?" for _ in EVENTS)
    query = (
        f"SELECT event_id, event, timestamp, payload FROM journal_events WHERE event IN ({marks})"
        " AND timestamp >= ? AND timestamp < ? ORDER BY timestamp, event_id"
    )
    rows = conn.execute(query, (*EVENTS, anchor or "", end)).fetchall()
    accounts = trials.counter_rows(rows)
    if anchor and len(accounts) > 1:
        # A previous power's late payment can still repeat its old total after the new power's snapshot.
        previous = conn.execute(query, (*EVENTS, "", anchor)).fetchall()
        if previous:
            accounts = trials.counter_rows([*previous, *rows])
    real, parts = {}, {}
    for history in accounts:
        earned, breakdown = history.earnings()
        real.update(earned)
        parts.update(breakdown)
    return real, parts


def _reported(row: sqlite3.Row) -> str | None:
    try:
        payload = json.loads(row["payload"])
    except (TypeError, ValueError):
        return None
    return affiliation(row["event"], payload) if isinstance(payload, dict) else None


def before(
    conn: sqlite3.Connection, begin: str, admitted: dict[int, int] | None = None, *, through_id: int = 0
) -> str | None:
    """Return the last dated allegiance before the boundary, keeping native order within a second."""
    # The compound index for each event supplies descending rows without sorting all past merit events.
    history = " UNION ALL ".join(
        "SELECT event, payload, timestamp, event_id FROM journal_events"
        " WHERE event = ? AND (timestamp, event_id) < (?, ?)"
        for _ in EVENTS
    )
    params = tuple(value for event in EVENTS for value in (event, begin, through_id))
    admitted = {} if admitted is None else admitted
    for row in conn.execute(history + " ORDER BY timestamp DESC, event_id DESC", params):
        power = _reported(row)
        if power is None:
            continue
        if row["event"] == "PowerplayMerits":
            event_id = int(row["event_id"])
            if event_id not in admitted:
                end = iso_utc(parse_timestamp(begin) + timedelta(seconds=1)) if through_id else begin
                admitted.update(merit_lines(conn, row["timestamp"], end)[0])
            if admitted.get(event_id, 0) <= 0:
                continue
        return power
    return None


def payment_power(conn: sqlite3.Connection, row: sqlite3.Row, fallback: str | None) -> str | None:
    """Resolve an admitted payment from its native line and the preceding journal context."""
    if row["reward_id"] is None:
        return fallback  # older derived records can lack the link to their payment
    try:
        payload = json.loads(row["reward_payload"])
    except (TypeError, ValueError):
        payload = {}
    power = affiliation("PowerplayMerits", payload) if isinstance(payload, dict) else None
    if power:
        return power
    return before(conn, str(row["reward_at"]), through_id=int(row["reward_id"])) or ""


def noted_power(conn: sqlite3.Connection, rules: FocusRules, day: str, observed_at: str) -> str | None:
    """Recover the owner of a legacy note when the journal identifies it. A mixed retrospective day is ambiguous."""
    try:
        start = rules.day_start(day)
        moment = parse_timestamp(observed_at)
    except (ValueError, TypeError):
        return None
    same_day = rules.day(moment) == day
    if same_day:
        witnessed = before(conn, iso_utc(moment + timedelta(seconds=1)))
        if witnessed is not None:
            return witnessed
    begin, end = iso_utc(start), iso_utc(start + timedelta(days=1))
    marks = ", ".join("?" for _ in EVENTS)
    real, _ = merit_lines(conn, begin, end)
    powers = {before(conn, begin, real)}
    for row in conn.execute(
        f"SELECT event_id, event, payload FROM journal_events WHERE event IN ({marks})"
        " AND timestamp >= ? AND timestamp < ?",
        (*EVENTS, begin, end),
    ):
        if same_day and row["event"] in ("PowerplayJoin", "PowerplayDefect", "PowerplayLeave"):
            # A subsequent change cannot establish the owner at the earlier time of the note.
            return ""
        if row["event"] in ("PowerplayDefect", "PowerplayLeave"):
            try:
                payload = json.loads(row["payload"])
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, Mapping):
                departed = payload.get("FromPower" if row["event"] == "PowerplayDefect" else "Power")
                if isinstance(departed, str) and departed.strip():
                    powers.add(canonical_power(departed.strip()))
        if row["event"] != "PowerplayMerits" or real.get(row["event_id"], 0) > 0:
            powers.add(_reported(row))
    names = {power for power in powers if power}
    return names.pop() if len(names) == 1 else "" if names else None
