# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Offline daily manual publication against real Recap receipts and synthetic journals."""

from __future__ import annotations

import io
import json
import sqlite3
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, timedelta

import pytest

from emerit import daily_report, net, share, vault
from emerit.app.engine import AppEngine, RecapSuperseded
from emerit.storage import db, repo
from tests.test_contribution import CIBLE, NOW, _prepare
from tests.test_net import FakeResponse
from tests.test_share import HOOK, TOKEN

THREAD = HOOK + "?thread_id=678"
AFTERNOON = NOW.astimezone().replace(hour=15).astimezone(UTC)


class Discord:
    def __init__(self):
        self.calls = []
        self.now = AFTERNOON
        self.status = 200
        self.body = b'{"id":"42"}'
        self.on_request = None

    def __call__(self, request, timeout):
        assert request._emerit_manual_no_redirect
        self.calls.append((request.get_method(), request.full_url, json.loads(request.data)))
        if self.on_request:
            self.on_request()
        if self.status == 0:
            raise TimeoutError(TOKEN)
        if self.status >= 400:
            raise urllib.error.HTTPError(request.full_url, self.status, TOKEN, {}, io.BytesIO(self.body))
        return FakeResponse(self.status, self.body)


@pytest.fixture
def discord(settings, monkeypatch):
    fake = Discord()
    monkeypatch.setattr(net, "_default_opener", fake)
    with closing(_prepare(settings)) as conn, db.write_transaction(conn):
        for kind in share.PERSONAL_KINDS.values():
            repo.set_meta(conn, share.WEBHOOK_META_KEYS[kind], vault.protect(THREAD))
        repo.set_meta(conn, share.SIGNATURE_META_KEY, "Same alias")
        repo.set_strategy_target(conn, "squad", str(CIBLE), "Cible LYR", "2026-09-25T10:00:00Z", system_address=CIBLE)
    return fake


@pytest.fixture
def restart(settings, discord):
    engines = []

    def start():
        engine = AppEngine(
            replace(settings, jobs_enabled=False, http_min_interval_seconds=0),
            enable_journal=False,
            enable_eddn=False,
            clock=lambda: discord.now,
        )
        engines.append(engine)
        return engine

    yield start
    for engine in engines:
        engine.stop()


def preview(engine, period="today", part="bgs", scope="all"):
    document = engine.recap_part_report(period, part, scope)
    plan = engine.recap_publication(document)
    assert plan is not None
    return document, plan


def send(engine, received, *, separate=False):
    doc, plan = received
    return engine.share_send(
        doc["kind"],
        doc["payload"],
        expected_generation=doc["identity"]["generation"],
        expected_route_revision=doc["route_revision"],
        expected_report=plan,
        separate=separate,
    )


def receipts(settings):
    with closing(db.connect_readonly(settings.db_path)) as conn:
        return dict(conn.execute("SELECT key,value FROM meta WHERE key LIKE 'share:daily:%'"))


def test_relaunch_at_22_updates_the_15_hour_bgs_post_and_separate_never_takes_its_place(restart, discord, settings):
    engine = restart()
    first = preview(engine)
    assert first[1].receipt.state == "new" and not receipts(settings)
    assert send(engine, first).message_id == "42"
    engine.stop()
    discord.now += timedelta(hours=7)
    engine = restart()
    second = preview(engine)
    assert second[1].receipt.confirmed == AFTERNOON.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert send(engine, second).message_id == "42"
    saved = receipts(settings)
    discord.body = b'{"id":"93"}'
    week = preview(engine, "7d")
    assert send(engine, week, separate=True).message_id == "93"
    assert receipts(settings) == saved
    engine.set_webhook_language("activity_bgs", "en")
    engine.flush_writes()
    discord.body = b'{"id":"42"}'
    updated = preview(engine, "previous", scope="targets")
    assert updated[0]["report_lang"].code == "en"
    assert send(engine, updated).message_id == "42"
    other = preview(engine, part="powerplay")
    assert other[1].receipt.state == "new"
    discord.body = b'{"id":"43"}'
    send(engine, other)
    assert len(receipts(settings)) == 2
    discord.now += timedelta(hours=2)
    assert discord.now.astimezone().hour == 0
    tomorrow = preview(engine)
    assert tomorrow[1].receipt.state == "new"
    send(engine, tomorrow)
    post = ("POST", THREAD + "&wait=true")
    edit = ("PATCH", HOOK + "/messages/42?thread_id=678")
    assert [call[:2] for call in discord.calls] == [post, edit, post, edit, post, post]
    for (_, _, actual), (document, _) in zip(
        discord.calls, (first, second, week, updated, other, tomorrow), strict=True
    ):
        expected = dict(document["payload"])
        if document is second[0] or document is updated[0]:
            expected.pop("username", None)
            expected.pop("avatar_url", None)
            expected.setdefault("content", "")
        assert actual == expected
    with closing(db.connect_readonly(settings.db_path)) as conn:
        audit = [
            tuple(row)
            for row in conn.execute("SELECT method,path,status,error FROM source_requests ORDER BY request_id")
        ]
    assert [row[0] for row in audit] == ["POST", "PATCH", "POST", "PATCH", "POST", "POST"]
    assert all(row[2:] == (200, None) for row in audit)
    evidence = str(receipts(settings)) + str(audit) + repr(first[1])
    for private in (
        TOKEN,
        "https://",
        "Same alias",
        "Secret",
        "Cible LYR",
        first[1].profile.owner,
        first[1].payload_digest,
    ):
        assert private not in evidence


