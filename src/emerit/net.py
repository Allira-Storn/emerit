# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Client HTTP sortant d'Emerit.

Règles appliquées par construction : HTTPS seulement, hôtes explicitement autorisés, GET partout et POST
sur une seule route de recherche ; vers Discord, rien d'autre que les webhooks : POST d'un message (partage de l'onglet
Stratégie à ton clic, alertes et rapport que tu as activés) et PATCH d'un message que le webhook a publié (le rapport
épinglé, tenu à jour). Aucune donnée personnelle dans les requêtes, rythme borné, relances limitées, et chaque requête
est journalisée localement pour rester auditable — le jeton d'un webhook jamais en clair, ni dans ce journal ni dans un
message d'erreur.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from emerit import PROJECT_URL, __version__
from emerit.config import Settings
from emerit.i18n import N_
from emerit.powerplay import now_iso

log = logging.getLogger(__name__)

ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "api.ardent-insight.com",
        "spansh.co.uk",
        "downloads.spansh.co.uk",
        "raw.githubusercontent.com",
        # archives quotidiennes d'EDDN : l'historique des factions des journées où Emerit ne tournait pas
        "edgalaxydata.space",
        # base de départ (décision D165) : le manifeste et le fichier, en GET, servis par la page du projet
        # (décision D169) ; les adresses GitHub restent pour une release publique, la seconde étant celle vers
        # laquelle GitHub redirige les téléchargements de release
        "allira.space",
        "github.com",
        "objects.githubusercontent.com",
        # webhooks Discord : partage des cartes et des synthèses de l'onglet Stratégie, à ton clic (D153), alertes et
        # rapport épinglé que tu actives (D154) ; POST d'un message, PATCH d'un message du webhook, rien d'autre
        "discord.com",
        "discordapp.com",
    }
)
POST_ALLOWED: frozenset[tuple[str, str]] = frozenset({("spansh.co.uk", "/api/systems/search")})
DISCORD_HOSTS: frozenset[str] = frozenset({"discord.com", "discordapp.com"})
WEBHOOK_PATH = re.compile(r"^/api/webhooks/(\d+)/([\w-]+)$")
# un message publié par le webhook, que lui seul peut réécrire (le rapport épinglé, D154)
WEBHOOK_MESSAGE_PATH = re.compile(r"^/api/webhooks/(\d+)/([\w-]+)/messages/(\d+)$")
USER_AGENT = f"Emerit/{__version__} (+{PROJECT_URL})"


def _safe_reason(error: Exception, template: str) -> Any:
    """Mark a fixed, secret-free error for translation while keeping its exact type."""
    error.template = template
    error.values = ()
    return error


def _split_url(url: str) -> urllib.parse.SplitResult:
    """Parse a URL without retaining its raw authority in a parse error."""
    try:
        return urllib.parse.urlsplit(url)
    except ValueError:
        pass
    # Outside the handler, the raw parser exception cannot become context.
    raise _safe_reason(ValueError("Invalid URL"), N_("Adresse invalide")) from None


def shown_path(host: str, path: str) -> str:
    """Chemin tel qu'on peut l'écrire dans un journal : le jeton d'un webhook Discord remplacé par « … »."""
    if host not in DISCORD_HOSTS:
        return path
    found = WEBHOOK_PATH.match(path)
    if found is not None:
        return f"/api/webhooks/{found.group(1)}/…"
    message = WEBHOOK_MESSAGE_PATH.match(path)
    if message is not None:
        return f"/api/webhooks/{message.group(1)}/…/messages/{message.group(3)}"
    return "/…"


def _with_query(url: str, **params: str) -> str:
    """L'adresse avec ces paramètres ajoutés à sa requête (le fil `thread_id` d'un webhook est gardé)."""
    parts = _split_url(url)
    query = urllib.parse.parse_qsl(parts.query) + list(params.items())
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Local safety ceiling, not a Discord protocol maximum. Oversize replies remain unconfirmed.
MANUAL_WEBHOOK_RESPONSE_LIMIT = 1024 * 1024


