from __future__ import annotations

import io
import socket
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from emerit import net, share
from emerit.net import (
    MANUAL_WEBHOOK_RESPONSE_LIMIT,
    Cancelled,
    HttpClient,
    ManualWebhookRefused,
    ManualWebhookUnconfirmed,
    NetworkDisabled,
    NotAllowed,
    _NoRedirect,
)

HOOK = "https://discord.com/api/webhooks/123/FAKE_TOKEN"


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("network disabled in synthetic test")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


class FakeResponse:
    status = 200

    def __init__(self, body=b'{"id":"18446744073709551615"}', *, exit_error=False):
        self.body = body
        self.exit_error = exit_error
        self.offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        if self.exit_error:
            raise RuntimeError("FAKE_TOKEN")

    def read(self, size=-1):
        end = len(self.body) if size < 0 else min(len(self.body), self.offset + size)
        result = self.body[self.offset : end]
        self.offset = end
        return result


def client_for(settings, response):
    calls = []

    def opener(request, timeout):
        calls.append((request, timeout))
        if isinstance(response, BaseException):
            raise response
        return response

    return HttpClient(settings, opener=opener, sleep=lambda _: None), calls


def test_confirmed_id_is_preserved_before_exit_and_logging_failure(settings, monkeypatch):
    client, calls = client_for(settings, FakeResponse(exit_error=True))
    monkeypatch.setattr(client, "_record", lambda *_args: (_ for _ in ()).throw(RuntimeError("FAKE_TOKEN")))
    receipt = client.post_webhook_confirmed_once(HOOK + "?thread_id=456", {"content": "synthetic"})
    assert receipt.message_id == "18446744073709551615"
    assert len(calls) == 1
    assert urllib.parse.parse_qs(urllib.parse.urlsplit(calls[0][0].full_url).query) == {
        "thread_id": ["456"],
        "wait": ["true"],
    }


@pytest.mark.parametrize("body", [b"", b"{}", b"[]", b'{"id":42}', b'{"id":""}', b'{"id":"\xd9\xa1"}', b"\xff"])
def test_unconfirmed_body_never_causes_another_post(settings, body):
    client, calls = client_for(settings, FakeResponse(body))
    with pytest.raises(ManualWebhookUnconfirmed) as raised:
        client.post_webhook_confirmed_once(HOOK, {})
    assert len(calls) == 1
    assert "FAKE_TOKEN" not in str(raised.value)
    assert raised.value.__context__ is None


@pytest.mark.parametrize("message_id", ["1", "0001", "18446744073709551615"])
def test_message_id_within_uint64_is_confirmed(settings, message_id):
    client, calls = client_for(settings, FakeResponse(('{"id":"' + message_id + '"}').encode()))
    assert client.post_webhook_confirmed_once(HOOK, {}).message_id == message_id
    assert len(calls) == 1


@pytest.mark.parametrize("message_id", ["0", "000", "18446744073709551616", "000000000000000000001", "１２"])
def test_message_id_outside_admitted_range_is_unconfirmed(settings, message_id):
    client, calls = client_for(settings, FakeResponse(('{"id":"' + message_id + '"}').encode()))
    with pytest.raises(ManualWebhookUnconfirmed):
        client.post_webhook_confirmed_once(HOOK, {})
    assert len(calls) == 1


@pytest.mark.parametrize("extra", [0, 1])
def test_bounded_response_limit(settings, extra, caplog):
    secret = "synthetic_body_only_827"
    body = ('{"id":"42","note":"' + secret + '"}').encode()
    body += b" " * (MANUAL_WEBHOOK_RESPONSE_LIMIT - len(body) + extra)
    client, calls = client_for(settings, FakeResponse(body))
    if extra:
        with pytest.raises(ManualWebhookUnconfirmed) as raised:
            client.post_webhook_confirmed_once(HOOK, {})
        assert secret not in str(raised.value)
        assert secret not in "".join(traceback.format_exception(raised.value))
        assert secret not in caplog.text
    else:
        assert client.post_webhook_confirmed_once(HOOK, {}).message_id == "42"
    assert len(calls) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429])
