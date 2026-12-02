# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
from __future__ import annotations

import urllib.error
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from emerit.config import Settings
from emerit.net import HttpClient, HttpError, NetworkDisabled, NotAllowed


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body
        self._offset = 0

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        end = len(self._body) if size < 0 else min(len(self._body), self._offset + size)
        result = self._body[self._offset : end]
        self._offset = end
        return result


class ScriptedOpener:
    """Rejoue une liste d'issues : ("ok", status, body), ("http", code) ou ("url", message)."""

    def __init__(self, script: list[tuple[Any, ...]]) -> None:
        self.script = list(script)
        self.requests: list[tuple[str, str]] = []

    def __call__(self, request: Any, timeout: float) -> FakeResponse:
        self.requests.append((request.get_method(), request.full_url))
        kind, *rest = self.script.pop(0)
        if kind == "ok":
            return FakeResponse(rest[0], rest[1])
        if kind == "http":
            raise urllib.error.HTTPError(request.full_url, rest[0], "erreur", {}, None)  # type: ignore[arg-type]
        raise urllib.error.URLError(rest[0])


def _client(
    settings: Settings, opener: ScriptedOpener, log: list[dict[str, Any]] | None = None
) -> tuple[HttpClient, list[float]]:
    sleeps: list[float] = []
    ticks = iter(range(0, 10_000))
    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.0),
        opener=opener,
        request_log=log.append if log is not None else None,
        sleep=sleeps.append,
        clock=lambda: float(next(ticks)),
    )
    return client, sleeps


def test_offline_mode_and_allowlist(settings: Settings) -> None:
    offline, _ = _client(replace(settings, offline_mode=True), ScriptedOpener([]))
    with pytest.raises(NetworkDisabled):
        offline.get_json("https://api.ardent-insight.com/v2/version")
    client, _ = _client(settings, ScriptedOpener([]))
    with pytest.raises(NotAllowed):
        client.get_json("http://api.ardent-insight.com/v2/version")
    with pytest.raises(NotAllowed):
        client.get_json("https://inara.cz/elite/")
    with pytest.raises(NotAllowed):
        client.post_json("https://api.ardent-insight.com/v2/version", {"x": 1})
    with pytest.raises(NotAllowed):
        client.request("DELETE", "https://spansh.co.uk/api/system/1")
    # une redirection est une nouvelle destination : HTTPS vers un hôte de la liste, sinon refusée (D169)
    import urllib.request

    from emerit.net import RedirectGuard

    guard = RedirectGuard()
    first = urllib.request.Request("https://github.com/x/releases/download/seed/seed.json", headers={"User-Agent": "t"})
    moved = guard.redirect_request(first, None, 302, "Found", {}, "https://objects.githubusercontent.com/a/b")
    assert moved is not None and moved.full_url == "https://objects.githubusercontent.com/a/b"
    asset = "https://release-assets.githubusercontent.com/github-production-release-asset/sample"
    official = urllib.request.Request(
        "https://github.com/Allira-Storn/emerit/releases/download/v1.0.0/Emerit-1.0.0-setup.exe"
    )
    assert guard.redirect_request(official, None, 302, "Found", {}, asset).full_url == asset
    legacy = urllib.request.Request("https://allira.space/emerit/latest.json")
    latest = "https://github.com/Allira-Storn/emerit/releases/latest/download/latest.json"
    tagged = "https://github.com/Allira-Storn/emerit/releases/download/v1.0.2/latest.json"
    request = legacy
    for location in (latest, tagged, asset):
        request = guard.redirect_request(request, None, 302, "Found", {}, location)
        assert request.full_url == location and request.get_method() == "GET"
    with pytest.raises(NotAllowed):
        guard.redirect_request(first, None, 302, "Found", {}, asset)
    with pytest.raises(NotAllowed):
        client.get_bytes(asset)
    for target in ("http://objects.githubusercontent.com/a", "https://evil.example/a", "https://discord.com/api/x"):
        with pytest.raises(NotAllowed):
            guard.redirect_request(first, None, 302, "Found", {}, target)


def test_retry_on_503_then_success_and_request_log(settings: Settings) -> None:
    log: list[dict[str, Any]] = []
    opener = ScriptedOpener([("http", 503), ("ok", 200, b'{"version": "6.4.1"}')])
    client, sleeps = _client(settings, opener, log)
    assert client.get_json("https://api.ardent-insight.com/v2/version") == {"version": "6.4.1"}
    assert len(opener.requests) == 2 and sleeps == [1.0]
    assert [entry["status"] for entry in log] == [503, 200]
    assert log[1]["host"] == "api.ardent-insight.com" and log[1]["path"] == "/v2/version" and log[1]["bytes"] > 0
    assert client.requests == 1


