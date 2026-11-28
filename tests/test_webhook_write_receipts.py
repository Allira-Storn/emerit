# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
"""Synthetic committed webhook receipts, independent of Qt and real transport."""

from __future__ import annotations

import copy
import json
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from emerit import i18n, net, share, vault
from emerit.app import engine as engine_module
from emerit.app.engine import AppEngine, _WindowWrites
from emerit.storage import db, repo

NOW = datetime(2026, 9, 25, 12, tzinfo=UTC)
KINDS = ("powerplay", "bgs", "activity_powerplay", "activity_bgs", "activity")
HOOKS = {
    kind: f"https://discord.com/api/webhooks/{1000 + index}/Synthetic_Receipt_{kind}"
    for index, kind in enumerate(KINDS)
}
RECEIPT_FIELDS = {"owner", "kind", "request_id", "operation", "status", "state"}
STATE_FIELDS = {"configured", "hint", "error", "language", "language_set", "game_language", "saved", "revision"}


class AnyRevision:
    def __eq__(self, value):
        return type(value) is str and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


@pytest.fixture
def engines(settings, conn, monkeypatch):
    previous = i18n.current()
    i18n.install("fr")
    made = []

    def forbidden(*_args, **_kwargs):
        raise AssertionError("A local webhook receipt must never open transport")

    monkeypatch.setattr(net, "_default_opener", forbidden)

    def make(*, background=False):
        instance = AppEngine(
            replace(settings, jobs_enabled=False),
            clock=lambda: NOW,
            enable_journal=False,
            enable_eddn=False,
            background_writes=background,
        )
        events, requests = [], []
        instance.subscribe(lambda kind, payload: events.append((kind, copy.deepcopy(payload))))
        monkeypatch.setattr(instance, "_request_safely", lambda *args, **kwargs: requests.append((args, kwargs)))
        made.append(instance)
        return instance, events, requests

    try:
        yield make
    finally:
        for instance in made:
            instance.stop()
        i18n.install(previous)


def receipts(events):
    return [payload for kind, payload in events if kind == "webhook_write"]


def state(kind, *, configured=True, language="fr", language_set=False):
    return {
        "configured": configured,
        "hint": f"webhook n° {1000 + KINDS.index(kind)}" if configured else "",
        "error": None,
        "language": language,
        "language_set": language_set,
        "game_language": None,
        "saved": configured,
        "revision": AnyRevision() if configured else "",
    }


def expected(instance, kind, request_id, *, operation="save", status="committed", received_state=None):
    return {
        "owner": id(instance),
        "kind": kind,
        "request_id": request_id,
        "operation": operation,
        "status": status,
        "state": received_state,
    }


@contextmanager
def held_writer(instance):
    entered, release = threading.Event(), threading.Event()

    def hold(_conn):
        entered.set()
        assert release.wait(5), "Synthetic writer barrier timed out"

    handle = instance._writes.submit("synthetic barrier", hold)
    try:
        assert entered.wait(5)
        yield handle
    finally:
        release.set()
        assert handle.done.wait(5)
        assert instance.flush_writes(5)


@pytest.mark.parametrize("kind", KINDS)
def test_synchronous_receipt_has_six_safe_fields_and_preserves_legacy_result(engines, conn, kind):
    instance, events, requests = engines()
    result = instance.set_webhook_received(kind, HOOKS[kind], request_id=17)
    assert result == expected(instance, kind, 17, received_state=state(kind))
    assert set(result) == RECEIPT_FIELDS and set(result["state"]) == STATE_FIELDS
    assert receipts(events) == [result]
    stored = repo.get_meta(conn, share.WEBHOOK_META_KEYS[kind])
    encoded = json.dumps(receipts(events))
    assert HOOKS[kind] not in encoded and "Synthetic_Receipt" not in encoded and stored not in encoded
    assert requests == []  # Linking does not force a network pass.
    before = len(receipts(events))
    assert instance.set_webhook(kind, HOOKS[kind]) == state(kind)["hint"]
    assert instance.set_webhook(kind, None) == ""
    assert len(receipts(events)) == before