def test_known_refusal_is_one_request(settings, status):
    error = urllib.error.HTTPError(HOOK, status, "FAKE_TOKEN", {}, io.BytesIO(b"synthetic"))
    client, calls = client_for(settings, error)
    with pytest.raises(ManualWebhookRefused) as raised:
        client.post_webhook_confirmed_once(HOOK, {})
    assert raised.value.status == status
    assert raised.value.__context__ is None
    assert len(calls) == 1


@pytest.mark.parametrize("error", [TimeoutError("FAKE_TOKEN"), OSError("FAKE_TOKEN"), RuntimeError("FAKE_TOKEN")])
def test_uncertain_transport_is_safe_and_never_retried(settings, error):
    client, calls = client_for(settings, error)
    with pytest.raises(share.ShareError) as raised:
        share.send_manual(client, HOOK, {})
    assert len(calls) == 1
    assert "FAKE_TOKEN" not in str(raised.value)
    assert raised.value.__context__ is None


@pytest.mark.parametrize("suffix", ["?wait=true", "?thread_id=1&thread_id=2", "?thread_id=1&wait=false", "#x"])
def test_nonadmitted_query_refuses_before_dispatch(settings, suffix):
    response = FakeResponse()
    client, calls = client_for(settings, response)
    with pytest.raises(NotAllowed):
        client.post_webhook_confirmed_once(HOOK + suffix, {})
    assert not calls


def test_cancellation_before_dispatch_is_not_an_attempt(settings):
    event = threading.Event()
    event.set()
    client, calls = client_for(settings, FakeResponse())
    client.cancel = event
    with pytest.raises(Cancelled):
        client.post_webhook_confirmed_once(HOOK, {})
    assert not calls


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("fr", "mode hors ligne : aucune requête sortante n'est émise"),
        ("en", "offline mode: no outgoing request is sent"),
    ],
)
def test_offline_manual_send_is_refused_before_dispatch(settings, language, expected):
    from emerit import i18n

    client, calls = client_for(replace(settings, offline_mode=True), FakeResponse())
    previous = i18n.current()
    try:
        i18n.install(language)
        with pytest.raises(NetworkDisabled) as raised:
            client.post_webhook_confirmed_once(HOOK, {})
        assert i18n.reason(raised.value) == expected
    finally:
        i18n.install(previous)
    assert not calls


def test_engine_delivers_id_after_database_close_failure(settings, monkeypatch):
    from emerit.app import engine as engine_module

    client, calls = client_for(settings, FakeResponse())
    engine = object.__new__(engine_module.AppEngine)
    engine.settings = settings
    engine._webhook_url = lambda _kind: HOOK
    engine._client = lambda _connection: client

    class Connection:
        def close(self):
            raise RuntimeError("FAKE_TOKEN")

    monkeypatch.setattr(engine_module.db, "connect", lambda _path: Connection())
    result = engine.share_send("powerplay", {"content": "synthetic"})
    assert isinstance(result, share.ManualSendReceipt)
    assert result.message_id == "18446744073709551615"
    assert "FAKE_TOKEN" not in str(result)
    assert len(calls) == 1


