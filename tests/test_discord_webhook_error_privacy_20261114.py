# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Synthetic webhook failures never disclose their token or raw exception."""

from __future__ import annotations

import json
import threading
import traceback
import urllib.error
from dataclasses import replace
from typing import Any

import pytest

from emerit import share
from emerit.net import Cancelled, HttpClient, HttpError, NotAllowed

TOKEN = "synthetic_secret_token_OnlyForTests"
QUERY_SECRET = "synthetic_query_secret_OnlyForTests"


class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self):
        return b'{"id":"42"}'


class ScriptedFailure:
    def __init__(self, outcomes, cancel=None):
        self.outcomes = list(outcomes)
        self.cancel = cancel
        self.calls = 0

    def __call__(self, request, _timeout):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if outcome == "ok":
            return FakeResponse()
        if self.cancel is not None:
            self.cancel.set()
        raw = f"synthetic failure {TOKEN} {QUERY_SECRET} {request.full_url}"
        if outcome == "http":
            raise urllib.error.HTTPError(request.full_url, 403, raw, {}, None)
        if outcome == "retry":
            raise urllib.error.HTTPError(request.full_url, 503, raw, {}, None)
        raise urllib.error.URLError(raw)


def fake_client(settings, opener, entries, *, cancel=None):
    return HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=opener,
        request_log=entries.append,
        sleep=lambda _delay: None,
        cancel=cancel,
    )


def assert_private(exc: BaseException, entries: list[dict[str, Any]]) -> None:
    text = "".join(traceback.format_exception(exc)) + repr(exc) + json.dumps(entries)
    assert TOKEN.casefold() not in text.casefold() and QUERY_SECRET.casefold() not in text.casefold()
    assert "synthetic failure" not in text
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        assert TOKEN.casefold() not in str(exc).casefold() and QUERY_SECRET.casefold() not in str(exc).casefold()
        assert "synthetic failure" not in str(exc)
        assert exc.__cause__ is None and exc.__context__ is None
        exc = exc.__cause__ or exc.__context__


@pytest.mark.parametrize("host", ["discord.com", "discordapp.com"])
@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("outcome,status", [("http", 403), ("transport", 0)])
def test_webhook_errors_do_not_disclose_raw_exception(settings, host, method, outcome, status):
    entries = []
    opener = ScriptedFailure([outcome])
    client = fake_client(settings, opener, entries)
    suffix = "/messages/42" if method == "PATCH" else ""
    url = f"https://{host}/api/webhooks/123456789012345678/{TOKEN}{suffix}?thread_id={QUERY_SECRET}"
    with pytest.raises(HttpError) as caught:
        client.request(method, url, payload={"content": "synthetic"}, retries=0)
    assert caught.value.status == status and opener.calls == 1
    assert_private(caught.value, entries)
    assert len(entries) == 1 and entries[0]["status"] == (403 if status else None)


@pytest.mark.parametrize("host", ["discord.com", "discordapp.com"])
@pytest.mark.parametrize("method", ["GET", "POST", "PATCH"])
def test_malformed_discord_path_never_exposes_token(settings, host, method):
    entries = []
    opener = ScriptedFailure([])
    client = fake_client(settings, opener, entries)
    url = f"https://{host}/api/webhooks/not-a-number/{TOKEN}?q={QUERY_SECRET}"
    with pytest.raises(NotAllowed) as caught:
        client.request(method, url, payload={})
    assert opener.calls == 0 and entries == []
    assert_private(caught.value, entries)


@pytest.mark.parametrize("outcome", ["http", "transport"])
def test_cancel_during_webhook_backoff_has_no_sensitive_context(settings, outcome):
    event = threading.Event()
    entries = []
    opener = ScriptedFailure([("retry" if outcome == "http" else outcome)], cancel=event)
    client = fake_client(settings, opener, entries, cancel=event)
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}?q={QUERY_SECRET}"
    with pytest.raises(Cancelled) as caught:
        client.request("POST", url, payload={}, retries=1)
    assert opener.calls == 1
    assert_private(caught.value, entries)


