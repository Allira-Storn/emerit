# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Local receipts for the general Recap preview. No scheduling or network access."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from emerit import contribution, share
from emerit.i18n import N_
from emerit.net import HttpClient, valid_message_id
from emerit.powerplay import iso_utc, parse_timestamp
from emerit.storage import db, repo

_PREFIX = "share:daily:v1:"


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class Profile:
    owner: str | None
    cursor: tuple[Any, ...]
    signature_revision: str


def profile(conn: sqlite3.Connection) -> Profile:
    """Bind the fact pass to committed identity, independently of any displayed signature."""
    scope = repo.active_journal_scope(conn)
    row = conn.execute("SELECT file_id,commander_scope FROM journal_files ORDER BY file_name DESC LIMIT 1").fetchone()
    last = conn.execute(
        "SELECT event_id FROM journal_events WHERE event IN ('LoadGame','NewCommander','ClearSavedGame')"
        " ORDER BY timestamp DESC,file_id DESC,line_no DESC LIMIT 1"
    ).fetchone()
    cursor = (scope, *(row or ()), *(last or ()))
    # A second instance can replace the displayed commander name without advancing our RAM generation.
    signature_revision = digest(repo.get_meta(conn, share.SIGNATURE_META_KEY))
    if not isinstance(scope, str) or not re.fullmatch("[a-f0-9]{64}", scope) or not row or row[1] != scope:
        return Profile(None, cursor, signature_revision)
    return Profile(scope, cursor, signature_revision)


@dataclass(frozen=True, slots=True)
class Receipt:
    state: str
    message_id: str | None = None
    confirmed: str | None = None
    revision: str = ""

    @property
    def allowed(self) -> bool:
        return self.state in {"new", "posted", "gone", "uncertain"}


def _encode(key: str, receipt: Receipt) -> str:
    fields = [receipt.state, receipt.message_id, receipt.confirmed, receipt.revision]
    return json.dumps([*fields, digest([key, *fields])], separators=(",", ":"))


def _read(conn: sqlite3.Connection, key: str) -> Receipt:
    raw = repo.get_meta(conn, key)
    if raw is None:
        return Receipt("new")
    invalid = Receipt("invalid")
    if not isinstance(raw, str) or len(raw) > 512:
        return invalid
    try:
        state, message, confirmed, revision, _checksum = json.loads(raw)
        receipt = Receipt(state, message, confirmed, revision)
        if _encode(key, receipt) != raw or not re.fullmatch("[a-f0-9]{32}", revision):
            return invalid
        if message is None and confirmed is None and state in ("pending", "gone"):
            return receipt
        if state in ("pending", "posted", "uncertain") and valid_message_id(message) and isinstance(confirmed, str):
            if iso_utc(parse_timestamp(confirmed)) == confirmed:
                return receipt
    except (TypeError, ValueError, OverflowError):
        pass
    return invalid


@dataclass(frozen=True, slots=True, repr=False)
class Plan:
    """One displayed choice, valid for one local day and one exact incoming document."""

    engine: int
    generation: int
    snapshot_id: int
    scope: str
    profile: Profile
    day: date
    period: str
    computed: datetime
    kind: str
    route_revision: str
    destination: str
    payload_digest: str
    receipt: Receipt

    @property
    def key(self) -> str:
        if not self.profile.owner:
            raise ValueError("No daily identity")
        return _PREFIX + self.day.isoformat() + ":" + digest([self.profile.owner, self.kind, self.destination])

    def current(self, now: datetime) -> bool:
        return (
            self.day == now.astimezone().date()
            and self.computed <= now
            and contribution.fixed_period_start(self.period, self.computed)
            == contribution.fixed_period_start(self.period, now)
        )