def test_background_save_returns_before_commit_and_never_publishes_a_queued_success(engines, conn):
    instance, events, requests = engines(background=True)
    kind = "activity_bgs"
    with held_writer(instance):
        assert instance.set_webhook_received(kind, HOOKS[kind], request_id=1) is None
        assert receipts(events) == []
        assert repo.get_meta(conn, share.WEBHOOK_META_KEYS[kind]) is None
    assert receipts(events) == [expected(instance, kind, 1, received_state=state(kind))]
    assert instance.webhooks()[kind]["configured"] is True and requests == []


def test_state_is_captured_in_the_write_transaction_but_not_exposed_before_commit(engines, conn, monkeypatch):
    instance, events, _requests = engines(background=True)
    kind = "activity_powerplay"
    captured, release = threading.Event(), threading.Event()
    original = instance._webhook_write_state
    observed = []

    def capture(connection, requested_kind):
        assert connection.in_transaction
        value = original(connection, requested_kind)
        observed.append(value)
        captured.set()
        assert release.wait(5)
        return value

    monkeypatch.setattr(instance, "_webhook_write_state", capture)
    monkeypatch.setattr(instance, "_read", lambda: pytest.fail("Receipt capture must use its own write connection"))
    try:
        assert instance.set_webhook_received(kind, HOOKS[kind], request_id=2) is None
        assert captured.wait(5)
        assert observed == [state(kind)] and receipts(events) == []
        assert repo.get_meta(conn, share.WEBHOOK_META_KEYS[kind]) is None
        release.set()
        assert instance.flush_writes(5)
        assert receipts(events) == [expected(instance, kind, 2, received_state=state(kind))]
    finally:
        release.set()


def test_queued_save_and_clear_keep_their_own_captured_state_language_and_request(engines, conn):
    instance, events, requests = engines(background=True)
    kind = "activity_bgs"
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, share.LANGUAGE_META_KEYS[kind], "en")
    conn.execute("COMMIT")
    generation = instance.recap_generation()
    with held_writer(instance):
        assert instance.set_webhook_received(kind, HOOKS[kind], request_id=4) is None
        assert instance.set_webhook_received(kind, None, request_id=5) is None
        assert receipts(events) == []
    assert receipts(events) == [
        expected(instance, kind, 4, received_state=state(kind, language="en", language_set=True)),
        expected(instance, kind, 5, operation="clear", received_state=state(kind, configured=False)),
    ]
    assert repo.get_meta(conn, share.WEBHOOK_META_KEYS[kind]) is None
    assert repo.get_meta(conn, share.LANGUAGE_META_KEYS[kind]) is None
    assert instance.recap_generation() == generation + 2 and requests == []


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("operation", ["save", "clear"])
def test_failed_write_returns_only_a_safe_failed_outcome_and_rolls_back(
    engines, conn, monkeypatch, background, operation
):
    instance, events, requests = engines(background=background)
    kind = "activity_bgs"
    key, language_key = share.WEBHOOK_META_KEYS[kind], share.LANGUAGE_META_KEYS[kind]
    prior = vault.protect(HOOKS["bgs"])
    conn.execute("BEGIN IMMEDIATE")
    repo.set_meta(conn, key, prior)
    repo.set_meta(conn, language_key, "en")
    conn.execute("COMMIT")
    original_set, original_delete = repo.set_meta, repo.delete_meta
    marker = RuntimeError("Synthetic_Receipt_secret_must_not_leave")

    def refuse(connection, key, value):
        original_set(connection, key, value)
        if key == share.WEBHOOK_META_KEYS[kind]:
            raise marker

    def refuse_clear(connection, key):
        original_delete(connection, key)
        if key == language_key:
            raise marker

    if operation == "save":
        monkeypatch.setattr(repo, "set_meta", refuse)
    else:
        monkeypatch.setattr(repo, "delete_meta", refuse_clear)
    result = instance.set_webhook_received(kind, HOOKS[kind] if operation == "save" else None, request_id=6)
    assert instance.flush_writes(5)
    failure = expected(
        instance,
        kind,
        6,
        operation=operation,
        status="failed",
        received_state=instance.webhooks(include_saved=True)[kind],
    )
    assert receipts(events) == [failure]
    assert result == (None if background else failure)
    assert repo.get_meta(conn, key) == prior and repo.get_meta(conn, language_key) == "en" and requests == []
    assert "Synthetic_Receipt" not in json.dumps(events)
    assert all(
        payload["error"] == "Webhook change could not be stored" for name, payload in events if name == "write_error"
    )