def test_retry_then_success_preserves_attempt_order_and_status(settings):
    entries = []
    opener = ScriptedFailure(["retry", "ok"])
    client = fake_client(settings, opener, entries)
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
    assert client.execute_webhook(url, {"content": "synthetic"}) == {"id": "42"}
    assert opener.calls == 2 and [entry["status"] for entry in entries] == [503, 200]
    assert TOKEN not in json.dumps(entries)


@pytest.mark.parametrize("mode", ["send", "publish", "rewrite"])
def test_share_errors_never_expose_webhook_secret(settings, mode):
    entries = []
    opener = ScriptedFailure(["http"])
    client = fake_client(settings, opener, entries)
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
    with pytest.raises(share.ShareError) as caught:
        if mode == "send":
            share.send(client, url, {"content": "synthetic"})
        elif mode == "publish":
            share.publish(client, url, {"content": "synthetic"})
        else:
            share.rewrite(client, url, "42", {"content": "synthetic"})
    formatted = "".join(traceback.format_exception(caught.value)) + json.dumps(entries)
    assert TOKEN not in formatted and "synthetic failure" not in formatted
    if mode == "send":
        assert_private(caught.value, entries)
    else:
        assert caught.value.__cause__ is not None
        assert_private(caught.value.__cause__, entries)


def test_non_discord_transport_error_keeps_existing_diagnostic(settings):
    entries = []
    opener = ScriptedFailure(["transport"])
    client = fake_client(settings, opener, entries)
    with pytest.raises(HttpError) as caught:
        client.request("GET", "https://api.ardent-insight.com/v2/version", retries=0)
    assert caught.value.status == 0 and isinstance(caught.value.__cause__, urllib.error.URLError)
    assert "synthetic failure" in str(caught.value) and "synthetic failure" in entries[0]["error"]


@pytest.mark.parametrize("outcome", ["http", "transport"])
def test_failed_request_log_callback_does_not_chain_webhook_secret(settings, outcome, caplog):
    opener = ScriptedFailure([outcome])

    def rejected_log(_entry):
        raise RuntimeError("synthetic logger failure")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=opener,
        request_log=rejected_log,
        sleep=lambda _delay: None,
    )
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}?q={QUERY_SECRET}"
    with pytest.raises(HttpError) as caught:
        client.request("POST", url, payload={}, retries=0)
    assert "journalisation d'une requête impossible" in caplog.text
    assert "synthetic logger failure" not in caplog.text
    assert TOKEN not in caplog.text and QUERY_SECRET not in caplog.text and "synthetic failure" not in caplog.text
    assert_private(caught.value, [])


@pytest.mark.parametrize("outcome", ["http", "transport"])
def test_clock_failure_after_webhook_error_has_no_sensitive_context(settings, outcome):
    opener = ScriptedFailure([outcome])

    def clock():
        if opener.calls:
            raise RuntimeError("synthetic clock failure")
        return 100.0

    entries = []
    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=opener,
        request_log=entries.append,
        sleep=lambda _delay: None,
        clock=clock,
    )
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
    with pytest.raises(RuntimeError, match="synthetic clock failure") as caught:
        client.request("POST", url, payload={}, retries=0)
    assert opener.calls == 1
    assert_private(caught.value, entries)


@pytest.mark.parametrize("entry", ["request", "execute", "edit", "download", "redirect"])
@pytest.mark.parametrize("form", ["nfkc", "bracket"])
def test_malformed_authority_is_closed_before_network_or_traceback(settings, tmp_path, entry, form):
    import urllib.request

    from emerit.net import RedirectGuard

    entries = []
    opener = ScriptedFailure([])
    client = fake_client(settings, opener, entries)
    bad = (
        f"https://discord.com＠{TOKEN}/api/webhooks/123/{TOKEN}?q={QUERY_SECRET}"
        if form == "nfkc"
        else f"https://[{TOKEN}/api/webhooks/123/{TOKEN}?q={QUERY_SECRET}"
    )
    with pytest.raises(ValueError, match="Invalid URL") as caught:
        if entry == "request":
            client.request("POST", bad, payload={}, retries=0)
        elif entry == "execute":
            client.execute_webhook(bad, {})
        elif entry == "edit":
            client.edit_webhook_message(bad, "42", {})
        elif entry == "download":
            client.download(bad, tmp_path / "unused")
        else:
            request = urllib.request.Request("https://api.ardent-insight.com/v2/version")
            RedirectGuard().redirect_request(request, None, 302, "Found", {}, bad)
    assert opener.calls == 0 and entries == []
    assert_private(caught.value, entries)