def test_pending_is_visible_without_an_open_write_transaction_and_competing_previews_are_rejected(
    restart, discord, settings
):
    engine, competing = restart(), restart()
    first, other = preview(engine), preview(competing)
    entered, release = threading.Event(), threading.Event()

    def hold():
        entered.set()
        assert release.wait(10)

    discord.on_request = hold
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(send, engine, first)
        try:
            assert entered.wait(10)
            with closing(db.connect(settings.db_path)) as conn:
                conn.execute("PRAGMA busy_timeout=100")
                with db.write_transaction(conn):
                    assert repo.get_meta(conn, first[1].key)
            assert preview(competing)[1].receipt.state == "pending"
            with pytest.raises(RecapSuperseded):
                send(competing, other)
        finally:
            release.set()
        assert future.result(timeout=10).message_id == "42"
    discord.on_request = None
    with pytest.raises(RecapSuperseded):
        send(competing, other)
    one, two = preview(engine), preview(competing)
    send(engine, one)
    with pytest.raises(RecapSuperseded):
        send(competing, two)
    assert [method for method, *_ in discord.calls] == ["POST", "PATCH"]


def test_unconfirmed_creation_survives_restart_and_copy_as_separate_does_not_clear_it(
    restart, discord, settings, caplog
):
    engine = restart()
    discord.status = 0
    with pytest.raises(share.ManualSendUnconfirmed) as error:
        send(engine, preview(engine))
    assert TOKEN not in str(error.value) + caplog.text
    engine.stop()
    engine = restart()
    blocked = preview(engine)
    assert blocked[1].receipt.state == "pending"
    with pytest.raises(RecapSuperseded):
        send(engine, blocked)
    before = receipts(settings)
    discord.status = 200
    send(engine, blocked, separate=True)
    assert receipts(settings) == before
    assert len(discord.calls) == 2


@pytest.mark.parametrize(
    "status,body",
    [(0, b""), (200, b'{"id":"73"}'), (200, b"{}"), (307, b""), (503, b""), (200, b"x" * (1024 * 1024 + 1))],
    ids=("timeout", "other-id", "missing-id", "redirect", "unavailable", "oversize"),
)
def test_uncertain_edit_only_allows_another_explicit_edit(restart, discord, status, body):
    engine = restart()
    send(engine, preview(engine))
    discord.status, discord.body = status, body
    with pytest.raises(share.ManualSendUnconfirmed):
        send(engine, preview(engine))
    assert len(discord.calls) == 2
    discord.status, discord.body = 200, b'{"id":"42"}'
    later = preview(engine)
    assert later[1].receipt.state == "uncertain" and later[1].receipt.message_id == "42"
    send(engine, later)
    assert [method for method, *_ in discord.calls] == ["POST", "PATCH", "PATCH"]


@pytest.mark.parametrize(
    "status, body", [(404, b'{"code":10015}'), (404, b"bad"), (404, b'{"code":"10008"}'), (429, b""), (400, b"")]
)
def test_refusal_never_implies_deletion(restart, discord, settings, status, body):
    engine = restart()
    discord.status, discord.body = status, body
    with pytest.raises(share.ShareError):
        send(engine, preview(engine))
    assert not receipts(settings)
    discord.status, discord.body = 200, b'{"id":"42"}'
    send(engine, preview(engine))
    saved = receipts(settings)
    discord.status, discord.body = status, body
    with pytest.raises(share.ShareError) as error:
        send(engine, preview(engine))
    assert not isinstance(error.value, share.MessageGone)
    assert receipts(settings) == saved
    assert [method for method, *_ in discord.calls] == ["POST", "POST", "PATCH"]