@pytest.mark.parametrize("background", [False, True])
def test_preparation_failure_does_not_echo_the_secret_or_claim_a_commit(engines, monkeypatch, background):
    instance, events, requests = engines(background=background)
    marker = OSError("Synthetic_Receipt_private_protection_error")

    def refuse(_value):
        raise marker

    monkeypatch.setattr(vault, "protect", refuse)
    result = instance.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=7)
    failure = expected(
        instance,
        "activity_bgs",
        7,
        status="failed",
        received_state=instance.webhooks(include_saved=True)["activity_bgs"],
    )
    assert receipts(events) == [failure]
    assert result == (None if background else failure)
    assert "Synthetic_Receipt" not in json.dumps(events) and requests == []
    with pytest.raises(OSError) as refused:
        instance.set_webhook("activity_bgs", HOOKS["activity_bgs"])
    assert refused.value is marker


def test_legacy_synchronous_write_keeps_the_original_exception_object(engines, conn, monkeypatch):
    instance, events, _requests = engines()
    original = repo.set_meta
    marker = RuntimeError("Historical synthetic failure")

    def refuse(connection, key, value):
        original(connection, key, value)
        raise marker

    monkeypatch.setattr(repo, "set_meta", refuse)
    with pytest.raises(RuntimeError) as refused:
        instance.set_webhook("activity", HOOKS["activity"])
    assert refused.value is marker and receipts(events) == []
    assert repo.get_meta(conn, share.WEBHOOK_META_KEYS["activity"]) is None


@pytest.mark.parametrize("kind", ("activity_powerplay", "activity_bgs"))
def test_a_failed_display_snapshot_does_not_deny_a_committed_link(engines, conn, monkeypatch, kind):
    instance, events, requests = engines()

    def unavailable(*_args):
        raise RuntimeError("Synthetic_Receipt_snapshot_error")

    monkeypatch.setattr(instance, "_webhook_write_state", unavailable)
    result = instance.set_webhook_received(kind, HOOKS[kind], request_id=8)
    assert result == expected(instance, kind, 8)
    assert receipts(events) == [result] and requests == []
    assert repo.get_meta(conn, share.WEBHOOK_META_KEYS[kind]) is not None
    assert "Synthetic_Receipt" not in json.dumps(events)


def test_a_committed_unreadable_value_has_unknown_state_instead_of_a_false_unlinked_state(engines, monkeypatch):
    instance, events, _requests = engines()
    monkeypatch.setattr(vault, "unprotect", lambda _value: (_ for _ in ()).throw(ValueError("private error")))
    result = instance.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=9)
    assert result == expected(instance, "activity_bgs", 9)
    assert result["state"] is None and "private error" not in json.dumps(events)


@pytest.mark.parametrize("failed_callback", ["after", "on_ok"])
def test_post_commit_callback_failure_still_produces_the_committed_receipt(engines, conn, monkeypatch, failed_callback):
    instance, events, _requests = engines()

    def refuse():
        raise RuntimeError("Synthetic post-commit callback failure")

    if failed_callback == "after":
        monkeypatch.setattr(instance, "forget_recap", refuse)
    else:
        instance._writes.on_ok = refuse
    result = instance.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=10)
    assert result == expected(instance, "activity_bgs", 10, received_state=state("activity_bgs"))
    assert receipts(events) == [result]
    assert repo.get_meta(conn, share.WEBHOOK_META_KEYS["activity_bgs"]) is not None