def test_malformed_non_discord_url_retains_value_error_and_valid_get_is_unchanged(settings):
    entries = []
    opener = ScriptedFailure(["ok"])
    client = fake_client(settings, opener, entries)
    bad = f"https://api.ardent-insight.com＠{TOKEN}/v2/version?q={QUERY_SECRET}"
    with pytest.raises(ValueError, match="Invalid URL") as caught:
        client.request("GET", bad, retries=0)
    assert opener.calls == 0
    assert_private(caught.value, entries)
    response = client.request("GET", "https://api.ardent-insight.com/v2/version", retries=0)
    assert response.status == 200 and opener.calls == 1 and entries[0]["status"] == 200


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("form", ["nfkc", "bracket"])
def test_invalid_redirect_location_from_opener_hides_webhook_token(settings, method, form):
    from emerit.net import RedirectGuard

    entries = []
    calls = []

    def fake_redirect(request, _timeout):
        calls.append(True)
        location = (
            f"https://discord.com＠{TOKEN}/redirection?q={QUERY_SECRET}"
            if form == "nfkc"
            else f"https://[{TOKEN}/redirection?q={QUERY_SECRET}"
        )
        return RedirectGuard().http_error_302(request, None, 302, "Found", {"location": location})

    client = fake_client(settings, fake_redirect, entries)
    suffix = "/messages/42" if method == "PATCH" else ""
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}{suffix}"
    with pytest.raises(ValueError, match="Invalid URL") as caught:
        client.request(method, url, payload={}, retries=1)
    assert calls == [True] and len(entries) == 1
    assert entries[0]["status"] is None and entries[0]["error"] == "invalid response"
    assert_private(caught.value, entries)


def test_non_discord_opener_value_error_is_unchanged(settings):
    entries = []

    def fail(_request, _timeout):
        raise ValueError("synthetic non-discord failure")

    client = fake_client(settings, fail, entries)
    with pytest.raises(ValueError, match="synthetic non-discord failure"):
        client.request("GET", "https://api.ardent-insight.com/v2/version", retries=0)
    assert entries == []


def test_invalid_redirect_logging_failure_keeps_exception_private(settings, caplog):
    from emerit.net import RedirectGuard

    def fake_redirect(request, _timeout):
        location = f"https://discord.com＠{TOKEN}/redirection?q={QUERY_SECRET}"
        return RedirectGuard().http_error_302(request, None, 302, "Found", {"location": location})

    def rejected_log(_entry):
        raise RuntimeError("synthetic logger failure")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=fake_redirect,
        request_log=rejected_log,
        sleep=lambda _delay: None,
    )
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
    with pytest.raises(ValueError, match="Invalid URL") as caught:
        client.request("POST", url, payload={}, retries=0)
    assert "journalisation d'une requête impossible" in caplog.text
    assert "synthetic logger failure" not in caplog.text
    assert TOKEN not in caplog.text and QUERY_SECRET not in caplog.text
    assert_private(caught.value, [])