class NetworkDisabled(RuntimeError):
    """Mode hors ligne : aucune requête sortante."""


class NotAllowed(RuntimeError):
    """Hôte, schéma ou méthode hors de la liste autorisée."""


class HttpError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class Cancelled(HttpError):
    """Emerit s'arrête : la requête n'est pas émise, et une attente entre deux requêtes ou deux tentatives s'interrompt
    (D218, 6 octobre 2026 : une tâche réseau en cours retenait la fermeture d'Emerit jusqu'à sa fin)."""

    def __init__(self, message: str = "Emerit s'arrête : requête abandonnée") -> None:
        super().__init__(0, message)


@dataclass(slots=True)
class Response:
    status: int
    body: bytes
    url: str
    duration_ms: int


@dataclass(frozen=True, slots=True)
class ConfirmedWebhook:
    """A Discord message ID received on the one manual request."""

    message_id: str


class ManualWebhookUnconfirmed(RuntimeError):
    """A manual request may have reached Discord without a valid confirmation."""


def valid_message_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 20
        and value.isascii()
        and value.isdecimal()
        and 0 < int(value) <= (1 << 64) - 1
    )


class _DuplicateField(ValueError):
    """The response cannot identify a message or explain a refusal unambiguously."""


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _DuplicateField
    return fields


def _manual_body(response: Any) -> bytes:
    """Read through EOF or one byte past the ceiling, including short reads on HTTP errors."""
    data = bytearray()
    while len(data) <= MANUAL_WEBHOOK_RESPONSE_LIMIT:
        requested = min(64 * 1024, MANUAL_WEBHOOK_RESPONSE_LIMIT + 1 - len(data))
        chunk = response.read(requested)
        if not isinstance(chunk, bytes) or len(chunk) > requested:
            raise ValueError("Invalid response chunk")
        if not chunk:
            break
        data.extend(chunk)
    # HTTPError may expose a truncated JSON object as a successful short read.
    headers = getattr(response, "headers", None)
    if headers:
        declared = [value for key, value in headers.items() if key.lower() == "content-length"]
        if declared and (
            len(declared) != 1
            or any(key.lower() == "transfer-encoding" for key in headers)
            or not re.fullmatch(r"[0-9]{1,20}", declared[0].strip())
            or int(declared[0]) != len(data)
        ):
            raise ValueError("Incomplete or ambiguous response length")
    return bytes(data)


def _manual_refusal(status: int, body: bytes, *, editing: bool) -> tuple[int | None, bool]:
    """Only Discord's Unknown Message permits a fresh publication after another preview."""
    if len(body) > MANUAL_WEBHOOK_RESPONSE_LIMIT:
        return None, False
    try:
        error = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
    except _DuplicateField:
        return None, False
    except (ValueError, RecursionError):
        return status, False
    code = error.get("code") if isinstance(error, dict) else None
    return status, editing and status == 404 and type(code) is int and code == 10008


class ManualWebhookRefused(RuntimeError):
    """A single manual request received a known Discord refusal."""

    def __init__(self, status: int, *, missing_message: bool = False) -> None:
        super().__init__("Discord refused the request")
        self.missing_message = missing_message
        self.status = status


RequestLog = Callable[[dict[str, Any]], None]
Opener = Callable[[urllib.request.Request, float], Any]