def prepare(
    conn: sqlite3.Connection, engine: int, document: Mapping[str, Any], owner: Profile, url: str, now: datetime
) -> Plan:
    destination = share.webhook_identity(url)
    if not re.fullmatch(r"[1-9][0-9]{0,19}(?:\?thread_id=[1-9][0-9]{0,19})?", destination):
        raise ValueError("Invalid daily destination")
    plan = Plan(
        engine,
        document["identity"]["generation"],
        document["identity"]["snapshot_id"],
        document["scope"],
        owner,
        now.astimezone().date(),
        document["period"],
        parse_timestamp(document["computed_at"]),
        document["kind"],
        document["route_revision"],
        destination,
        digest(document["payload"]),
        Receipt("unknown"),
    )
    if owner.owner is None:
        return plan
    return replace(plan, receipt=_read(conn, plan.key))


class ReceiptNotSaved(share.ManualSendUnconfirmed):
    """Discord confirmed the request but the local reservation could not be completed."""


class Changed(RuntimeError):
    """The preview is no longer authoritative."""


def reserve(conn: sqlite3.Connection, plan: Plan) -> Receipt:
    """Called under BEGIN IMMEDIATE after revalidating the context, before the one HTTP attempt."""
    old = plan.receipt
    if not old.allowed or _read(conn, plan.key) != old:
        raise Changed
    pending = Receipt("pending", old.message_id, old.confirmed, uuid.uuid4().hex)
    # Keep yesterday too, so a response crossing midnight or a small clock rollback remains harmless.
    cutoff = _PREFIX + (plan.day - timedelta(days=1)).isoformat()
    conn.execute("DELETE FROM meta WHERE key >= ? AND key < ?", (_PREFIX, cutoff))
    repo.set_meta(conn, plan.key, _encode(plan.key, pending))
    return pending


def finish(conn: sqlite3.Connection, plan: Plan, pending: Receipt, result: Receipt) -> None:
    """A late completion may only resolve its own reservation. Never touch another day's receipt."""
    with db.write_transaction(conn):
        if _read(conn, plan.key) != pending:
            raise Changed
        if result.state == "new":
            repo.delete_meta(conn, plan.key)
        else:
            repo.set_meta(conn, plan.key, _encode(plan.key, result))


def deliver(
    conn: sqlite3.Connection,
    plan: Plan,
    url: str,
    payload: Mapping[str, Any],
    *,
    separate: bool,
    check: Callable[[], None],
    client: Callable[[Callable[[], None]], HttpClient],
    clock: Callable[[], datetime],
) -> share.ManualSendReceipt:
    """Reserve at the last local boundary. A pending creation survives both crashes and lost replies."""
    pending: Receipt | None = None

    def admit() -> None:
        nonlocal pending
        if separate:
            check()
            return
        with db.write_transaction(conn):
            check()
            pending = reserve(conn, plan)
        # Committing can outlast the day, profile or destination. No request has left yet.
        if _read(conn, plan.key) != pending:
            raise Changed
        try:
            check()
        except BaseException:
            finish(conn, plan, pending, plan.receipt)
            raise

    message_id = None if separate else plan.receipt.message_id
    try:
        confirmed = share.send_manual(client(admit), url, payload, message_id=message_id)
    except share.ManualSendUnconfirmed:
        if pending and message_id:
            finish(conn, plan, pending, replace(pending, state="uncertain"))
        raise
    except share.MessageGone:
        if pending:
            finish(conn, plan, pending, Receipt("gone", revision=pending.revision))
        raise
    except share.ShareError:
        if pending:
            finish(conn, plan, pending, plan.receipt)
        raise
    if not separate:
        try:
            if pending is None:
                raise Changed
            result = Receipt("posted", confirmed.message_id, iso_utc(clock()), pending.revision)
            finish(conn, plan, pending, result)
        except (Changed, sqlite3.Error):
            # Discord accepted the change. Do not invite another publication if the local commit failed.
            raise ReceiptNotSaved(
                N_("Discord a confirmé l’envoi, mais le reçu local manque. Vérifie le salon.")
            ) from None
    return share.ManualSendReceipt("confirmed", confirmed.message_id)