def test_deleted_message_needs_fresh_preview_and_an_explicit_publish(restart, discord):
    engine = restart()
    send(engine, preview(engine))
    update = preview(engine)
    discord.status, discord.body = 404, b'{"code":10008}'
    with pytest.raises(share.MessageGone):
        send(engine, update)
    with pytest.raises(RecapSuperseded):
        send(engine, update)
    assert len(discord.calls) == 2
    new = preview(engine)
    assert new[1].receipt.state == "gone"
    discord.status, discord.body = 200, b'{"id":"444"}'
    send(engine, new)
    assert preview(engine)[1].receipt.message_id == "444"
    assert [method for method, *_ in discord.calls] == ["POST", "PATCH", "POST"]


@pytest.mark.parametrize(
    "change", ["day", "language", "thread", "address", "profile", "cursor", "content", "generation"]
)
def test_worker_rechecks_the_received_context_even_for_a_shared_alias(restart, discord, settings, change):
    engine = restart()
    send(engine, preview(engine))
    update = preview(engine)
    original = receipts(settings)
    if change == "day":
        discord.now += timedelta(days=1)
    elif change == "generation":
        engine.forget_recap()
    elif change == "content":
        update[0]["payload"]["embeds"][0]["title"] = "different"
    else:
        with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
            if change == "language":
                repo.set_meta(conn, share.LANGUAGE_META_KEYS["activity_bgs"], "en")
            elif change in ("thread", "address"):
                url = THREAD.replace("678", "910") if change == "address" else HOOK + "?thread_id=910"
                repo.set_meta(conn, share.WEBHOOK_META_KEYS["activity_bgs"], vault.protect(url))
            else:
                conn.execute("UPDATE journal_files SET commander_scope=?", ("b" * 64,))
                if change == "profile":
                    conn.execute("UPDATE journal_events SET commander_scope=?", ("b" * 64,))
    for separate in (False, True):
        with pytest.raises(RecapSuperseded):
            send(engine, update, separate=separate)
    assert len(discord.calls) == 1 and receipts(settings) == original
    if change in ("thread", "address", "profile", "cursor"):
        engine.forget_recap(commander_changed=True)
        other = preview(engine)
        assert other[1].receipt.state == ("unknown" if change == "cursor" else "new")
        assert "Same alias" in str(other[0]["payload"])


def test_missing_identity_supports_only_separate_send(restart, discord, settings):
    with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
        conn.execute("UPDATE journal_events SET commander_scope=NULL")
    engine = restart()
    item = preview(engine)
    with pytest.raises(RecapSuperseded):
        send(engine, item)
    assert not discord.calls
    send(engine, item, separate=True)
    assert len(discord.calls) == 1 and not receipts(settings)


def test_revalidate_after_the_transport_wait(restart, discord, monkeypatch):
    engine = restart()
    item = preview(engine)
    monkeypatch.setattr(
        net.HttpClient, "_pace", lambda _client: setattr(discord, "now", discord.now + timedelta(days=1))
    )
    with pytest.raises(RecapSuperseded):
        send(engine, item)
    assert discord.calls == []


def test_corrupt_or_swapped_receipt_cannot_target_another_message(restart, discord, settings):
    engine = restart()
    first = preview(engine)
    send(engine, first)
    second = preview(engine, part="powerplay")
    with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
        repo.set_meta(conn, second[1].key, repo.get_meta(conn, first[1].key))
        repo.set_meta(conn, first[1].key, "not a receipt")
    for part in ("powerplay", "bgs"):
        item = preview(engine, part=part)
        assert item[1].receipt.state == "invalid"
        with pytest.raises(RecapSuperseded):
            send(engine, item)
    assert len(discord.calls) == 1


def test_failed_local_commit_after_success_cannot_trigger_a_second_creation(restart, discord, monkeypatch):
    engine = restart()

    def fail(*_args):
        raise sqlite3.OperationalError("synthetic")

    monkeypatch.setattr(daily_report, "finish", fail)
    with pytest.raises(share.ManualSendUnconfirmed):
        send(engine, preview(engine))
    with pytest.raises(RecapSuperseded):
        send(engine, preview(engine))
    assert len(discord.calls) == 1