@pytest.mark.parametrize("entry", ["request", "download", "redirect"])
def test_refused_destination_host_is_not_echoed(settings, tmp_path, entry):
    import urllib.request

    from emerit.net import RedirectGuard

    entries = []
    opener = ScriptedFailure([])
    client = fake_client(settings, opener, entries)
    bad = f"https://{TOKEN}.invalid/path?q={QUERY_SECRET}"
    with pytest.raises(NotAllowed) as caught:
        if entry == "request":
            client.request("GET", bad, retries=0)
        elif entry == "download":
            client.download(bad, tmp_path / "unused")
        else:
            request = urllib.request.Request("https://api.ardent-insight.com/v2/version")
            RedirectGuard().redirect_request(request, None, 302, "Found", {}, bad)
    assert opener.calls == 0 and entries == []
    assert_private(caught.value, entries)


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("logger_fails", [False, True])
def test_refused_redirect_from_webhook_opener_hides_untrusted_host(settings, method, logger_fails, caplog):
    from emerit.net import RedirectGuard

    entries = []
    calls = []

    def fake_redirect(request, _timeout):
        calls.append(True)
        location = f"https://{TOKEN}.invalid/path?q={QUERY_SECRET}"
        return RedirectGuard().http_error_302(request, None, 302, "Found", {"location": location})

    def request_log(entry):
        entries.append(entry)
        if logger_fails:
            raise RuntimeError("synthetic logger failure")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=fake_redirect,
        request_log=request_log,
        sleep=lambda _delay: None,
    )
    suffix = "/messages/42" if method == "PATCH" else ""
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}{suffix}"
    with pytest.raises(NotAllowed) as caught:
        client.request(method, url, payload={}, retries=1)
    assert calls == [True] and len(entries) == 1
    assert entries[0]["status"] is None and entries[0]["error"] == "redirect refused"
    assert TOKEN.casefold() not in caplog.text.casefold() and QUERY_SECRET.casefold() not in caplog.text.casefold()
    assert_private(caught.value, entries)


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("logger_fails", [False, True])
def test_webhook_bad_status_line_is_closed_without_retry(settings, method, logger_fails, caplog):
    import http.client

    entries = []
    calls = []

    def fake_protocol(_request, _timeout):
        calls.append(True)
        raise http.client.BadStatusLine(f"{TOKEN} {QUERY_SECRET}")

    def request_log(entry):
        entries.append(entry)
        if logger_fails:
            raise RuntimeError("synthetic logger failure")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=fake_protocol,
        request_log=request_log,
        sleep=lambda _delay: None,
    )
    suffix = "/messages/42" if method == "PATCH" else ""
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}{suffix}"
    with pytest.raises(http.client.HTTPException) as caught:
        client.request(method, url, payload={}, retries=3)
    assert type(caught.value) is http.client.HTTPException
    assert calls == [True] and len(entries) == 1
    assert entries[0]["status"] is None and entries[0]["error"] == "protocol error"
    assert TOKEN.casefold() not in caplog.text.casefold() and QUERY_SECRET.casefold() not in caplog.text.casefold()
    assert_private(caught.value, entries)


def test_non_discord_protocol_exception_keeps_original_type_and_detail(settings):
    import http.client

    entries = []

    def fake_protocol(_request, _timeout):
        raise http.client.BadStatusLine("synthetic non-discord detail")

    client = fake_client(settings, fake_protocol, entries)
    with pytest.raises(http.client.BadStatusLine, match="synthetic non-discord detail"):
        client.request("GET", "https://api.ardent-insight.com/v2/version", retries=0)
    assert entries == []


@pytest.mark.parametrize("host", ["discord.com", "discordapp.com"])
@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("outcome", ["ok", "http", "transport"])
def test_callback_failure_cannot_log_webhook_secret(settings, host, method, outcome, caplog):
    def rejected_log(_entry):
        raise RuntimeError(f"callback {TOKEN} {QUERY_SECRET}")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=ScriptedFailure([outcome]),
        request_log=rejected_log,
        sleep=lambda _delay: None,
    )
    suffix = "/messages/42" if method == "PATCH" else ""
    url = f"https://{host}/api/webhooks/123456789012345678/{TOKEN}{suffix}?q={QUERY_SECRET}"
    if outcome == "ok":
        assert client.request(method, url, payload={}, retries=0).status == 200
    else:
        with pytest.raises(HttpError) as caught:
            client.request(method, url, payload={}, retries=0)
        assert_private(caught.value, [])
    assert TOKEN not in caplog.text and QUERY_SECRET not in caplog.text
    assert "callback" not in caplog.text
    assert caplog.records and all(record.exc_info is None for record in caplog.records)