def test_receipt_return_and_event_are_detached_and_engine_owners_are_distinct(engines):
    first, first_events, _ = engines()
    second, second_events, _ = engines()

    def mutate(kind, payload):
        if kind == "webhook_write":
            payload["state"]["configured"] = False
            payload["request_id"] = -1

    first.subscribe(mutate)
    result = first.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=11)
    other = second.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=11)
    assert result == expected(first, "activity_bgs", 11, received_state=state("activity_bgs"))
    assert other == expected(second, "activity_bgs", 11, received_state=state("activity_bgs"))
    assert result["owner"] != other["owner"]
    result["state"]["hint"] = "locally changed"
    assert receipts(first_events)[0]["state"] == state("activity_bgs")
    assert receipts(second_events)[0]["state"] == state("activity_bgs")


@pytest.mark.parametrize("request_id", [None, True, False, 0, -1, 1.0, "1"])
def test_request_identity_is_a_strict_positive_native_integer(engines, request_id):
    instance, events, requests = engines()
    with pytest.raises(ValueError, match="Invalid webhook request identity"):
        instance.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=request_id)
    assert receipts(events) == [] and requests == []


def test_synchronous_timeout_stays_pending_until_the_actual_commit(engines, monkeypatch):
    instance, events, _requests = engines()
    monkeypatch.setattr(engine_module, "WINDOW_WRITE_TIMEOUT", 0.01)
    with held_writer(instance):
        assert instance.set_webhook_received("activity_bgs", HOOKS["activity_bgs"], request_id=12) is None
        assert receipts(events) == []
    assert receipts(events) == [expected(instance, "activity_bgs", 12, received_state=state("activity_bgs"))]


@pytest.mark.parametrize("fails", [False, True])
def test_settled_runs_after_existing_callbacks_and_before_done_for_commit_and_rollback(settings, conn, fails):
    order = []
    writer = _WindowWrites(settings.db_path, lambda *_: order.append("error"), lambda: order.append("ok"))

    def write(connection):
        repo.set_meta(connection, "synthetic:receipt", "kept")
        if fails:
            raise RuntimeError("Synthetic rollback")
        return {"safe": "captured"}

    def settled(handle):
        assert not handle.done.is_set()
        assert handle.committed is (not fails)
        assert handle.receipt == (None if fails else {"safe": "captured"})
        reader = db.connect_readonly(settings.db_path)
        try:
            assert repo.get_meta(reader, "synthetic:receipt") == (None if fails else "kept")
        finally:
            reader.close()
        order.append("settled")

    try:
        handle = writer.submit("synthetic", write, lambda: order.append("after"), on_settled=settled)
        assert handle.done.wait(5)
        assert order == (["error", "settled"] if fails else ["ok", "after", "settled"])
    finally:
        writer.stop(5)


def test_a_failed_settled_callback_cannot_strand_done_or_the_next_write(settings, conn, caplog):
    writer = _WindowWrites(settings.db_path, lambda *_: None)
    marker = RuntimeError("Synthetic_Receipt_notification_secret")

    def refuse(_handle):
        raise marker

    try:
        handle = writer.submit("first", lambda c: repo.set_meta(c, "first", "kept"), on_settled=refuse)
        assert handle.done.wait(5)
        assert handle.committed and handle.error is None and handle.settlement_error is marker
        handle.result(1)
        following = writer.submit("second", lambda c: repo.set_meta(c, "second", "kept"))
        assert following.done.wait(5) and following.committed
        assert repo.get_meta(conn, "first") == repo.get_meta(conn, "second") == "kept"
        assert "Synthetic_Receipt_notification_secret" not in caplog.text
    finally:
        writer.stop(5)