@pytest.mark.parametrize("event", ["midnight", "stop", "generation", "receipt"])
@pytest.mark.parametrize("edit", [False, True])
def test_after_reservation_commit_recheck_before_dispatch_and_release_only_our_own(
    restart, discord, settings, monkeypatch, event, edit
):
    engine = restart()
    if edit:
        send(engine, preview(engine))
    update = preview(engine)
    original = receipts(settings)
    write = db.write_transaction
    triggered = False

    @contextmanager
    def after_commit(conn, *args, **kwargs):
        nonlocal triggered
        with write(conn, *args, **kwargs):
            yield
        if not triggered:
            triggered = True
            if event == "midnight":
                discord.now += timedelta(days=1)
            elif event == "stop":
                engine.stop_event.set()
            elif event == "receipt":
                with write(conn):
                    repo.set_meta(conn, update[1].key, "changed")
            else:
                engine.forget_recap()

    monkeypatch.setattr(db, "write_transaction", after_commit)
    with pytest.raises(RecapSuperseded):
        send(engine, update)
    assert triggered and len(discord.calls) == int(edit)
    assert receipts(settings) == ({update[1].key: "changed"} if event == "receipt" else original)


@pytest.mark.parametrize(
    "status,body",
    [
        (200, b'{"id":"13","id":"42"}'),
        (200, b'{"id":"42","id":"42"}'),
        (200, b'{"id":"42","extra":{"n":1,"n":2}}'),
        (404, b'{"code":10015,"code":10008}'),
        (404, b'{"code":10008,"code":10015}'),
    ],
)
@pytest.mark.parametrize("edit", [False, True])
def test_ambiguous_discord_replies_never_authorise_a_new_post(restart, discord, status, body, edit):
    engine = restart()
    if edit:
        send(engine, preview(engine))
    discord.status, discord.body = status, body
    with pytest.raises(share.ManualSendUnconfirmed):
        send(engine, preview(engine))
    receipt = preview(engine)[1].receipt
    assert receipt.state == ("uncertain" if edit else "pending")
    assert receipt.message_id == ("42" if edit else None)
    assert len(discord.calls) == 1 + int(edit)


@pytest.mark.parametrize("separate", [False, True])
def test_another_instance_replacing_the_commander_name_with_an_alias_invalidates_the_preview(
    restart, discord, settings, separate
):
    with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
        repo.delete_meta(conn, share.SIGNATURE_META_KEY)
    engine = restart()
    item = preview(engine)
    assert "CMDR Secret" in str(item[0]["payload"])
    with closing(db.connect(settings.db_path)) as conn, db.write_transaction(conn):
        repo.set_meta(conn, share.SIGNATURE_META_KEY, "New alias")
    with pytest.raises(RecapSuperseded):
        send(engine, item, separate=separate)
    assert not discord.calls and not receipts(settings)


@pytest.mark.parametrize("suffix", [b'{"code":10015}', b"x" * (1024 * 1024 + 64)], ids=("contradictory", "oversize"))
def test_read_the_whole_bounded_error_before_concluding_the_daily_message_is_gone(
    restart, discord, settings, monkeypatch, suffix
):
    engine = restart()
    send(engine, preview(engine))
    update = preview(engine)
    prefix = b'{"code":10008}'
    counts = []

    class Fragments(io.BytesIO):
        def read(self, size=-1):
            data = super().read(min(size, len(prefix)) if not counts else size)
            counts.append(len(data))
            return data

    def fragmented(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, TOKEN, {}, Fragments(prefix + suffix))

    monkeypatch.setattr(net, "_default_opener", fragmented)
    with pytest.raises(share.ShareError) as error:
        send(engine, update)
    assert not isinstance(error.value, share.MessageGone)
    assert sum(counts) == min(len(prefix + suffix), net.MANUAL_WEBHOOK_RESPONSE_LIMIT + 1)
    assert preview(engine)[1].receipt.message_id == "42"


@pytest.mark.parametrize("status", [200, 404])
@pytest.mark.parametrize("framing", ["truncated", "conflict", "duplicate"])
def test_a_complete_json_prefix_is_not_proof_of_a_complete_response(restart, discord, monkeypatch, status, framing):
    from email.message import Message

    engine = restart()
    send(engine, preview(engine))
    update = preview(engine)
    attempts = []

    def interrupted(request, timeout):
        attempts.append(request.get_method())
        body = b'{"code":10008}' if status == 404 else b'{"id":"42"}'
        headers = Message()
        headers["content-length"] = str(len(body) + (framing == "truncated"))
        if framing == "conflict":
            headers["Transfer-Encoding"] = "chunked"
        if framing == "duplicate":
            headers["Content-Length"] = str(len(body) + 1)
        if status == 404:
            raise urllib.error.HTTPError(request.full_url, status, TOKEN, headers, io.BytesIO(body))
        response = FakeResponse(status, body)
        response.headers = headers
        return response

    monkeypatch.setattr(net, "_default_opener", interrupted)
    with pytest.raises(share.ManualSendUnconfirmed):
        send(engine, update)
    assert attempts == ["PATCH"]
    receipt = preview(engine)[1].receipt
    assert receipt.state == "uncertain" and receipt.message_id == "42"