def test_non_discord_callback_failure_keeps_exception_diagnostic(settings, caplog):
    def rejected_log(_entry):
        raise RuntimeError("non-discord callback diagnostic")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=ScriptedFailure(["ok"]),
        request_log=rejected_log,
        sleep=lambda _delay: None,
    )
    assert client.request("GET", "https://api.ardent-insight.com/v2/version", retries=0).status == 200
    assert "non-discord callback diagnostic" in caplog.text
    assert any(record.exc_info is not None for record in caplog.records)


def test_cancelled_and_unmarked_transport_keep_existing_share_mapping():
    for original in (Cancelled(), HttpError(0, "ordinary diagnostic")):
        result = share._refused(original)
        assert result.template == "envoi impossible : {0}"
        assert result.values == (original,)
        assert "Communication avec Discord interrompue" not in str(result)


def test_marked_webhook_transport_keeps_type_status_and_translates(settings):
    opener = ScriptedFailure(["transport"] * 4)
    client = fake_client(settings, opener, [])
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
    with pytest.raises(share.ShareError) as caught:
        share.send(client, url, {"content": "synthetic"})
    assert type(caught.value) is share.ManualSendUnconfirmed
    assert_private(caught.value, [])
    assert opener.calls == 1


@pytest.mark.parametrize(
    "failure,exception_type,fr,en",
    [
        ("invalid", ValueError, "Adresse invalide", "Invalid address"),
        ("refused", NotAllowed, "Destination non autorisée", "Destination not allowed"),
        ("redirect", NotAllowed, "Redirection non autorisée", "Redirect not allowed"),
        (
            "protocol",
            __import__("http.client", fromlist=["HTTPException"]).HTTPException,
            "Réponse Discord illisible",
            "Could not read the Discord response",
        ),
    ],
)
def test_actual_webhook_failure_reasons_in_both_languages(settings, failure, exception_type, fr, en):
    import http.client

    from emerit import i18n

    entries = []

    def opener(_request, _timeout):
        if failure == "redirect":
            raise NotAllowed(f"unsafe {TOKEN}")
        if failure == "protocol":
            raise http.client.BadStatusLine(f"unsafe {TOKEN}")
        raise AssertionError("unexpected network call")

    client = fake_client(settings, opener, entries)
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}"
    if failure == "invalid":
        url = f"https://[{TOKEN}/api/webhooks/123/x"
    elif failure == "refused":
        url = f"https://{TOKEN}.invalid/api/webhooks/123/x"
    try:
        with pytest.raises(exception_type) as caught:
            client.request("POST", url, payload={}, retries=0)
        assert type(caught.value) is exception_type
        assert_private(caught.value, entries)
        for language, expected in (("fr", fr), ("en", en)):
            i18n.install(language)
            assert i18n.reason(caught.value) == expected
    finally:
        i18n.install("fr")


@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_remote_disconnected_is_sanitized_as_retryable_transport(settings, method):
    import http.client

    calls = []
    entries = []

    def opener(_request, _timeout):
        calls.append(True)
        raise http.client.RemoteDisconnected(f"unsafe {TOKEN} {QUERY_SECRET}")

    client = fake_client(settings, opener, entries)
    suffix = "/messages/42" if method == "PATCH" else ""
    url = f"https://discord.com/api/webhooks/123456789012345678/{TOKEN}{suffix}"
    with pytest.raises(HttpError) as caught:
        client.request(method, url, payload={}, retries=2)
    assert type(caught.value) is HttpError and caught.value.status == 0
    assert caught.value._discord_transport_error is True
    assert len(calls) == 3 and [entry["status"] for entry in entries] == [None, None, None]
    assert all(entry["error"] == "transport error" for entry in entries)
    assert_private(caught.value, entries)