@pytest.mark.parametrize("display_failure", [False, True])
def test_confirmed_id_crosses_real_qt_callback_without_resend(settings, monkeypatch, display_failure, caplog):
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMainWindow, QWidget
    from shiboken6 import isValid

    from emerit import i18n
    from emerit.app import engine as engine_module
    from emerit.app.qt import Bridge, MainWindow, ViewWorker
    from emerit.app.strategy_qt import SharePreview

    response = FakeResponse()
    client, calls = client_for(settings, response)
    engine = object.__new__(engine_module.AppEngine)
    engine.settings = settings
    engine._webhook_url = lambda _kind: HOOK
    engine._client = lambda _connection: client
    engine.channel_lang = lambda _kind: i18n.lang("fr")
    destination = engine_module.PublicDestination(id(engine), "powerplay", "saved", "fr", True)
    engine._read_public_destination = lambda _kind: (destination, HOOK)

    class Connection:
        def close(self):
            pass

    monkeypatch.setattr(engine_module.db, "connect", lambda _path: Connection())

    class BrokenStatus:
        def showMessage(self, *_args):
            raise RuntimeError("FAKE_TOKEN")

    class Host(QMainWindow):
        _request_view = MainWindow._request_view
        _request_once = MainWindow._request_once
        _deliver_view = MainWindow._deliver_view
        on_engine_event = MainWindow.on_engine_event

        def __init__(self):
            super().__init__()
            self._local_stopping = False
            self._appliers = {}
            self.bridge = Bridge()
            self.bridge.event.connect(self.on_engine_event)
            self.views = ViewWorker(self._deliver_view)

        def statusBar(self):
            return BrokenStatus() if display_failure else super().statusBar()

    app = QApplication.instance() or QApplication([])
    # Retire deferred deletions left by earlier window tests before connecting this host.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    main = Host()
    page = QWidget(main)
    page.main = main
    page.engine = engine
    main.setCentralWidget(page)
    preview = SharePreview(page, "powerplay", {"content": "synthetic"}, True, lang=i18n.lang("fr"))
    first_payload = preview.payload
    observed = []
    original_sent = preview.sent

    def received(result, identity=None):
        observed.append((threading.get_ident(), result))
        original_sent(result, identity)

    monkeypatch.setattr(preview, "sent", received)
    try:
        main.show()
        preview.show()
        preview.send()
        deadline = time.monotonic() + 5
        while not observed and time.monotonic() < deadline:
            QTest.qWait(10)
        assert len(observed) == 1 and observed[0][0] == threading.get_ident()
        receipt = observed[0][1]
        assert isinstance(receipt, share.ManualSendReceipt)
        assert receipt.message_id == "18446744073709551615"
        assert preview._confirmed_send_receipt is receipt
        assert len(calls) == 1
        assert not preview.isVisible()
        assert not any(name.startswith("share_send:") for name in main._appliers)
        assert "FAKE_TOKEN" not in caplog.text
        preview._sync_buttons()
        assert not preview.send_button.isEnabled()
        preview.send()
        assert len(calls) == 1

        preview.payload = {"content": "new synthetic context"}
        preview._sync_buttons()
        assert preview.send_button.isEnabled()
        response.offset = 0
        preview.send()
        deadline = time.monotonic() + 5
        while len(observed) < 2 and time.monotonic() < deadline:
            QTest.qWait(10)
        assert len(observed) == 2 and len(calls) == 2
        assert isinstance(observed[1][1], share.ManualSendReceipt)
        preview.payload = first_payload
        preview._sync_buttons()
        assert not preview.send_button.isEnabled()
        preview.send()
        assert len(calls) == 2
    finally:
        main.views.stop()
        preview.close()
        preview.deleteLater()
        main.close()
        main.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not isValid(preview) and not isValid(main)


def test_cancellation_after_dispatch_is_unconfirmed(settings):
    client, calls = client_for(settings, Cancelled())
    with pytest.raises(ManualWebhookUnconfirmed):
        client.post_webhook_confirmed_once(HOOK, {})
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("fr", "Le message a peut-être été publié. Vérifie dans Discord avant de renvoyer."),
        ("en", "The message may have been posted. Check Discord before sending again."),
    ],
)
def test_settings_uncertain_result_does_not_claim_failure(language, expected):
    from emerit import i18n
    from emerit.app.settings_qt import SettingsMixin

    class Owner:
        def __init__(self):
            self.messages = []

        def statusBar(self):
            return self

        def showMessage(self, message, duration):
            self.messages.append((message, duration))

    previous = i18n.current()
    owner = Owner()

    class UnsafeText(share.ManualSendUnconfirmed):
        def __str__(self):
            raise AssertionError("The result must not be stringified")

    try:
        i18n.install(language)
        error = UnsafeText("FAKE_TOKEN")
        SettingsMixin._share_done(owner, error)
    finally:
        i18n.install(previous)
    assert owner.messages == [(expected, 15000)]