def test_404_is_not_retried(settings: Settings) -> None:
    opener = ScriptedOpener([("http", 404)])
    client, sleeps = _client(settings, opener)
    with pytest.raises(HttpError) as excinfo:
        client.get_json("https://api.ardent-insight.com/v2/system/name/Nulle%20Part")
    assert excinfo.value.status == 404 and sleeps == [] and len(opener.requests) == 1


def test_network_error_retries_then_fails(settings: Settings) -> None:
    opener = ScriptedOpener([("url", "coupé")] * 4)
    client, sleeps = _client(settings, opener)
    with pytest.raises(HttpError) as excinfo:
        client.get_text("https://raw.githubusercontent.com/x/y/main/z.csv")
    assert excinfo.value.status == 0 and sleeps == [1.0, 2.0, 4.0]


def test_skipping_stale_targets_only_waits_for_the_previous_actual_request(settings: Settings) -> None:
    elapsed = [0.0]
    waits = []
    opener = ScriptedOpener([("ok", 200, b"{}"), ("ok", 200, b"{}")])

    def wait(seconds):
        waits.append(seconds)
        elapsed[0] += seconds

    def skip():
        raise LookupError("Fresh observation")

    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.25), opener=opener, sleep=wait, clock=lambda: elapsed[0]
    )
    url = "https://spansh.co.uk/api/system/42"
    client.get_json(url)
    for _ in range(100):
        with pytest.raises(LookupError):
            client.get_json(url, before_send=skip)
    client.get_json(url)
    assert len(opener.requests) == 2 and waits == [0.25]


def test_pacing_between_requests(settings: Settings) -> None:
    sleeps: list[float] = []
    opener = ScriptedOpener([("ok", 200, b"a"), ("ok", 200, b"b")])
    client = HttpClient(
        replace(settings, http_min_interval_seconds=0.5), opener=opener, sleep=sleeps.append, clock=lambda: 100.0
    )
    client.get_text("https://spansh.co.uk/api/system/1")
    client.get_text("https://spansh.co.uk/api/system/2")
    assert sleeps == [0.5]


class _RangeResponse:
    """Réponse de téléchargement : 200 complet, ou 206 à partir de l'en-tête Range."""

    def __init__(self, request: Any, payload: bytes) -> None:
        header = request.get_header("Range")
        if header:
            start = int(header.split("=")[1].rstrip("-"))
            self.status = 206
            self.body = payload[start:]
        else:
            self.status = 200
            self.body = payload
        self.headers = {"Content-Length": str(len(self.body))}
        self._offset = 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk, self._offset = self.body[self._offset :], len(self.body)
        else:
            chunk = self.body[self._offset : self._offset + size]
            self._offset += len(chunk)
        return chunk

    def __enter__(self) -> _RangeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def test_download_streams_and_resumes(settings: Settings, tmp_path: Path) -> None:
    payload = bytes(range(256)) * 40
    seen: list[str | None] = []

    def opener(request: Any, _timeout: float) -> Any:
        seen.append(request.get_header("Range"))
        return _RangeResponse(request, payload)

    log: list[dict[str, Any]] = []
    client = HttpClient(settings, opener=opener, request_log=log.append, sleep=lambda _s: None)
    target = tmp_path / "dump.bin"
    progress: list[tuple[int, int | None]] = []
    assert client.download(
        "https://downloads.spansh.co.uk/x.gz",
        target,
        progress=lambda done, total: progress.append((done, total)),
        chunk_size=1000,
    )
    assert target.read_bytes() == payload and seen == [None] and progress[-1] == (len(payload), len(payload))
    assert log[-1]["host"] == "downloads.spansh.co.uk" and log[-1]["bytes"] == len(payload)
    # reprise : un fichier partiel est complété à partir de sa taille
    target.write_bytes(payload[:3000])
    assert client.download("https://downloads.spansh.co.uk/x.gz", target, chunk_size=1000) == len(payload)
    assert target.read_bytes() == payload and seen[-1] == "bytes=3000-"
    with pytest.raises(NotAllowed):
        client.download("https://example.org/x.gz", target)