class HttpClient:
    def __init__(
        self,
        settings: Settings,
        *,
        opener: Opener | None = None,
        request_log: RequestLog | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = 60.0,
        cancel: threading.Event | None = None,
        before_request: Callable[[], None] | None = None,
    ) -> None:
        """`cancel` : l'arrêt d'Emerit (`AppEngine.stop_event`) ; posé, aucune requête ne part plus et les attentes
        s'interrompent (`Cancelled`)."""
        self.offline = settings.offline_mode
        self.min_interval = settings.http_min_interval_seconds
        self.timeout = timeout
        self._opener = opener or _default_opener
        self._log = request_log
        self._sleep = sleep
        self._clock = clock
        self.cancel = cancel
        self._before_request = before_request
        self._last_request: float | None = None
        self.requests = 0
        self.bytes = 0

    # --- API ----------------------------------------------------------------------------------------

    def get_json(self, url: str, *, retries: int = 3, before_send: Callable[[], None] | None = None) -> Any:
        return json.loads(self.request("GET", url, retries=retries, before_send=before_send).body.decode("utf-8"))

    def get_text(self, url: str) -> str:
        return self.request("GET", url).body.decode("utf-8-sig")

    def get_bytes(self, url: str) -> bytes:
        """Corps brut d'une réponse (fichier binaire de taille raisonnable, comme une base SQLite)."""
        return self.request("GET", url).body

    def post_json(self, url: str, payload: Any) -> Any:
        return json.loads(self.request("POST", url, payload=payload).body.decode("utf-8"))

    def post_webhook(self, url: str, payload: Any) -> int:
        """Publie un message sur un webhook Discord ; renvoie le statut (204 : publié, sans corps de réponse)."""
        return self.request("POST", url, payload=payload).status

    def post_webhook_confirmed_once(self, url: str, payload: Any) -> ConfirmedWebhook:
        """Send one manual webhook request; do not retry or follow redirects."""
        return self._manual_webhook_once(url, payload, None)

    def edit_webhook_confirmed_once(self, url: str, message_id: str, payload: Any) -> ConfirmedWebhook:
        """Only accept confirmation of this exact message, without a retry or redirect."""
        if not valid_message_id(message_id):
            raise _safe_reason(NotAllowed("Invalid message ID"), N_("Destination non autorisée"))
        return self._manual_webhook_once(url, payload, message_id)

    def _manual_webhook_once(self, url: str, payload: Any, expected_id: str | None) -> ConfirmedWebhook:
        if self.offline:
            message = N_("mode hors ligne : aucune requête sortante n'est émise")
            raise _safe_reason(NetworkDisabled(message), message)
        parts = _split_url(url)
        host = parts.hostname or ""
        if (
            parts.scheme != "https"
            or host not in DISCORD_HOSTS
            or parts.netloc != host
            or parts.fragment
            or WEBHOOK_PATH.fullmatch(parts.path) is None
            or (parts.query and re.fullmatch(r"thread_id=[0-9]+", parts.query) is None)
        ):
            raise _safe_reason(NotAllowed("Destination not allowed"), N_("Destination non autorisée"))
        data = json.dumps(payload).encode("utf-8")
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json", "Content-Type": "application/json"}
        method = "POST" if expected_id is None else "PATCH"
        if expected_id is None:
            target = _with_query(url, wait="true")
        else:
            parts = parts._replace(path=f"{parts.path}/messages/{expected_id}")
            target = urllib.parse.urlunsplit(parts)
        request = urllib.request.Request(target, data=data, headers=headers, method=method)
        # The redirect policy belongs to this request, not the shared client or opener.
        request._emerit_manual_no_redirect = True
        self._check()
        self._pace()
        self._check()
        started, requested_at = self._clock(), now_iso()
        self._last_request = started
        missing_message = False
        confirmed: ConfirmedWebhook | None = None
        refused: int | None = None
        status: int | None = None
        length = 0
        if self._before_request is not None:
            self._before_request()
        try:
            with self._opener(request, self.timeout) as response:
                status = int(response.status)
                body = _manual_body(response)
                length = len(body)
                if status == 200 and length <= MANUAL_WEBHOOK_RESPONSE_LIMIT:
                    parsed = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
                    message_id = parsed.get("id") if isinstance(parsed, dict) else None
                    if valid_message_id(message_id) and (expected_id is None or message_id == expected_id):
                        confirmed = ConfirmedWebhook(message_id)
                elif status in (400, 401, 403, 404, 429):
                    refused, missing_message = _manual_refusal(status, body, editing=expected_id is not None)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 401, 403, 404, 429):
                status = refused = exc.code
                try:
                    with exc:
                        body = _manual_body(exc)
                        length = len(body)
                        refused, missing_message = _manual_refusal(status, body, editing=expected_id is not None)
                except Exception:  # noqa: BLE001 - incomplete framing cannot confirm a refusal
                    refused = None
        except Exception:  # noqa: BLE001 - an incomplete response cannot confirm the send
            pass
        # Logging and cleanup must not turn a received ID into an unconfirmed send.
        try:
            self._record(
                requested_at,
                method,
                host,
                shown_path(host, parts.path),
                status,
                length,
                int((self._clock() - started) * 1000),
                None if confirmed else "manual result unavailable",
            )
        except Exception:  # noqa: BLE001 - the response remains authoritative if local logging fails
            pass
        self.requests += 1
        self.bytes += length
        if confirmed is not None:
            return confirmed
        if refused is not None:
            raise ManualWebhookRefused(refused, missing_message=missing_message) from None
        raise ManualWebhookUnconfirmed("Discord send not confirmed") from None

    def execute_webhook(self, url: str, payload: Any) -> dict[str, Any]:
        """Publie un message sur un webhook Discord et renvoie ce message (`wait=true`) : son numéro sert à le
        réécrire ensuite."""
        body = self.request("POST", _with_query(url, wait="true"), payload=payload).body
        return json.loads(body.decode("utf-8")) if body else {}

    def edit_webhook_message(self, url: str, message_id: str, payload: Any) -> dict[str, Any]:
        """Réécrit un message que ce webhook a publié ; renvoie le message (dont `pinned`)."""
        if not str(message_id).isdigit():
            raise NotAllowed("numéro de message Discord attendu")
        parts = _split_url(url)
        target = urllib.parse.urlunsplit(parts._replace(path=f"{parts.path}/messages/{message_id}"))
        body = self.request("PATCH", target, payload=payload).body
        return json.loads(body.decode("utf-8")) if body else {}

    def download(
        self,
        url: str,
        path: Path,
        *,
        progress: Callable[[int, int | None], None] | None = None,
        chunk_size: int = 1 << 20,
        before_send: Callable[[], None] | None = None,
    ) -> int:
        """Télécharge un fichier volumineux en flux, avec reprise (`Range`) ; renvoie sa taille finale en octets.

        Même liste d'hôtes, même journal des requêtes que `request` ; un 416 signifie que le fichier est déjà
        complet.
        """
        if self.offline:
            raise NetworkDisabled("mode hors ligne : aucune requête sortante n'est émise")
        parts = _split_url(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or host not in ALLOWED_HOSTS or host in DISCORD_HOSTS:
            raise _safe_reason(NotAllowed("Destination not allowed"), N_("Destination non autorisée"))
        existing = path.stat().st_size if path.exists() else 0
        headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
        if existing:
            headers["Range"] = f"bytes={existing}-"
        self._check()
        self._pace()
        self._check()
        if before_send is not None:
            before_send()
        if self._before_request is not None:
            self._before_request()
        started = self._clock()
        self._last_request = started
        requested_at = now_iso()
        received = 0
        try:
            request = urllib.request.Request(url, headers=headers, method="GET")
            with self._opener(request, self.timeout) as response:
                status = int(response.status)
                length = response.headers.get("Content-Length") if hasattr(response, "headers") else None
                if status == 206:
                    mode = "ab"
                elif status == 200:
                    mode = "wb"
                    existing = 0
                else:
                    raise HttpError(status, f"GET {url} : HTTP {status}")
                total = existing + int(length) if length and str(length).isdigit() else None
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open(mode) as handle:
                    while True:
                        block = response.read(chunk_size)
                        if not block:
                            break
                        handle.write(block)
                        received += len(block)
                        if progress is not None:
                            progress(existing + received, total)
        except urllib.error.HTTPError as exc:
            duration = int((self._clock() - started) * 1000)
            self._record(requested_at, "GET", host, parts.path, exc.code, received, duration, str(exc))
            if exc.code == 416 and existing:
                return existing  # le serveur refuse la reprise au-delà de la fin : fichier déjà complet
            raise HttpError(exc.code, f"GET {url} : HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            duration = int((self._clock() - started) * 1000)
            self._record(requested_at, "GET", host, parts.path, None, received, duration, str(exc))
            raise HttpError(0, f"GET {url} : {exc}") from exc
        except Exception as exc:  # a progress callback that cancels, a disk error: the request is logged all the same
            duration = int((self._clock() - started) * 1000)
            self._record(requested_at, "GET", host, parts.path, None, received, duration, f"interrompu : {exc}")
            raise
        duration = int((self._clock() - started) * 1000)
        self._record(requested_at, "GET", host, parts.path, status, received, duration, None)
        self.requests += 1
        self.bytes += received
        return existing + received

    def request(
        self,
        method: str,
        url: str,
        *,
        payload: Any = None,
        retries: int = 3,
        before_send: Callable[[], None] | None = None,
    ) -> Response:
        if self.offline:
            raise NetworkDisabled("mode hors ligne : aucune requête sortante n'est émise")
        parts = _split_url(url)
        host = parts.hostname or ""
        path = shown_path(host, parts.path)
        shown = f"https://{host}{path}"
        if parts.scheme != "https" or host not in ALLOWED_HOSTS:
            raise _safe_reason(NotAllowed("Destination not allowed"), N_("Destination non autorisée"))
        discord = host in DISCORD_HOSTS
        # vers Discord : POST sur l'adresse du webhook (un message), PATCH sur un message qu'il a publié ; rien d'autre
        webhook = discord and (
            (method == "POST" and WEBHOOK_PATH.match(parts.path) is not None)
            or (method == "PATCH" and WEBHOOK_MESSAGE_PATH.match(parts.path) is not None)
        )
        if discord and not webhook:
            raise NotAllowed(f"{method} non autorisé vers {shown} : Discord ne reçoit que des messages de webhook")
        if method == "POST" and (host, parts.path) not in POST_ALLOWED and not webhook:
            raise NotAllowed(f"POST non autorisé vers {host}{parts.path}")
        if method not in ("GET", "POST", "PATCH") or (method == "PATCH" and not webhook):
            raise NotAllowed(f"méthode non autorisée : {method}")
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain;q=0.9, */*;q=0.5"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        delay = 1.0
        attempt = 0
        while True:
            self._check()
            self._pace()
            self._check()
            if before_send is not None:
                before_send()
            if self._before_request is not None:
                self._before_request()
            started = self._clock()
            self._last_request = started
            requested_at = now_iso()
            webhook_retry = False
            webhook_invalid_url = False
            webhook_redirect_refused = False
            webhook_protocol_error = False
            webhook_error: tuple[int, str] | None = None
            webhook_log: tuple[int | None, str] | None = None
            try:
                request = urllib.request.Request(url, data=data, headers=headers, method=method)
                with self._opener(request, self.timeout) as response:
                    body = response.read()
                    status = int(response.status)
                duration = int((self._clock() - started) * 1000)
                self._record(requested_at, method, host, path, status, len(body), duration, None)
                self.requests += 1
                self.bytes += len(body)
                return Response(status, body, shown if webhook else url, duration)
            except urllib.error.HTTPError as exc:
                if webhook:
                    webhook_log = (exc.code, "HTTP error")
                    if exc.code in RETRY_STATUSES and attempt < retries:
                        webhook_retry = True
                    else:
                        webhook_error = (exc.code, f"{method} {shown}: HTTP {exc.code}")
                else:
                    duration = int((self._clock() - started) * 1000)
                    self._record(requested_at, method, host, path, exc.code, 0, duration, str(exc))
                    if exc.code in RETRY_STATUSES and attempt < retries:
                        attempt += 1
                        self._wait(delay)
                        delay *= 2
                        continue
                    raise HttpError(exc.code, f"{method} {url} : HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if webhook:
                    webhook_log = (None, "transport error")
                    if attempt < retries:
                        webhook_retry = True
                    else:
                        webhook_error = (0, f"{method} {shown}")
                else:
                    duration = int((self._clock() - started) * 1000)
                    self._record(requested_at, method, host, path, None, 0, duration, str(exc))
                    if attempt < retries:
                        attempt += 1
                        self._wait(delay)
                        delay *= 2
                        continue
                    raise HttpError(0, f"{method} {url} : {exc}") from exc
            except NotAllowed:
                if not webhook:
                    raise
                webhook_log = (None, "redirect refused")
                webhook_redirect_refused = True
            except http.client.HTTPException:
                if not webhook:
                    raise
                webhook_log = (None, "protocol error")
                webhook_protocol_error = True
            except ValueError:
                # urllib can reject a malformed redirect before RedirectGuard sees it.
                if not webhook:
                    raise
                webhook_log = (None, "invalid response")
                webhook_invalid_url = True
            # Leave the exception handler before logging, waiting or raising, so raw webhook
            # failures cannot survive as the context of cancellation or HttpError.
            if webhook_log is not None:
                status, description = webhook_log
                duration = int((self._clock() - started) * 1000)
                self._record(requested_at, method, host, path, status, 0, duration, description)
            if webhook_redirect_refused:
                raise _safe_reason(
                    NotAllowed("Redirect destination not allowed"), N_("Redirection non autorisée")
                ) from None
            if webhook_protocol_error:
                raise _safe_reason(
                    http.client.HTTPException("Webhook response unavailable"), N_("Réponse Discord illisible")
                ) from None
            if webhook_invalid_url:
                raise _safe_reason(ValueError("Invalid URL"), N_("Adresse invalide")) from None
            if webhook_retry:
                attempt += 1
                self._wait(delay)
                delay *= 2
                continue
            if webhook_error is not None:
                error = HttpError(*webhook_error)
                if error.status == 0:
                    error._discord_transport_error = True
                raise error from None

    # --- internes -----------------------------------------------------------------------------------

    def _check(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled()

    def _wait(self, seconds: float) -> None:
        """Une attente entre deux requêtes ou deux tentatives ; l'arrêt d'Emerit l'interrompt (`cancel`)."""
        if self.cancel is None:
            self._sleep(seconds)
        elif self.cancel.wait(seconds):
            raise Cancelled()

    def _pace(self) -> None:
        if self._last_request is not None:
            wait = self.min_interval - (self._clock() - self._last_request)
            if wait > 0:
                self._wait(wait)

    def _record(
        self,
        requested_at: str,
        method: str,
        host: str,
        path: str,
        status: int | None,
        nbytes: int,
        duration_ms: int,
        error: str | None,
    ) -> None:
        log.debug("%s https://%s%s -> %s (%d octets, %d ms)", method, host, path, status, nbytes, duration_ms)
        if self._log is None:
            return
        try:
            self._log(
                {
                    "requested_at": requested_at,
                    "method": method,
                    "host": host,
                    "path": path,
                    "status": status,
                    "bytes": nbytes,
                    "duration_ms": duration_ms,
                    "error": error,
                }
            )
        except Exception:  # noqa: BLE001 - le journal des requêtes ne doit pas casser la requête
            if host in DISCORD_HOSTS:
                log.error("journalisation d'une requête impossible")
            else:
                log.exception("journalisation d'une requête impossible")


class RedirectGuard(urllib.request.HTTPRedirectHandler):
    """A redirection is a new destination: it must be HTTPS towards an allowed host, like the first request."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        parts = _split_url(newurl)
        host = parts.hostname or ""
        origin = _split_url(req.full_url)
        release_asset = (
            req.get_method() == "GET"
            and origin.scheme == "https"
            and origin.netloc == "github.com"
            and origin.path.startswith("/Allira-Storn/emerit/releases/download/")
            and parts.netloc == "release-assets.githubusercontent.com"
        )
        if parts.scheme != "https" or (host not in ALLOWED_HOSTS and not release_asset) or host in DISCORD_HOSTS:
            raise _safe_reason(NotAllowed("Redirect destination not allowed"), N_("Redirection non autorisée"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(RedirectGuard)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise _safe_reason(NotAllowed("Redirect refused"), N_("Redirection non autorisée")) from None


def _default_opener(request: urllib.request.Request, timeout: float) -> Any:
    if getattr(request, "_emerit_manual_no_redirect", False) is True:
        return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)
    return _OPENER.open(request, timeout=timeout)