def prepare_cli(settings, monkeypatch):
    from emerit import alerts, cli, strategy, vault
    from emerit.storage import repo

    client, calls = client_for(settings, FakeResponse())

    class Connection:
        def close(self):
            raise RuntimeError("FAKE_TOKEN")

    monkeypatch.setattr(cli, "_rules", lambda _settings: SimpleNamespace(strategy=SimpleNamespace(windows_hours=24)))
    monkeypatch.setattr(cli, "_open_database", lambda _settings: Connection())
    monkeypatch.setattr(cli, "_departure", lambda *_args: ("synthetic",))
    monkeypatch.setattr(cli, "_client", lambda *_args: client)
    monkeypatch.setattr(strategy, "load_prefs", lambda *_args: SimpleNamespace())
    monkeypatch.setattr(alerts, "read_settings", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(alerts, "discord_scope", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(alerts, "digest_payload", lambda *_args, **_kwargs: {"content": "synthetic"})
    monkeypatch.setattr(repo, "get_meta", lambda *_args: "synthetic-stored")
    monkeypatch.setattr(vault, "unprotect", lambda _value: HOOK)
    return cli, calls


def test_cli_confirmed_send_survives_cleanup_failure(settings, monkeypatch, capsys):
    cli, calls = prepare_cli(settings, monkeypatch)
    result = cli.cmd_share(settings, "powerplay", yes=True, now=datetime(2026, 9, 14, tzinfo=UTC), language="fr")
    assert result == 0
    assert len(calls) == 1
    assert "FAKE_TOKEN" not in capsys.readouterr().out


def test_cli_output_failure_after_confirmation_does_not_resend(settings, monkeypatch):
    cli, calls = prepare_cli(settings, monkeypatch)

    def failing_print(*_args, **_kwargs):
        raise RuntimeError("FAKE_TOKEN")

    monkeypatch.setattr(cli, "print", failing_print, raising=False)
    assert cli.cmd_share(settings, "powerplay", yes=True, now=datetime(2026, 9, 14, tzinfo=UTC), language="fr") == 0
    assert len(calls) == 1


def test_cli_dry_run_does_not_hide_cleanup_failure(settings, monkeypatch):
    cli, calls = prepare_cli(settings, monkeypatch)
    monkeypatch.setattr(share, "to_markdown", lambda *_args, **_kwargs: "synthetic")
    with pytest.raises(RuntimeError, match="FAKE_TOKEN"):
        cli.cmd_share(settings, "powerplay", dry_run=True, now=datetime(2026, 9, 14, tzinfo=UTC), language="fr")
    assert not calls


def test_historical_default_opener_patch_intercepts_manual_request(settings, monkeypatch):
    seen = []

    def fake_opener(request, _timeout):
        seen.append(request)
        return FakeResponse()

    monkeypatch.setattr(net, "_default_opener", fake_opener)
    receipt = HttpClient(settings).post_webhook_confirmed_once(HOOK, {})
    assert receipt.message_id == "18446744073709551615"
    assert len(seen) == 1
    assert seen[0]._emerit_manual_no_redirect is True
    assert all("emerit_manual_no_redirect" not in key.lower() for key, _ in seen[0].header_items())


def test_native_marked_request_builds_no_redirect_handler(settings, monkeypatch):
    seen = []

    class FakeOpener:
        def open(self, request, timeout):
            seen.append((request, timeout))
            return FakeResponse()

    def fake_build_opener(handler):
        assert handler is _NoRedirect
        return FakeOpener()

    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)
    client = HttpClient(settings)
    assert client.post_webhook_confirmed_once(HOOK, {}).message_id == "18446744073709551615"
    assert len(seen) == 1
    assert seen[0][0]._emerit_manual_no_redirect is True


def test_unmarked_automatic_request_retains_retry_policy(settings, monkeypatch):
    seen = []

    class FakeOpener:
        def open(self, request, timeout):
            seen.append(request)
            if len(seen) == 1:
                raise urllib.error.HTTPError(HOOK, 503, "synthetic", {}, io.BytesIO(b""))
            response = FakeResponse(b"")
            response.status = 204
            return response

    monkeypatch.setattr(net, "_OPENER", FakeOpener())
    client = HttpClient(settings, sleep=lambda _seconds: None)
    assert client.post_webhook(HOOK, {}) == 204
    assert len(seen) == 2
    assert all(not hasattr(request, "_emerit_manual_no_redirect") for request in seen)


@pytest.mark.parametrize("target", ["https://discord.com/api/webhooks/2/token", "https://spansh.co.uk/"])
def test_real_redirect_handler_refuses_all_destinations(target):
    request = urllib.request.Request(HOOK, method="POST", data=b"{}")
    with pytest.raises(NotAllowed):
        _NoRedirect().redirect_request(request, None, 302, "synthetic", {}, target)
