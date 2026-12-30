# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Noyau applicatif : collecte en continu, suivi temps réel, tâches automatiques et vues pour l'interface.

Le moteur ne connaît pas Qt. Il démarre les mêmes composants que `emerit collect` (écrivain unique, tailer
de journaux, capture de Market.json, écoute EDDN), y ajoute un suivi temps réel alimenté par le tailer et
un ordonnanceur de tâches : relecture des journaux quand la rétention change, reconstruction des tables
dérivées après chaque activité de jeu, recalcul des candidats, rafraîchissements réseau à intervalle
(marchés, Powerplay, listes, enrichissement), élagage. Les abonnés reçoivent des événements
(`live`, `job`, `candidates`, `derived`, `journal`) depuis les threads du moteur.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import queue
import sqlite3
import stat
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future
from contextlib import AbstractContextManager, ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from datetime import datetime as DateTimeValue
from pathlib import Path
from typing import Any
from uuid import uuid4

from emerit import (
    __version__,
    activities,
    alerts,
    archive_zones,
    automatic_update,
    bgs_factions,
    bgs_goals,
    checks,
    combat,
    contribution,
    daily_report,
    fleet,
    fleet_history,
    ground,
    guide,
    i18n,
    justice,
    loops,
    market_selection,
    merit_origins,
    mineral_role_context,
    mineral_search,
    mineral_search_reader,
    mining_loops,
    mining_presence,
    outings,
    profile,
    rank_prose,
    ranking_admission,
    ranking_refresh,
    rare_eddn_watch,
    rare_eligibility,
    rare_identity,
    rare_nearby,
    rare_role_context,
    rules_snapshot,
    seed,
    share,
    sheet,
    ship_activity_estimates,
    ship_role_reader,
    ship_roles,
    startup_preferences,
    strategy_follow,
    terms,
    trials,
    update,
    vault,
)
from emerit import candidates as candidate_engine
from emerit import markets as markets_engine
from emerit import score as scoring
from emerit import strategy as strategy_engine
from emerit.app import (
    destination_inspection,
    faction_preview,
    first_launch,
    interface_language,
    local_ranking_engine,
    lock,
    navigation_trace,
    present,
    ranking_checkpoint,
    ranking_diagnostics,
    revisit_choices,
    session_configuration,
    units,
    views,
)
from emerit.app.guide_readers import GuideReaders
from emerit.app.jobs import (
    ERROR_RETRY,
    NETWORK_FLOORS,
    Job,
    JobDeferred,
    JobInputsRejected,
    JobStorageFailure,
    RoleRetryDeferred,
    RoleRetryPending,
    Scheduler,
    _never_started,
)
from emerit.app.live import SESSION_RECENT, LiveTracker
from emerit.catalog import PAD_RANK, ship_name
from emerit.collector import start_writer
from emerit.config import DEFAULT_UPDATE_URL, ENRICH_MAX_PER_RUN, Settings
from emerit.i18n import N_, Lang, Refusal, tr
from emerit.journal import identity, power_goods
from emerit.journal.events import RETENTION_SIGNATURE
from emerit.journal.status import STATUS_FILE, StatusWatcher, SurfaceStatus
from emerit.journal.tailer import JOURNAL_GLOB, RETENTION_META_KEY, JournalTailer, begin_initial_import, last_timestamp
from emerit.net import RETRY_STATUSES, Cancelled, HttpClient, HttpError
from emerit.observations import SQUADRON_LEFT_EVENTS
from emerit.powerplay import canonical_power, cycle_id, cycle_start, iso_utc, parse_timestamp
from emerit.rare_plan_hint import NearbyHint, NearbyReference, OriginHint
from emerit.rare_pp_impact import PpBatchImpact
from emerit.records import EventRow
from emerit.rules import (
    METHODS,
    SQUADRON_CHANGE_KEYS,
    SquadronChange,
    load_rules,
    parse_methods,
    plan_squadron_change,
)
from emerit.sources.community import sources_signature
from emerit.sources.spansh import FACTIONS_IMPORT_META_KEY, GALAXY_DUMP_NAME
from emerit.storage import collection_pass, db, repo, update_checks, usage
from emerit.storage.ranking_display import DISPLAY_PREFERENCES, DisplayWriter
from emerit.storage.ranking_origin import RankingOrigin, RankingOriginError, open_origin
from emerit.storage.writer import Writer


def _remote_display_dependencies(packet: Mapping[str, Any], address: int) -> rare_eddn_watch.DependencyRecorder:
    """Guard displayed dated ports, without claiming discovery is exhaustive."""
    recorder = rare_eddn_watch.DependencyRecorder()
    recorder.target_system(address)

    def port_quote(value: Any) -> tuple[int, int]:
        if not isinstance(value, Mapping):
            raise ValueError("Remote port is unavailable")
        port, quote = value.get("port"), value.get("quote")
        if not isinstance(port, Mapping) or not isinstance(quote, Mapping):
            raise ValueError("Remote port evidence is unavailable")
        market, system, observation = port.get("market_id"), port.get("system_address"), quote.get("obs_id")
        if (
            any(type(item) is not int or item <= 0 for item in (market, system, observation))
            or quote.get("market_id") != market
            or not isinstance(quote.get("commodity"), str)
            or not quote["commodity"]
        ):
            raise ValueError("Remote port evidence is inconsistent")
        if "commodity_identity" in value:
            identity = value["commodity_identity"]
            observed = packet.get("source_at")
            if not isinstance(observed, str) or not rare_identity.admitted(
                identity, quote["commodity"], parse_timestamp(observed)
            ):
                raise ValueError("Remote commodity identity is inconsistent")
            if type(value.get("identity_window")) is not int or value["identity_window"] < 0:
                raise ValueError("Remote capture window is unavailable")
            for receipt in (identity.get("market_id"), identity.get("conflicting_market_id")):
                if receipt is not None:
                    recorder.market(receipt)
        recorder.market(market)
        recorder.system(system)
        return market, system

    purchase, best = packet.get("purchase"), packet.get("best")
    if purchase is not None:
        port_quote(purchase)
    if best is not None:
        if not isinstance(best, Mapping):
            raise ValueError("Remote proposal is invalid")
        origin = port_quote(best.get("purchase"))
        offer = best.get("offer")
        destination = port_quote(offer)
        pp_guard = offer.get("powerplay_guard")
        circuit = best.get("circuit")
        if not isinstance(pp_guard, Mapping) or pp_guard.get("system_address") != destination[1]:
            raise ValueError("Remote Powerplay evidence is inconsistent")
        if not isinstance(circuit, Mapping):
            raise ValueError("Remote circuit is unavailable")
        source = best["purchase"]
        if "commodity_identity" in source and (
            not isinstance(circuit.get("evidence"), Mapping)
            or circuit["evidence"].get("rarity") != source["commodity_identity"]
        ):
            raise ValueError("Remote circuit commodity differs from the admitted purchase")
        for name, identity in (("buy_port", origin), ("base", destination)):
            port = circuit.get(name)
            if not isinstance(port, Mapping) or (port.get("market_id"), port.get("system_address")) != identity:
                raise ValueError("Remote circuit identity is inconsistent")
    elif packet.get("status") == "conditional":
        raise ValueError("Remote proposal is unavailable")
    recorder.complete()
    return recorder


def _candidates_success_summary(total: int, counts: Mapping[str, int], *, lang: Lang) -> str:
    """Describe one admitted ranking in its captured interface language."""
    verified, check, excluded = counts["recommandable"], counts["à vérifier"], counts["exclu"]
    systems_text = lang.ntr("{0} système", "{0} systèmes", total).format(lang.num(total))
    verified_text = lang.ntr("{0} vérifié", "{0} vérifiés", verified).format(lang.num(verified))
    check_text = lang.tr("{0} à confirmer sur place").format(lang.num(check))
    excluded_text = lang.ntr("{0} écarté", "{0} écartés", excluded).format(lang.num(excluded))
    return lang.tr("{0} : {1}, {2}, {3}").format(systems_text, verified_text, check_text, excluded_text)


def _effort_read_token(conn: sqlite3.Connection) -> int | None:
    """Read a same-connection token only outside an enclosing read snapshot."""
    if conn.in_transaction:
        return None
    try:
        row = conn.execute("PRAGMA data_version").fetchone()
        return row[0] if row is not None and type(row[0]) is int else None
    except sqlite3.Error:
        return None


log = logging.getLogger(__name__)
_MARKETS_PAD_DEFAULT = object()


def _closed_ranking_reason(reason: object) -> str:
    """Return only the finite, non-personal diagnostic vocabulary."""
    allowed = {
        "unqualified",
        "missing_provenance",
        "context_changed",
        "head_changed",
        "head_proof_changed",
        "origin_closed_or_changed",
        "head_unavailable",
        "origin_changed",
        "owner_generation_changed",
        "role_context_changed",
        "activity_context_changed",
        "ranking_is_dated",
        "unsupported_usage",
        "publication_order_unproved",
        "invalid_provenance",
        "projection_mismatch",
        "unsupported_projection",
        "unsupported_semantics",
    }
    return reason if type(reason) is str and reason in allowed else "unclassified"


def _log_ranking_read_refusal(stage: str, reason: str) -> None:
    """Log closed diagnostic keys only, without context or exception contents."""
    stages = {"acquire", "qualify", "finish"}
    reasons = {
        "unqualified",
        "read_failed",
        "missing_provenance",
        "context_changed",
        "head_changed",
        "head_proof_changed",
        "origin_closed_or_changed",
        "head_unavailable",
        "origin_changed",
        "owner_generation_changed",
        "role_context_changed",
        "activity_context_changed",
    }
    safe_stage = stage if type(stage) is str and stage in stages else "unknown"
    safe_reason = reason if type(reason) is str and reason in reasons else "unclassified"
    log.debug("Ranking read refused (%s): %s", safe_stage, safe_reason)
    ranking_diagnostics.info("read_refused stage=%s reason=%s", safe_stage, safe_reason)


Listener = Callable[[str, dict[str, Any]], None]


def _received_webhook_state(value: str | None) -> dict[str, Any]:
    """Share one validity rule without exposing a token in received Recap data."""
    state: dict[str, Any] = {"configured": False, "hint": "", "error": None}
    if value:
        try:
            state.update(configured=True, hint=share.webhook_hint(vault.unprotect(value)))
        except ValueError as exc:
            state["error"] = str(exc)
    return state


def _webhook_revision(value: str | None) -> str:
    """Opaque identity of the exact stored link, including a webhook thread."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


class RecapSuperseded(RuntimeError):
    """The requested Recap context changed before its result could be admitted."""


MANUAL_SEND_OFFLINE = N_("mode hors ligne : aucun envoi")


@dataclass(frozen=True, slots=True)
class PublicDestination:
    """Safe identity of the public channel selected for one manual preview."""

    owner: int
    kind: str
    revision: str
    language: str
    configured: bool | None


class PublicDestinationChanged(RuntimeError):
    """The selected channel or its language could not be confirmed before sending."""


_RECAP_BGS_EVENTS = frozenset(
    {
        "FactionKillBond",
        "MarketBuy",
        "ColonisationContribution",
        "MissionCompleted",
        "MissionFailed",
        "MissionAbandoned",
        "RedeemVoucher",
        "MarketSell",
        "SellExplorationData",
        "MultiSellExplorationData",
        "SellOrganicData",
        "CommitCrime",
    }
)
_RECAP_MERIT_EVENTS = frozenset(
    {"Powerplay", "PowerplayMerits", "SearchAndRescue", "PowerplayDeliver", *power_goods.EVENTS}
)
_RECAP_CONTEXT_JOBS = frozenset(
    {"rescan", "derive", "powerplay", "history", "enrich", "factions", "seed", "prune", "markets", "sites"}
)


def _recap_source_event(kind: str, payload: Mapping[str, Any]) -> bool:
    """Identify acquired context changes without treating the live journal feed as committed."""
    if kind in {"derived", "started", "squadron", "power", "focus"}:
        return True
    if kind == "profile":
        changed = payload.get("changed")
        return isinstance(changed, list | tuple | set | frozenset) and "power" in changed
    if kind == "strategy":
        return "faction" in payload or "target" in payload
    name = payload.get("name")
    return kind == "job" and payload.get("running") is False and isinstance(name, str) and name in _RECAP_CONTEXT_JOBS


HEARTBEAT_SECONDS = 30.0
# une fenêtre en retrait (un autre collecteur tournait à son lancement) regarde à ce rythme si la voie s'est libérée :
# l'autre s'est arrêté, ou son battement a vieilli au-delà de lock.DEFAULT_MAX_AGE_SECONDS
TAKEOVER_SECONDS = 30.0
DERIVE_DELAY = timedelta(seconds=8)
DERIVE_CONFLICT_RETRY = timedelta(seconds=30)
CANDIDATES_DELAY = timedelta(seconds=45)
# après des journaux, la table ne se recalcule pas plus d'une fois par CANDIDATES_SPACING (le guide, lui, est
# évalué en direct) ; PACE_SECONDS : pause rendue à l'interface tous les PACE_EVERY systèmes évalués
CANDIDATES_SPACING = timedelta(minutes=10)
REFERENCE_UI_KEY = "reference_system"  # lieu de départ choisi dans la fenêtre (méta ui:reference_system)
SITES_META_KEY = "sites:sources"  # sources de listes lues à la dernière tâche « listes »
PACE_SECONDS = 0.003
VISIBLE_READ_PACE_SECONDS = 2.0
ARCHIVE_WRITE_PACE_SECONDS = 0.2
_RANKING_OWNER_NAMES = (
    "ranking_state",
    "rules",
    "configuration",
    "game_terms_configuration",
    "ship_inputs",
    "ship_database",
    "ship_receipt",
    "departure",
    "interface_language",
    "game_terms_language",
)
METHODS_META_KEY = repo.MINING_METHODS_META_KEY
# ce qui ouvre une nouvelle période d'avantages d'escadron (l'historique, 2 octobre 2026) : les deux avantages et la
# faction de l'escadron, où vaut celui de faction
ADVANTAGE_KEYS = SQUADRON_CHANGE_KEYS
POWER_META_KEY = "ui:power"
# pad de ton vaisseau choisi dans « Ce que j'évalue » des Destinations : il remplace EMERIT_REQUIRED_PAD, comme la
# puissance choisie remplace EMERIT_POWER ; l'évaluation et la fiche d'un système s'y tiennent (le filtre « pad » de
# l'écran ne fait que masquer des lignes) ; la ligne de commande le relit aussi (`profile.complete`)
PAD_META_KEY = profile.PAD_META_KEY
KEEP = object()  # `set_profile` : réglage laissé tel quel (None a un sens pour la soute et le départ)
STATUS_CACHE_SECONDS = 30.0
CANDIDATE_RUNS_KEPT = 2  # 20 runs pesaient 8 Go (60 % d'une base réelle, 26/09/2026)
RETENTION_READ_PACE_BYTES = 4 * 1024 * 1024
CANDIDATE_REPROBE_TRIGGER = "classement non admis"
CANDIDATE_MARKETS_TRIGGER = "marchés"
WINDOW_WRITE_TIMEOUT = 120.0  # attente d'une écriture de la fenêtre en mode synchrone (tests, ligne de commande)
WEBHOOK_META_KEYS = share.WEBHOOK_META_KEYS
TARGET_REFRESH_HOURS = 6.0  # une cible système de l'onglet Stratégie est redemandée à Spansh passé ce délai
POWERPLAY_GENERAL_META_KEY = repo.POWERPLAY_GENERAL_META_KEY
POWERPLAY_GENERAL_STATUS_META_KEY = repo.POWERPLAY_GENERAL_STATUS_META_KEY
POWERPLAY_GENERAL_OK_META_KEY = repo.POWERPLAY_GENERAL_OK_META_KEY
POWERPLAY_ACTIVE_TRIGGER = N_("système suivi")
# à l'arrêt, une tâche en cours n'est attendue que ce temps : sa prochaine requête voit l'arrêt, son fil (un démon) part
# avec le processus (D218)
STOP_JOB_WAIT = 3.0
UPDATE_TIMEOUT = 5.0  # la vérification de mise à jour : une tentative, courte (D218)
# l'attente, par le bandeau de contexte, du lot de journaux qui l'a fait relire : une validation normale prend quelques
# millisecondes ; au-delà, l'écrivain attend un verrou et le bandeau n'attend pas avec lui
CONTEXT_SETTLE_SECONDS = 0.25
TICK_SETTLE = timedelta(hours=1)  # après le tick du jeudi 07:00 UTC, le temps que les premiers relevés arrivent
SESSION_MARKETS_DELAY = timedelta(seconds=20)  # une session de jeu commence : des prix frais, sous le plancher
SESSION_WINDOW = timedelta(minutes=5)  # un LoadGame plus vieux vient d'un rattrapage de journaux, pas d'une session
UPDATE_INTERVAL = timedelta(hours=24)  # une lecture de `latest.json` par jour (D170)
UPDATE_START_DELAY = timedelta(minutes=5)  # et une cinq minutes après le lancement, derrière le plancher
JOURNAL_FILE_COUNT_ENTRY_LIMIT = 100_000
FRESH_SECONDS = 60.0  # l'évaluation à l'instant d'une destination (« Mieux ailleurs ») se garde une minute
# These events invalidate a system's ground observations, including scans that identify a body or its sites.
# Rig positions during the current outing are read at the bounded interval below.
GROUND_EVENTS = frozenset(
    {"MiningRefined", "Screenshot", "LaunchSRV", "DockSRV", "SRVDestroyed", "SAASignalsFound", "FSSBodySignals", "Scan"}
)
MARKET_MINING_EVENTS = frozenset({"Scan", "FSSBodySignals", "SAASignalsFound", "SAAScanComplete", "MiningRefined"})
CACHE_JOURNAL_HINT_MAX = 128
CACHE_JOURNAL_DOMAINS = ("guide", "combat", "recap", "here_gauge", "here_focus")
MARKET_PRICE_EVENTS = frozenset({"Docked", "Location", "FSDJump", "CarrierJump", "Market"})
MARKET_LOCAL_EVENTS = MARKET_MINING_EVENTS | MARKET_PRICE_EVENTS
RIGS_FRESH_SECONDS = 2.0
ROLE_ASSIGNMENTS = ("ring_mining", "planetary_mining", "power_transport", "flood")
ROLE_CONTEXT_DELAY = timedelta(seconds=2)
ROLE_RETRY_SECONDS = (5.0, 15.0, 60.0, 300.0)
ROLE_RESERVATION_SECONDS = 5.0
RARE_EDDN_MAX_PENDING = 32768
RARE_EDDN_MAX_EPOCH = (1 << 63) - 1


def rare_source_event(kind: str, payload: Mapping[str, Any]) -> bool:
    """Classify published rare-plan evidence changes, excluding generic repaints."""
    if kind == "started":
        return True
    if kind == "derived" and payload.get("rebuilt") is True:
        return True
    if kind == "job":
        return payload.get("running") is False and payload.get("name") in (
            "markets",
            "enrich",
            "factions",
            "powerplay",
            "history",
            "rescan",
            "seed",
            "prune",
        )
    if kind not in ("journal", "derived"):
        return False
    hint = payload.get("cache_changes")
    domains = {*CACHE_JOURNAL_DOMAINS, "powerplay", "markets:here", "markets:around", "ground:survey"}
    valid = (
        type(hint) in (tuple, list)
        and 0 < len(hint) <= CACHE_JOURNAL_HINT_MAX
        and all(
            type(item) in (tuple, list)
            and len(item) == 2
            and (item[0] is None or type(item[0]) is int and item[0] > 0)
            and type(item[1]) in (tuple, list)
            and 0 < len(item[1]) <= len(domains)
            and all(type(section) is str and section in domains for section in item[1])
            for item in hint
        )
    )
    if not valid:
        return True
    relevant = {"markets:here", "markets:around", *({"powerplay"} if kind == "journal" else ())}
    return any(relevant.intersection(item[1]) for item in hint)


# Retry missing faction names after this delay or when a history update or dump brings more presences.
FACTION_MISS_SECONDS = 600.0
# le bilan d'une période et le rapport personnel qui en sort (`recap`) : l'écran Bilan, sa tuile de Stratégie et le
# volet du rapport lisent le même calcul pendant ce temps ; l'écran le redemande frais quand des journaux sont arrivés
RECAP_FRESH_SECONDS = 60.0
STRATEGY_FRESH_SECONDS = 60.0  # les cartes de « Partager ▾ » : un tableau de bord d'au plus une minute, comme l'écran
# alertes et rapport de la semaine sur Discord (D154) : vérifiés tous les quarts d'heure, et peu après chaque
# rafraîchissement des états Powerplay ou de l'historique des factions
DISCORD_INTERVAL = timedelta(minutes=15)
DISCORD_AFTER = timedelta(seconds=30)


class _WriteHandle:
    """Suivi d'une écriture de la fenêtre : `result` attend sa fin et relance son erreur éventuelle."""

    def __init__(self) -> None:
        self.done = threading.Event()
        self.error: BaseException | None = None
        self.committed = False
        self.callback_error: BaseException | None = None
        self.settlement_error: BaseException | None = None
        self.selection_receipt: dict[str, Any] | None = None
        self.receipt: Any | None = None

    def result(self, timeout: float) -> None:
        if not self.done.wait(timeout):
            raise TimeoutError("écriture de la fenêtre toujours en attente")
        if self.error is not None:
            raise self.error


class _EnrichmentRetired(RuntimeError):
    """The reserved system or profile no longer qualifies for this transfer."""


class BgsFactsChanged(RuntimeError):
    """A bounded local read crossed another connection's commit twice."""


class RoleContextChanged(candidate_engine.CandidateSelectionChanged):
    """Committed role inputs no longer match a calculation's admitted choices."""


class RoleCaptureSuperseded(RoleContextChanged):
    """A calculation's role capture predates a newer received context."""


class RoleReadBusy(ship_role_reader.RoleReadFailure):
    """Another writer or the reserved reader's deadline prevented verification."""

    def __init__(self) -> None:
        super().__init__("role_source_unstable")


@dataclass(frozen=True)
class _ReservedRoleVersion:
    settings: Settings
    identity: tuple[int, int]


_ranking_read_timeout: ContextVar[float | None] = ContextVar("ranking_read_timeout", default=None)


_ranking_read_cancel: ContextVar[threading.Event | None] = ContextVar("ranking_read_cancel", default=None)


@contextmanager
def optional_ranking_read(*, timeout: float = 0, cancelled: threading.Event | None = None):
    """Let a visible page use a stored result while the ranking writer is busy."""
    token = _ranking_read_timeout.set(timeout)
    owner = _ranking_read_cancel.set(cancelled)
    try:
        _check_ranking_interest()
        yield
        _check_ranking_interest()
    finally:
        _ranking_read_cancel.reset(owner)
        _ranking_read_timeout.reset(token)


class RankingReadBusy(navigation_trace.ReadDeferred):
    """The next publication or view refresh can supply the current comparison."""


def _check_ranking_interest() -> None:
    interest = _ranking_read_cancel.get()
    if interest is not None and interest.is_set():
        raise navigation_trace.ReadCancelled("screen_left")


@contextmanager
def _ranking_filter_reader(reader: sqlite3.Connection):
    """Retire expensive JSON queries on the requesting view's private connection."""
    interest = _ranking_read_cancel.get()
    if interest is None:
        yield
        return
    _check_ranking_interest()
    reader.set_progress_handler(interest.is_set, 4000)
    try:
        yield
    except (sqlite3.Error, ship_role_reader.RoleReadFailure):
        _check_ranking_interest()
        raise
    finally:
        reader.set_progress_handler(None, 0)
    _check_ranking_interest()


@contextmanager
def _guide_read_scope(reader: sqlite3.Connection, visit: navigation_trace.Visit | None):
    """Interrupt private SQL when its system or captured guide inputs expire."""
    interrupt = navigation_trace.guide_interrupt(visit)
    if interrupt is None:
        yield
        return
    navigation_trace.check_guide(visit)
    reader.set_progress_handler(interrupt, 100_000)
    try:
        yield
    except (sqlite3.Error, ship_role_reader.RoleReadFailure):
        navigation_trace.check_guide(visit)
        raise
    finally:
        reader.set_progress_handler(None, 0)
    navigation_trace.check_guide(visit)


def role_read_detail(error: Exception) -> str:
    """Return a closed reason for local ranking and sheet diagnostics."""
    if isinstance(error, RoleRetryPending):
        return "pending"
    if isinstance(error, RoleReadBusy):
        return "role_reader_busy"
    if isinstance(error, ship_role_reader.RoleReadFailure) and len(error.args) == 1 and type(error.args[0]) is str:
        if error.args[0] in ("role_source_changed", "role_source_unstable"):
            return error.args[0]
    return "other"


def _retryable_role_failure(error: ship_role_reader.RoleReadFailure) -> bool:
    return error.args in (("role_source_changed",), ("role_source_unstable",))


class RoleEditorReadFailure(RoleContextChanged):
    """A closed diagnostic reason for a refused profile-form read."""

    def __init__(self, reason: str) -> None:
        self.reason = (
            reason
            if reason
            in {"version_unavailable", "inputs_changed", "identity_changed", "generation_changed", "ram_changed"}
            else "acquisition_failed"
        )
        super().__init__(self.reason)


class AdviceFleetReadInvalidated(candidate_engine.CandidateSelectionChanged):
    """The fleet read crossed a database commit and cannot be admitted."""


class RareReadVersionChanged(candidate_engine.CandidateSelectionChanged):
    """A closed rare read crossed a commit on its verified database source."""

    def __init__(self, database_identity: tuple[int, int]) -> None:
        super().__init__("Rare-loop evidence changed during reading")
        self.database_identity = database_identity


class RareReadCancelled(candidate_engine.CandidateSelectionChanged):
    """Cancellation was requested for this rare read or the engine is stopping."""


class _WindowWrites:
    """Écritures demandées par la fenêtre (réglages mémorisés, pénalités, ciblage, notes), sur un fil dédié.

    Ce fil a sa propre connexion : la fenêtre n'attend plus une tâche qui garde `_job_lock` pendant ses
    téléchargements (jusqu'à deux minutes pour les états Powerplay ou l'enrichissement), ce qui la figeait au
    lancement et à chaque réglage mémorisé. SQLite sérialise les écritures ; au pire, l'une d'elles attend ici la
    fin d'une transaction de tâche, hors de l'interface. Les écritures passent dans l'ordre de leur demande.
    """

    def __init__(
        self,
        db_path: Any,
        on_error: Callable[[str, BaseException], None],
        on_ok: Callable[[], None] | None = None,
    ) -> None:
        self.db_path = db_path
        self.on_error = on_error
        self.on_ok = on_ok  # une écriture validée : la base s'écrit de nouveau (la bannière d'erreur s'efface)
        self._queue: queue.Queue[tuple[Any, ...] | None] = queue.Queue()
        self._closed = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def submit(
        self,
        label: str,
        write: Callable[[sqlite3.Connection], Any],
        after: Callable[[], None] | None = None,
        *,
        on_settled: Callable[[_WriteHandle], None] | None = None,
        owns_transaction: bool = False,
    ) -> _WriteHandle:
        handle = _WriteHandle()
        with self._lock:
            if self._closed:
                raise RuntimeError("Window writer is closed")
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="emerit-window-writes", daemon=True)
                self._thread.start()
            self._queue.put((label, write, after, handle, on_settled, owns_transaction))
        return handle

    def _run(self) -> None:
        conn: sqlite3.Connection | None = None
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    return
                label, write, after, handle, on_settled, owns_transaction = item
                try:
                    if conn is None:
                        conn = db.connect(self.db_path)
                        conn.execute("PRAGMA busy_timeout=60000")
                    # The ranking display writer acquires its owner lock before opening its transaction.
                    with nullcontext() if owns_transaction else db.write_transaction(conn):
                        candidate_receipt = write(conn)
                except Exception as exc:  # noqa: BLE001 - une écriture ratée ne doit pas arrêter les suivantes
                    log.exception("écriture de la fenêtre impossible : %s", label)
                    handle.error = exc
                    try:
                        self.on_error(label, exc)
                    except Exception:  # noqa: BLE001 - notification failures cannot strand later writes
                        log.exception("write failure notification failed: %s", label)
                else:
                    handle.receipt = candidate_receipt
                    handle.committed = True
                    health_failed = False
                    after_failed = False
                    if self.on_ok is not None:
                        try:
                            self.on_ok()
                        except Exception as exc:  # noqa: BLE001 - the write is already durable
                            handle.callback_error = exc
                            health_failed = True
                    if after is not None:
                        try:
                            after()
                        except Exception as exc:  # noqa: BLE001 - attempt the owner's follow-up only once
                            if handle.callback_error is None:
                                handle.callback_error = exc
                            after_failed = True
                    for failed, phase in ((health_failed, "health"), (after_failed, "follow-up")):
                        if failed:
                            try:
                                log.error("window post-commit %s callback failed", phase)
                            except Exception:  # noqa: BLE001 - a log handler cannot strand the writer
                                pass
                finally:
                    try:
                        if on_settled is not None:
                            try:
                                on_settled(handle)
                            except Exception as exc:  # noqa: BLE001 - completion cannot strand the writer
                                handle.settlement_error = exc
                                log.error("write settlement notification failed")
                    finally:
                        handle.done.set()
        finally:
            if conn is not None:
                conn.close()

    def stop(self, timeout: float, *, final: bool = False) -> threading.Thread | None:
        """Drain accepted writes and return the worker so final shutdown can confirm its exit."""
        with self._lock:
            self._closed = self._closed or final
            thread, self._thread = self._thread, None
            if thread is not None and thread.is_alive():
                self._queue.put(None)
        if thread is not None:
            thread.join(timeout)
        return thread


@dataclass(slots=True)
class _RevisitAdmission:
    attempt: revisit_choices.RevisitAttempt
    projected: threading.Event
    handle: _WriteHandle | None = None
    receipt: revisit_choices.RevisitReceipt | None = None


def tick_boundary(now: datetime) -> datetime:
    """Le dernier « tick + délai » passé : une tâche finie avant ce moment est à refaire (états Powerplay, zones)."""
    edge = cycle_start(cycle_id(now)) + TICK_SETTLE
    return edge if edge <= now else cycle_start(cycle_id(now) - 1) + TICK_SETTLE


@dataclass(frozen=True, eq=False, repr=False)
class _RankingDatedOwner:
    engine: Any
    origin: RankingOrigin
    lease: Any
    versions: tuple[Any, ...]


@dataclass(slots=True)
class _ManifestCheck:
    result: Future[str]
    completed: tuple[datetime, str] | None = None


class AppEngine:
    @property
    def rules(self):
        """Return the cooperatively frozen rules belonging to this engine."""
        return self._rules_owner.rules

    @property
    def _rules_source(self):
        """Keep the actual loader receipt inseparable from its owned root."""
        return self._rules_owner.source

    def _plain_ranking_rules(self):
        """Receive one detached rules/source pair after ownership and loader admission."""
        self._rules_owner.stamp(self.rules, self._rules_source)
        return self._rules_owner.plain()

    def __init__(
        self,
        settings: Settings,
        *,
        enable_journal: bool = True,
        enable_eddn: bool = True,
        clock: Callable[[], datetime] | None = None,
        background_writes: bool = False,
        journal_selection: profile.JournalSelection | None = None,
    ) -> None:
        """`background_writes` : les écritures de la fenêtre partent sans l'attendre (l'application) ; sinon elles
        sont attendues, erreurs comprises (tests, ligne de commande)."""
        self.settings = settings
        self._startup_options_lock = threading.Lock()
        self._startup_options_next = {
            key: startup_preferences.value_for(settings, key) for key in startup_preferences.OPTIONS
        }
        self._configuration_source_lock = threading.RLock()
        self._configuration_source_generation = 0
        initial_sources = (
            frozenset({"journal_dir"})
            if type(journal_selection) is profile.JournalSelection and journal_selection.settings is settings
            else frozenset()
        )
        self._configuration_source_receipt = session_configuration.SourceReceipt(self, settings, 0, initial_sources)
        self._journey_history = loops.JourneyHistory()
        self._mining_history = mining_loops.JournalHistory()
        self._combat_profiles = combat.LoadoutProfiles()
        self._guide_readers = GuideReaders()
        self._fleet_history = fleet_history.FleetHistory()
        self._role_initial_settings = settings
        self._role_lock = threading.RLock()
        self._role_refresh_lock = threading.Lock()
        self._role_retry_failures = 0
        self._role_retry_sequence = 0
        self._role_read_scope = threading.local()
        self._role_retry_not_before = 0.0
        self._role_retry_waiting_ranking = False
        self._role_snapshot: ship_role_reader.Snapshot | None = None
        self._role_legacy_profile: tuple[Any, ...] = (None, None, None, ())
        self._role_input_revision = 0
        self._role_received_revision = -1
        self._ranking_fleet_revision = 0
        self._role_database_revision = 0
        self._role_database_identity: tuple[int, int] | None = None
        self._role_generation_database: dict[int, int] = {0: 0}
        self._status_cache: tuple[datetime, dict[str, Any]] | None = None
        with rank_prose.capture_rules() as loaded_rules:
            original_rules = load_rules(settings.rules_file)
            original_source = loaded_rules.source_for(original_rules)
        self._rules_owner = rules_snapshot.RulesOwner(original_rules, original_source)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.enable_journal = enable_journal
        self.enable_eddn = enable_eddn and settings.eddn_enabled and not settings.offline_mode
        self.collecting = False
        self.other_collector: dict[str, Any] | None = None
        self._aside: tuple[bool, bool, str] | None = None  # en retrait : (journaux, EDDN, avertissement) voulus
        self._collection_lock = threading.Lock()  # la reprise de la collecte et l'arrêt ne se croisent pas
        self._rare_notifier_lock = threading.Lock()
        self.warnings: list[str] = []
        self.listeners: list[Listener] = []
        self.stop_event = threading.Event()
        self._shutdown_started = False
        self._heartbeat_stop = threading.Event()
        self._heartbeat_joinable = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        self._configuration_term_lock = threading.RLock()
        self._configuration_term_owner = object()
        self._configuration_term_generation = 0
        self._configuration_terms_code: str | None = None
        self._configuration_term_receipt: session_configuration.TermReceipt | None = None
        self._revisit_lock = threading.RLock()
        self._revisit_context: revisit_choices.RevisitContext | None = None
        self._revisit_settings: Settings | None = None
        self._revisit_facts_known = False
        self._revisit_admission: _RevisitAdmission | None = None
        self._revisit_policy_received = False
        self._revisit_policy: bool | None = None
        self.writer: Writer | None = None
        self.tailer: JournalTailer | None = None
        self.listener: Any = None
        self.snapshotter: Any = None
        self.threads: list[threading.Thread] = []
        self.live = LiveTracker(settings, self.rules, lambda: self.clock())  # l'horloge du moteur, même remplacée
        self.activities = candidate_engine.DEFAULT_ACTIVITIES  # relues en base juste après
        self.scheduler = Scheduler(
            clock=self.clock,
            offline=settings.offline_mode,
            on_run=self._job_done,
            on_start=self._job_started,
            record=self._record_job,
            ranking_observations=frozenset(
                (
                    "journaux",
                    CANDIDATE_REPROBE_TRIGGER,
                    CANDIDATE_MARKETS_TRIGGER,
                    "powerplay",
                    "listes",
                    "factions",
                    "enrichissement",
                )
            ),
        )
        self.started_at: datetime | None = None
        self.run_id: int | None = None
        self.journal_batches = 0
        self._merits_lock = threading.Lock()
        self._squadron_notice_lock = threading.Lock()
        self._published_membership: tuple[str, str] = ("", "")
        self._merits_revision = 0
        self._cache_committed_lock = threading.Lock()
        self._eddn_body_changes: set[int] | None = set()
        self._cache_committed_ground: set[int | None] = set()
        self._cache_committed_mining: set[int | None] = set()
        self._cache_committed_mining_overflow = False
        self._cache_committed_known = False
        self._cache_committed_overflow = False
        self._estimate_ship_lock = threading.Lock()
        self._estimate_ship: tuple[Any, ...] | None = None
        self._estimate_ship_revision = 0
        self._fleet_revision = 0
        self._advice_fleet_cache: tuple[Any, dict[str, Any]] | None = None
        self._rare_source_lock = threading.Lock()
        self._rare_eddn_watch = rare_eddn_watch.Registry()
        self._rare_source_revision = 0
        self._rare_personal_pending = 0
        self._rare_personal_revision = 0
        self._rare_personal_needs_derive = False
        self._rare_personal_failed = False
        self._rare_personal_failed_batches: set[object] = set()
        self._rare_personal_derive_failed = False
        self._rare_eddn_pending = 0
        self._rare_eddn_epoch = 0
        self._rare_eddn_failed = False
        self._rare_eddn_notify_event = threading.Event()
        self._rare_eddn_notifier: threading.Thread | None = None
        self._rare_market_selection_stamp: str | None = None
        self._rare_plan_source = "session"
        self._rare_plan_source_revision = 0
        self.last_candidates: dict[str, Any] | None = None
        self._last_ranking_publication_at: datetime | None = None
        self.mining_methods: frozenset[str] = settings.mining_methods
        # soute du vaisseau de minage réglée à la main (None : celle du vaisseau courant)
        self.mining_capacity: int | None = None
        self._job_conn: sqlite3.Connection | None = None
        self._job_conn_path: str | None = None
        self._ranking_origin: RankingOrigin | None = None
        self._ranking_baseline = None
        self._ranking_checkpoint_origin = None
        self._ranking_publication: ranking_admission.CommittedRanking | None = None
        self._advance_ranking_inputs()
        self._ranking_dated_barrier = object()
        self._ranking_dated_owners: weakref.WeakSet[_RankingDatedOwner] = weakref.WeakSet()
        # Configuration transitions revoke local and scheduled rankings. Source updates
        # use the independent writer timeline and may leave an honest dated result.
        self._local_inputs_revision = uuid4().hex
        self._candidate_record_attempt: tuple[Job, int, str] | None = None
        self._candidate_active_attempt: tuple[Job, int, str, int] | None = None
        self._priority_visit: navigation_trace.Visit | None = None
        self._archive_batch_done: threading.Event | None = None
        self._archive_next_pause = 0.0
        self._ranking_publication_attempt: tuple[Job, int, str, int] | None = None
        self._starter_data: tuple[sqlite3.Connection, str, tuple[tuple[str, Any], ...]] | None = None
        self._job_lock = threading.Lock()
        self._ranking_display_writer = DisplayWriter(settings.db_path)
        self._local_scope_authority = object()
        self._local_ranking = local_ranking_engine.Coordinator(
            self, max_slots=3, scope_authority=self._local_scope_authority
        )
        self._derivation_state_lock = threading.Lock()
        self._derivation_revision = 0
        self._derivation_pending = False
        self._derivation_confirming = False
        self._deriving = threading.Event()
        self._powerplay_lock = threading.Lock()
        self._powerplay_interest: int | None = None
        self.available_update: update.Release | None = None  # la version publiée plus récente que celle-ci (D170)
        self.update_history: update_checks.CheckState | None = None
        self._update_completed: tuple[datetime, str] | None = None
        self._manual_update_lock = threading.Lock()
        self._manual_update_thread: threading.Thread | None = None
        self.update_preparation = ""
        self._setup_lock = threading.Lock()
        self._prepare_lock = threading.Lock()
        self._prepare_thread: threading.Thread | None = None
        self._prepare_release: update.Release | None = None
        self._update_admission_lock = threading.Lock()
        self._manifest_in_flight: _ManifestCheck | None = None
        # systèmes à enrichir d'abord (fiche ouverte sans le corps de ses stations au sol), une fois par session
        self._enrich_lock = threading.Lock()
        self._enrich_pass_lock = threading.Lock()
        self._enrich_profile = self.settings.db_path
        self._enrich_first: list[tuple[int, str]] = []
        self._last_automatic_enrichment_was_prospect = False
        self._enrich_asked: set[int] = set()
        self._enrich_running: set[int] = set()  # en cours de relecture Spansh
        self._enrich_done: set[int] = set()  # relus pendant la session : ce qui manque encore n'y est pas
        # évaluations à l'instant des destinations que l'écran Ici cite (clé : système et réglages), gardées une minute
        self._fresh: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
        self._fresh_lock = threading.Lock()
        self._reference_override: str | None = None  # lieu de départ choisi, sinon la position du commandant
        self._retention_ok = True
        self._initial_import_active = False
        self.background_writes = background_writes
        self.outing_revision = 0
        self._writes = _WindowWrites(settings.db_path, self._write_failed, self._write_done)
        self._status_watcher: StatusWatcher | None = None  # `Status.json`, lu pour la facette « Au sol » (D215)
        # le guidage au sol (D220) : l'itinéraire (méta `ground:route`, lue à la première demande), tes dernières
        # lectures de `Status.json` (ta vitesse), la dernière arrivée (« Arrivé : … » pendant cinq secondes)
        self._route: guide.Route | None = None
        self._route_lock = threading.Lock()
        self._trail: tuple[SurfaceStatus, ...] = ()
        self._arrival: guide.Arrival | None = None
        # la portée des foreuses en direct (D229) : les positions de foreuse de la sortie en cours, relues au plus
        # toutes les RIGS_FRESH_SECONDS (la clé : système, corps, lancement de la sortie ; l'instant de la lecture)
        self._rigs: tuple[tuple[Any, ...], float, list[tuple[ground.Sample, str]]] | None = None
        self._rigs_lock = threading.Lock()
        # la dernière écriture de la fenêtre a échoué (libellé, erreur, instant) : dit en bannière jusqu'à la prochaine
        # écriture réussie ; le dossier des journaux manquait au lancement ; celui que tu as choisi depuis, lu au
        # prochain lancement
        self.write_failure: dict[str, Any] | None = None
        self.journal_missing = False
        self.journal_choice: str | None = None
        # listes des filtres de la dernière table de candidats : coûteuses à extraire (1,4 s sur une base réelle),
        # elles ne changent qu'avec une nouvelle table
        self._choices_cache: tuple[tuple[Any, ...], dict[str, Any]] | None = None
        # Strategy and Discord share the retry time for an unknown faction spelling.
        self._faction_misses: dict[str, float] = {}
        self._commander: tuple[float, str | None] | None = (
            None  # (instant de lecture, nom) : relu au plus une fois par minute
        )
        self._strategy_view: dict[str, Any] | None = None
        self._strategy_history = strategy_engine.PastCycleHistory()
        self._strategy_at: tuple[float, str] | None = None  # (instant monotone, cycle) du dernier tableau de bord
        # le dernier bilan de chaque période et son rapport (`recap`) : (instant monotone, résultat)
        self._recap_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._recap_profiles: dict[str, tuple[int, daily_report.Profile]] = {}
        self._recap_lock = threading.Lock()
        self._recap_generation = 0
        self._recap_serial = 0
        # Explicit requests remain in this session and are bound to the original webhook and thread.
        self._force_reports: dict[str, tuple[str, str, str]] = {}
        self._report_request_outcomes: dict[str, str] = {}
        self._force_lock = threading.Lock()
        self._discord_orphan_not_before: datetime | None = None
        self._discord_orphan_marker: str | None = None
        self._auto_errors: dict[str, str] = {}  # envois ratés au dernier passage, par webhook, pour l'onglet Réglages

    # --- cycle de vie -----------------------------------------------------------------------------------

    def subscribe(self, listener: Listener) -> None:
        self.listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        self.listeners = [item for item in self.listeners if item is not listener]

    def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if _recap_source_event(kind, payload):
            self.forget_recap()
        with self._rare_source_lock:
            changed = rare_source_event(kind, payload)
            if kind == "market_selection":
                choice = payload.get("selection")
                stamp = choice.get("stamp") if isinstance(choice, Mapping) else None
                if isinstance(stamp, str) and len(stamp) <= 128 and market_selection.accepts_stamp(stamp, None):
                    changed = stamp != self._rare_market_selection_stamp
                    self._rare_market_selection_stamp = stamp
                else:
                    changed = True
            if changed:
                self._rare_source_revision += 1
                self._rare_eddn_watch.retire()
        for listener in list(self.listeners):
            try:
                listener(kind, payload)
            except RuntimeError:
                # Récepteur Qt déjà détruit : on le retire sans bruit.
                self.unsubscribe(listener)
            except Exception:  # noqa: BLE001 - un abonné défaillant ne doit pas arrêter le moteur
                log.exception("abonné en erreur sur %s", kind)

    def _rare_eddn_dispatch(self) -> None:
        """Publish coalesced state changes away from the EDDN and Writer threads."""
        try:
            while True:
                self._rare_eddn_notify_event.wait()
                self._rare_eddn_notify_event.clear()
                if self.stop_event.is_set():
                    return
                self._emit("rare_eddn", {})
        except BaseException:  # noqa: BLE001 - a lost notifier cannot reopen an old admission
            with self._rare_source_lock:
                self._rare_eddn_failed = True
            log.exception("Rare EDDN admission notification failed")

    def _ensure_rare_notifier(self, writer: Writer) -> bool:
        """Start the admission notifier without taking the collection lock."""
        with self._rare_notifier_lock:
            with self._rare_source_lock:
                if self.writer is not writer or self.stop_event.is_set():
                    return False
                if self._rare_eddn_failed:
                    return True
            if self._rare_eddn_notifier is None:
                try:
                    notifier = threading.Thread(target=self._rare_eddn_dispatch, name="emerit-rare-eddn", daemon=True)
                    notifier.start()
                except Exception:  # noqa: BLE001 - keep collecting with rare admissions permanently closed
                    with self._rare_source_lock:
                        if self.writer is not writer or self.stop_event.is_set():
                            return False
                        self._rare_eddn_failed = True
                    log.exception("Rare EDDN admission notifier could not start")
                    return True
                self._rare_eddn_notifier = notifier
            return True

    def _rare_eddn_begin(
        self, writer: Writer, *, impact: PpBatchImpact | None = None
    ) -> Callable[[bool | None], None] | None:
        """Fence rare admissions before one Powerplay EDDN batch can enter the writer."""
        if not self._ensure_rare_notifier(writer):
            return None
        with self._rare_source_lock:
            if self.writer is not writer or self.stop_event.is_set() or self._rare_eddn_failed:
                return None
            impact_admitted = type(impact) is PpBatchImpact and impact.claim()
            if self._rare_eddn_pending >= RARE_EDDN_MAX_PENDING or self._rare_eddn_epoch >= RARE_EDDN_MAX_EPOCH - 1:
                self._rare_eddn_failed = True
                notify = True
                admitted = False
            else:
                notify = self._rare_eddn_pending == 0
                self._rare_eddn_pending += 1
                self._rare_eddn_epoch += 1
                admitted = True
        if notify:
            self._rare_eddn_notify_event.set()
        if not admitted:
            return None
        done = False

        def terminal(committed: bool | None) -> None:
            nonlocal done
            with self._rare_source_lock:
                if done:
                    return
                done = True
                self._rare_eddn_pending -= 1
                if self._rare_eddn_epoch >= RARE_EDDN_MAX_EPOCH:
                    self._rare_eddn_failed = True
                else:
                    self._rare_eddn_epoch += 1
                if committed is None or self.writer is not writer:
                    self._rare_eddn_failed = True
                elif committed and not (impact_admitted and impact.unchanged):
                    self._rare_source_revision += 1
                    self._rare_eddn_watch.retire()
                notify_terminal = self._rare_eddn_pending == 0 or self._rare_eddn_failed
            if notify_terminal:
                self._rare_eddn_notify_event.set()

        return terminal

    def _rare_promote_pending(self, count: int) -> bool:
        """Promote reservations while holding the rare source/action lock."""
        if count <= 0:
            return False
        notify = self._rare_eddn_pending == 0
        self._rare_eddn_pending += count
        if self._rare_eddn_pending > RARE_EDDN_MAX_PENDING or self._rare_eddn_epoch + count >= RARE_EDDN_MAX_EPOCH:
            self._rare_eddn_failed = True
            self._rare_eddn_epoch = RARE_EDDN_MAX_EPOCH
            return True
        self._rare_eddn_epoch += count
        return notify

    @staticmethod
    def _rare_eddn_failed_terminal(_committed: bool | None) -> None:
        """Keep collecting after rare admission failed, without reopening it."""

    def _rare_eddn_data_begin(
        self,
        writer: Writer,
        *,
        scope: rare_eddn_watch.Scope,
        impact: PpBatchImpact | rare_eddn_watch.CommodityImpact | None = None,
    ) -> Callable[[bool | None], None] | None:
        """Reserve one non-PP EDDN batch before it can enter Writer."""
        if not self._ensure_rare_notifier(writer):
            return None
        notify = False
        with self._rare_source_lock:
            if self.writer is not writer or self.stop_event.is_set():
                return None
            if self._rare_eddn_failed:
                return self._rare_eddn_failed_terminal
            try:
                ticket, promoted, _overflow = self._rare_eddn_watch.reserve(scope)
                impact_admitted = type(impact) in (PpBatchImpact, rare_eddn_watch.CommodityImpact) and impact.claim()
                if promoted:
                    notify = self._rare_promote_pending(1)
            except Exception:  # noqa: BLE001 - a broken/saturated watch must not stop collection
                self._rare_eddn_failed = True
                self._rare_eddn_notify_event.set()
                return self._rare_eddn_failed_terminal
        if notify:
            self._rare_eddn_notify_event.set()
        done = False

        def terminal(committed: bool | None) -> None:
            nonlocal done
            with self._rare_source_lock:
                if done:
                    return
                done = True
                try:
                    promoted_now = self._rare_eddn_watch.finish(ticket)
                except Exception:  # noqa: BLE001 - never reopen admission after a lost terminal
                    self._rare_eddn_failed = True
                    promoted_now = None
                if promoted_now is None:
                    self._rare_eddn_failed = True
                if promoted_now:
                    self._rare_eddn_pending -= 1
                    if self._rare_eddn_pending < 0:
                        self._rare_eddn_failed = True
                    if self._rare_eddn_epoch >= RARE_EDDN_MAX_EPOCH:
                        self._rare_eddn_failed = True
                    else:
                        self._rare_eddn_epoch += 1
                if committed is None or self.writer is not writer:
                    self._rare_eddn_failed = True
                elif promoted_now and committed and not (impact_admitted and impact.unchanged):
                    self._rare_source_revision += 1
                    self._rare_eddn_watch.retire()
                notify_terminal = self._rare_eddn_failed or (promoted_now and self._rare_eddn_pending == 0)
            if notify_terminal:
                self._rare_eddn_notify_event.set()

        return terminal

    def _rare_journal_begin(
        self, rows: Sequence[EventRow], batch_token: object | None = None
    ) -> Callable[[bool | None], None] | None:
        """Fence personal observations before their journal batch can be submitted."""
        from emerit import rare_local

        if not any(
            row.event in rare_local.EVENTS or row.event in {"CarrierJump", "ClearSavedGame", "NewCommander"}
            for row in rows
        ):
            return None
        token = batch_token if batch_token is not None else object()
        writer = self.writer
        if writer is None or not self._ensure_rare_notifier(writer):
            with self._rare_source_lock:
                self._rare_personal_failed = True
                self._rare_personal_revision += 1
                self._rare_source_revision += 1
                self._rare_eddn_watch.retire()
            self._rare_eddn_notify_event.set()
            return None
        with self._rare_source_lock:
            self._rare_personal_pending += 1
            self._rare_personal_revision += 1
            self._rare_source_revision += 1
            self._rare_eddn_watch.retire()
        self._rare_eddn_notify_event.set()
        done = False

        def terminal(committed: bool | None) -> None:
            nonlocal done
            with self._rare_source_lock:
                if done:
                    return
                done = True
                self._rare_personal_pending -= 1
                self._rare_personal_revision += 1
                if self.writer is not writer:
                    self._rare_personal_failed = True
                elif committed is True:
                    self._rare_personal_failed_batches.discard(token)
                    self._rare_personal_needs_derive = True
                elif (
                    token in self._rare_personal_failed_batches
                    or len(self._rare_personal_failed_batches) < RARE_EDDN_MAX_PENDING
                ):
                    # A refused queue entry and an accepted operation rolled back by Writer
                    # both report False. Keep the exact PendingFile fenced until it commits.
                    self._rare_personal_failed_batches.add(token)
                else:
                    self._rare_personal_failed = True
                self._rare_source_revision += 1
                self._rare_eddn_watch.retire()
            self._rare_eddn_notify_event.set()
            if committed is True and self.settings.jobs_enabled and not self.stop_event.is_set():
                self._request_safely("derive", "journaux", DERIVE_DELAY)

        return terminal

    @property
    def rare_personal_receipt_state(self) -> dict[str, Any]:
        """Capture the personal journal fence without reading the database."""
        with self._rare_source_lock:
            return {
                "source_revision": self._rare_source_revision,
                "personal_revision": self._rare_personal_revision,
                "ready": not (
                    self._rare_personal_pending
                    or self._rare_personal_needs_derive
                    or self._rare_personal_failed
                    or self._rare_personal_failed_batches
                    or self._rare_personal_derive_failed
                ),
            }

    @property
    def rare_personal_state(self) -> str:
        """Report personal journal admission independently of EDDN."""
        with self._rare_source_lock:
            if self._rare_personal_failed or self._rare_personal_failed_batches or self._rare_personal_derive_failed:
                return "error"
            return "pending" if self._rare_personal_pending or self._rare_personal_needs_derive else "ready"

    def _rare_personal_derivation_error(self) -> None:
        """Keep a committed journal fenced if its derivation could not complete."""
        with self._rare_source_lock:
            if not self._rare_personal_needs_derive:
                return
            self._rare_personal_derive_failed = True
            self._rare_personal_revision += 1
            self._rare_source_revision += 1
            self._rare_eddn_watch.retire()
        self._rare_eddn_notify_event.set()

    def _rare_local_snapshot_begin(self, writer: Writer) -> Callable[[bool | None], None] | None:
        """Fence the global discovery window before a local snapshot is queued."""
        try:
            return self._rare_eddn_data_begin(writer, scope=rare_eddn_watch.Scope.receive(unknown=True))
        except Exception:  # noqa: BLE001 - a rare-only failure must not lose the local observation
            with self._rare_source_lock:
                if self.writer is not writer or self.stop_event.is_set():
                    return None
                self._rare_eddn_failed = True
            self._rare_eddn_notify_event.set()
            log.exception("Rare local snapshot reservation failed")
            return self._rare_eddn_failed_terminal

    def _rare_eddn_listener_begin(
        self,
        writer: Writer,
        *,
        scope: rare_eddn_watch.Scope,
        impact: PpBatchImpact | rare_eddn_watch.CommodityImpact | None = None,
    ) -> Callable[[bool | None], None] | None:
        """Keep EDDN writes after an unexpected rare-only reservation failure."""
        try:
            return self._rare_eddn_data_begin(writer, scope=scope, impact=impact)
        except Exception:  # noqa: BLE001 - close rare admission but do not drop the business observation
            with self._rare_source_lock:
                if self.writer is not writer or self.stop_event.is_set():
                    return None
                self._rare_eddn_failed = True
            self._rare_eddn_notify_event.set()
            log.exception("Rare EDDN input reservation failed")
            return self._rare_eddn_failed_terminal

    def _rare_register_dependencies(self, recorder: rare_eddn_watch.DependencyRecorder, address: int) -> None:
        """Register one provisional snapshot before checking its data version."""
        receipt = recorder.freeze()
        if receipt.target_system != address:
            receipt = rare_eddn_watch.Dependencies(frozenset(), frozenset(), False)
        with self._rare_source_lock:
            try:
                promoted = self._rare_eddn_watch.register(receipt)
                notify = self._rare_promote_pending(len(promoted))
            except Exception:  # noqa: BLE001 - an incomplete reservation cannot reopen admission
                self._rare_eddn_failed = True
                notify = True
        if notify:
            self._rare_eddn_notify_event.set()

    @property
    def rare_eddn_state(self) -> str:
        """Expose only the global admission state, without any received payload."""
        with self._rare_source_lock:
            return "error" if self._rare_eddn_failed else "pending" if self._rare_eddn_pending else "ready"

    def rare_eddn_action_admitted(self, stamp: tuple[Any, ...]) -> bool:
        """Order a final action admission against the start of an EDDN batch."""
        with self._rare_source_lock:
            return (
                not self._rare_eddn_failed
                and (
                    (
                        self._rare_plan_source == "role"
                        and len(stamp) == 11
                        and isinstance(stamp[7], tuple)
                        and len(stamp[7]) == 2
                        and stamp[7][0] == "role"
                    )
                    or (
                        not self._rare_personal_failed
                        and not self._rare_personal_failed_batches
                        and not self._rare_personal_pending
                        and not self._rare_personal_needs_derive
                    )
                )
                and self._rare_eddn_pending == 0
                and bool(stamp)
                and stamp[-1] == (self._rare_eddn_epoch, 0, False)
            )

    def start(self) -> None:
        self._starter_data = None
        # Bridge the handoff to the engine's own job connection without a replacement gap.
        guard = db.connect_initialized(self.settings.db_path)
        try:
            with closing(guard):
                self._start_prepared()
        except BaseException as exc:
            try:
                self.stop()
            except BaseException as cleanup:
                exc.add_note(f"Engine cleanup failed: {type(cleanup).__name__}")
            raise

    def _start_prepared(self) -> None:
        self.started_at = self.clock()
        other = lock.other_collector(self.settings.data_dir, now=self.clock())
        if other is not None and (self.enable_journal or self.enable_eddn):
            self.other_collector = other
            warning = (
                f"un autre collecteur tourne (PID {other.get('pid')}, {other.get('role')}) :"
                " cette fenêtre n'écoute ni les journaux ni EDDN"
            )
            log.warning("%s ; elle reprendra la collecte dès qu'il s'arrête", warning)
            self.warnings.append(warning)
            self._aside = (self.enable_journal, self.enable_eddn, warning)
            self.enable_journal = False
            self.enable_eddn = False
        if self.enable_journal and not self.settings.journal_dir.is_dir():
            self.warnings.append(f"dossier des journaux introuvable : {self.settings.journal_dir}")
            self.enable_journal = False
            self.journal_missing = True
        self.collecting = self.enable_journal or self.enable_eddn
        if self.collecting:  # battement posé tout de suite : un second lancement le verra sans attendre
            lock.write_heartbeat(self.settings.data_dir, "app", now=self.clock())
        try:
            conn = self._read()
        except FileNotFoundError:
            conn = None
        if conn is not None:
            try:
                self.live.seed_from_database(conn)
            except sqlite3.Error:
                log.warning("amorçage du suivi temps réel impossible", exc_info=True)
            finally:
                conn.close()
        if self.settings.journal_dir.is_dir():
            # la dernière ligne écrite par le jeu, retenue ou non : elle date la session de jeu (décision 14)
            self.live.saw(last_timestamp(self.settings.journal_dir))
        with self._job_lock:
            conn = self._connection()
            starter_data = self._capture_starter_data(conn)
            self._published_membership = self._membership_receipt(conn)
            self._retention_ok = repo.get_meta(conn, RETENTION_META_KEY) == RETENTION_SIGNATURE
            self.activities = repo.chosen_activities(conn, candidate_engine.DEFAULT_ACTIVITIES)
            stored = repo.get_meta(conn, METHODS_META_KEY)
            if stored:
                try:
                    self.mining_methods = parse_methods(stored, self.settings.mining_methods)
                except ValueError:
                    log.warning("méthodes de minage mémorisées illisibles : %s", stored)
            stored_power = repo.get_meta(conn, POWER_META_KEY)
            if stored_power and stored_power != self.settings.power:
                self._apply_power(stored_power, window_choice=True)
            elif not self.settings.power:  # ni configurée ni choisie : les journaux la disent peut-être (D163)
                detected = profile.resolve_power(self.settings, None)
                if detected:
                    self._apply_power(detected)
                    log.info("puissance lue dans les journaux : %s", detected)
            stored_capacity = repo.get_meta(conn, repo.MINING_CAPACITY_META_KEY)
            if stored_capacity and stored_capacity.isdigit() and int(stored_capacity) > 0:
                self.mining_capacity = int(stored_capacity)
            stored_pad = repo.get_meta(conn, PAD_META_KEY)
            if stored_pad in PAD_RANK and stored_pad != self.settings.required_pad:
                self._apply_pad(str(stored_pad), window_choice=True)
            override = repo.get_meta(conn, f"ui:{REFERENCE_UI_KEY}")
            self._reference_override = override.strip() or None if override else None
            # un dossier des journaux choisi dans la fenêtre et pas encore lu (il l'est au lancement de la fenêtre)
            chosen = profile.stored_journal_dir(conn)
            self.journal_choice = str(chosen) if chosen is not None and chosen != self.settings.journal_dir else None
            # une fois ta puissance connue (elle décide de l'effet de chaque vente et du bonus retiré) : la loi des
            # ventes, pour que la dernière vente rejouée au démarrage attende ce que le score attend
            self._refresh_sale_law(conn)
        self._register_jobs()
        # la collecte part une fois les tâches déclarées : ses premiers événements demandent la dérivation, et une
        # demande sur une tâche inconnue tuait le fil des journaux au démarrage (course vue sous charge, 26/09/2026)
        if self.collecting:
            self._start_collection()
        elif self._aside is not None:
            # Recheck the previous collector: a recent heartbeat can belong to a process that exited.
            watch = threading.Thread(target=self._takeover_loop, name="emerit-takeover", daemon=True)
            watch.start()
            self.threads.append(watch)
        if self.settings.jobs_enabled:
            self.scheduler.start()
        if starter_data is not None and self._starter_data_matches(starter_data):
            self._starter_data = starter_data
        self._emit("started", {"collecting": self.collecting, "warnings": list(self.warnings)})

    def _takeover_loop(self) -> None:
        while not self.stop_event.wait(TAKEOVER_SECONDS):
            try:
                if self.take_over_if_free():
                    return
            except Exception:  # noqa: BLE001 - la veille continue : une reprise ratée se retente au tour suivant
                log.exception("reprise de la collecte impossible")

    def take_over_if_free(self) -> bool:
        """Une fenêtre en retrait reprend la collecte quand la voie est libre (l'autre collecteur s'est arrêté, ou son
        battement a vieilli) : journaux et EDDN tels que voulus au lancement, battement posé, bannière retirée. Vrai si
        elle collecte désormais."""
        with self._collection_lock:
            if self._aside is None or self.stop_event.is_set():
                return self.collecting
            other = lock.other_collector(self.settings.data_dir, now=self.clock())
            if other is not None:
                self.other_collector = other
                return False
            journal, eddn, warning = self._aside
            previous = self.other_collector or {}
            self._aside = None
            self.other_collector = None
            if warning in self.warnings:
                self.warnings.remove(warning)
            self.enable_journal = journal
            self.enable_eddn = eddn
            if self.enable_journal and not self.settings.journal_dir.is_dir():
                self.warnings.append(f"dossier des journaux introuvable : {self.settings.journal_dir}")
                self.enable_journal = False
                self.journal_missing = True
            self.collecting = self.enable_journal or self.enable_eddn
            if not self.collecting:
                return False
            log.info(
                "l'autre collecteur (PID %s) ne tourne plus : cette fenêtre reprend la collecte", previous.get("pid")
            )
            lock.write_heartbeat(self.settings.data_dir, "app", now=self.clock())
            self._start_collection()
        self._emit("started", {"collecting": True, "warnings": list(self.warnings), "took_over": True})
        return True

    def _start_collection(self) -> None:
        from emerit.journal.market_snapshot import MarketSnapshotter

        writer = start_writer(self.settings)
        with self._rare_source_lock:
            self.writer = writer

        initial_marker = None

        def begin(conn: sqlite3.Connection) -> None:
            nonlocal initial_marker
            self.run_id = repo.begin_run(conn, __version__, self.settings.describe())
            if self.enable_journal:
                self._retention_ok = repo.get_meta(conn, RETENTION_META_KEY) == RETENTION_SIGNATURE
                initial_marker = begin_initial_import(conn, self.settings)

        run_receipt = self.writer.submit_receipt(begin)
        # les lettres des gisements au sol d'une base qui n'en gardait pas encore (schéma 47) : gardées telles que la
        # facette les montrait, avant le premier lot des journaux (D232)
        rhino = self.rules.rhino
        self.writer.submit(repo.freeze_all_ground_letters, rhino.deposit_radius_m, rhino.rig_range_m)
        self.writer.barrier(30.0)
        lock.write_heartbeat(self.settings.data_dir, "app", now=self.clock())
        heartbeat = threading.Thread(target=self._heartbeat_loop, name="emerit-heartbeat", daemon=True)
        try:
            self._heartbeat_thread = heartbeat
            heartbeat.start()
            self._heartbeat_joinable.set()
        except BaseException:
            if _never_started(heartbeat):
                self._heartbeat_thread = None
            raise
        if self.enable_journal:
            self.snapshotter = MarketSnapshotter(
                self.settings.journal_dir, self.writer, reserve_snapshot=self._rare_local_snapshot_begin
            )
            self.snapshotter.capture(trigger="startup")
            self.tailer = JournalTailer(
                self.settings,
                self.writer,
                self.snapshotter,
                self.stop_event,
                on_rows=self._on_rows,
                on_committed=self._on_fleet_committed,
                reserve_journal=self._rare_journal_begin,
                on_seen=self._on_seen,
                rules=self.rules,
                clock=self.clock,
            )
            self.tailer.load_state()
            initial_import = run_receipt.wait(0) and initial_marker is not None
            self._initial_import_active = initial_import
            thread = threading.Thread(
                target=self.tailer.run,
                args=(lambda: self._finish_journal_import(initial_marker),) if initial_import else (),
                name="emerit-journal",
                daemon=True,
            )
            thread.start()
            self.threads.append(thread)
            if not self._retention_ok and not initial_import:
                self.scheduler.request("rescan", trigger="relecture")
        if self.enable_eddn:
            from emerit.eddn.listener import EddnListener

            self.listener = EddnListener(
                self.settings,
                self.writer,
                self.stop_event,
                rare_pp_begin=self._rare_eddn_begin,
                rare_data_begin=self._rare_eddn_listener_begin,
                body_committed=self._eddn_body_committed,
            )
            self.listener.start()
            self.threads.append(self.listener)

    def stop(self) -> None:
        """Arrête la collecte et les tâches. Une tâche en cours voit l'arrêt à sa prochaine requête (`net.Cancelled`) ;
        elle n'est attendue que `STOP_JOB_WAIT` secondes, son fil (un démon) partant ensuite avec le processus, et
        SQLite défait ce qu'elle n'avait pas validé. Jusqu'au 6 octobre 2026 (D218), l'arrêt l'attendait jusqu'au bout :
        la fermeture prenait une bonne minute pendant une vérification de mise à jour (102 s), plusieurs pendant une
        tâche Powerplay (cent fiches Spansh)."""
        with self._rare_source_lock:
            if self._shutdown_started:
                return
            self._shutdown_started = True
            self.stop_event.set()
        self._starter_data = None
        self._guide_readers.close()
        self._local_ranking.begin_shutdown()
        self._rare_eddn_notify_event.set()
        with self._rare_notifier_lock:
            notifier = self._rare_eddn_notifier
        if notifier is not None and notifier is not threading.current_thread():
            notifier.join(timeout=0.2)
        self._advance_ranking_inputs()
        self._rules_owner.close()
        jobs_deadline = time.monotonic() + STOP_JOB_WAIT
        jobs_stopped = self.scheduler.stop(timeout=STOP_JOB_WAIT)
        with self._collection_lock:  # une reprise en cours finit de poser ses fils avant qu'on les attende
            threads = list(self.threads)
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=30.0)
        if self.writer is not None:
            threads.append(self.writer)
            if self.run_id is not None:
                self.writer.submit(repo.end_run, self.run_id, None)
            self.writer.stop(timeout=300.0)
            with self._rare_source_lock:
                self.writer = None
        window_writer = self._writes.stop(timeout=60.0, final=True)
        if window_writer is not None:
            threads.append(window_writer)
        with self._manual_update_lock:
            if self._manual_update_thread is not None:
                threads.append(self._manual_update_thread)
        with self._prepare_lock:
            if self._prepare_thread is not None:
                threads.append(self._prepare_thread)
        draining = [thread for thread in threads if thread.is_alive()]
        remaining = max(0.0, jobs_deadline - time.monotonic())
        heartbeat_ready = self._heartbeat_thread is None or self._heartbeat_joinable.is_set()
        if jobs_stopped and not draining and heartbeat_ready and self._job_lock.acquire(timeout=remaining):
            self._close_job_writer_and_release()
        else:
            running = ", ".join(job.name for job in self.scheduler.jobs if job.running) or "?"
            log.info("arrêt : la tâche %s tourne encore, fermeture différée", running)
            threading.Thread(
                target=self._await_job_shutdown, args=(draining,), name="emerit-jobs-close", daemon=True
            ).start()
        self._emit("stopped", {})

    def _await_job_shutdown(self, draining: list[threading.Thread]) -> None:
        """Retain collection ownership until the final writer and scheduler callbacks finish."""
        for thread in draining:
            thread.join()
        if not self.scheduler.stop(timeout=None):
            return
        if self._heartbeat_thread is not None:
            # An interrupted start may still be between registration and target entry.
            self._heartbeat_joinable.wait()
        self._job_lock.acquire()
        self._close_job_writer_and_release()

    def _close_job_writer_and_release(self) -> None:
        """Called with the job lock held and the scheduler stopped."""
        try:
            self._local_ranking.finish_shutdown_locked()
            self._close_job_writer()
            self._ranking_display_writer.close()
            self._heartbeat_stop.set()
            if self._heartbeat_thread is not None:
                self._heartbeat_thread.join()
            if self.collecting:
                lock.release(self.settings.data_dir)
        finally:
            self._job_lock.release()

    def _close_job_writer(self) -> None:
        """Release the owned connection and its ranking receipts under the job lock."""
        if self._job_conn is None:
            return
        if self._ranking_origin is not None:
            self._ranking_origin.invalidate()
            self._ranking_origin = None
            self._ranking_publication = None
            self._ranking_baseline = None
            self._ranking_checkpoint_origin = None
            self._advance_ranking_inputs()
        self._job_conn.close()
        self._job_conn = None
        self._job_conn_path = None

    def _heartbeat_loop(self) -> None:
        self._heartbeat_joinable.set()
        while not self._heartbeat_stop.wait(HEARTBEAT_SECONDS):
            try:
                now = self.clock()
                if self._shutdown_started:
                    owner = lock.read_heartbeat(self.settings.data_dir)
                    if owner is None or owner.get("pid") != os.getpid():
                        return
                lock.write_heartbeat(self.settings.data_dir, "app", now=now)
            except OSError:
                log.warning("battement de cœur impossible à écrire")

    # --- journaux en temps réel -------------------------------------------------------------------------

    def _eddn_body_committed(self, address: int) -> None:
        """Coalesce public body receipts without waking the window for every scan."""
        with self._cache_committed_lock:
            if self._eddn_body_changes is not None:
                self._eddn_body_changes.add(address)
                if len(self._eddn_body_changes) > CACHE_JOURNAL_HINT_MAX:
                    self._eddn_body_changes = None

    def take_body_changes(self) -> set[int] | None:
        """None requests a survey-only refresh on overflow, an empty set means no receipts."""
        with self._cache_committed_lock:
            changes, self._eddn_body_changes = self._eddn_body_changes, set()
            return changes

    def _cache_rows_committed(self, rows: Sequence[EventRow]) -> None:
        """Retain bounded source identities only from the Writer's successful callback."""
        if not rows:
            return
        with self._cache_committed_lock:
            self._cache_committed_known = True
            for row in rows:
                if row.event in MARKET_LOCAL_EVENTS and not self._cache_committed_mining_overflow:
                    address = row.system_address if type(row.system_address) is int and row.system_address > 0 else None
                    self._cache_committed_mining.add(address)
                    if len(self._cache_committed_mining) >= CACHE_JOURNAL_HINT_MAX:
                        self._cache_committed_mining.clear()
                        self._cache_committed_mining_overflow = True
                if row.event not in GROUND_EVENTS:
                    continue
                address = row.system_address if type(row.system_address) is int and row.system_address > 0 else None
                self._cache_committed_ground.add(address)
                if len(self._cache_committed_ground) >= CACHE_JOURNAL_HINT_MAX:
                    self._cache_committed_ground.clear()
                    self._cache_committed_overflow = True
                    self._cache_committed_mining_overflow = True
                    break

    def _on_rows(self, rows: list[EventRow]) -> None:
        previous_powerplay = self._powerplay_live_address(self.clock())
        self.journal_batches += 1
        changed = self.live.feed_rows(rows)
        changes: dict[int | None, set[str]] = {None: set(CACHE_JOURNAL_DOMAINS)}
        for row in rows:
            address = row.system_address if type(row.system_address) is int and row.system_address > 0 else None
            domains: set[str] = set()
            if row.event in MARKET_LOCAL_EVENTS:
                domains.add("markets:here")
            if row.event in GROUND_EVENTS:
                domains.add("ground:survey")
            if row.event in {"MarketBuy", "MarketSell"}:
                domains.add("markets:here")
            if row.event in {"Market", "Docked", "Location"}:
                domains.update(("markets:here", "markets:around"))
                if row.event == "Market":
                    domains.add("ground:survey")  # The ground form also shows received market prices.
            if row.event in {
                "Location",
                "FSDJump",
                "CarrierJump",
                "Powerplay",
                "PowerplayMerits",
                "PowerplayRank",
                "PowerplayJoin",
                "PowerplayLeave",
                "PowerplayDefect",
            }:
                domains.add("powerplay")
            if domains:
                changes.setdefault(address, set()).update(domains)
            if len(changes) > CACHE_JOURNAL_HINT_MAX:
                break
        # Only source domains and public system identities cross this boundary.
        # Missing/oversized hints deliberately retain the UI's conservative path.
        cache_changes = (
            tuple(
                (address, tuple(sorted(domains)))
                for address, domains in sorted(changes.items(), key=lambda item: item[0] or 0)
            )
            if len(changes) <= CACHE_JOURNAL_HINT_MAX
            else None
        )
        self._emit("journal", {"rows": len(rows), "batches": self.journal_batches, "cache_changes": cache_changes})
        if changed:
            self._emit("live", self.live.snapshot(self.clock()))
            self.scheduler.request("derive", trigger="journaux", delay=DERIVE_DELAY)
        grounded = {row.system_address for row in rows if row.event in GROUND_EVENTS and row.system_address is not None}
        for address in grounded:
            # une récolte, une capture, une sortie du Rhino (D229), un corps sondé ou scanné (D235) : la facette « Au
            # sol » de ce système se refait une fois le lot écrit, et les foreuses de la sortie se relisent
            with self._rigs_lock:
                self._rigs = None
            self._emit("ground", {"system_address": int(address), "journal": True})
        if any(row.event == "LoadGame" and self._recent(row.timestamp) for row in rows):
            # une session de jeu commence : les prix de la session, si le dernier passage a plus d'une demi-heure ;
            # un LoadGame rejoué depuis d'anciens journaux (premier lancement, longue absence) n'en est pas une
            self._request_safely("markets", "session", SESSION_MARKETS_DELAY)
            self._request_powerplay_interest()
        elif self._powerplay_live_address(self.clock()) != previous_powerplay:
            self._request_powerplay_interest()

    def activity_snapshot(self) -> Any:
        """Read the received activity projection in memory, independently of the guide."""
        return self.live.activity_snapshot()

    def _on_seen(self, stamp: str) -> None:
        """Un lot de journal lu, retenu ou non : sa dernière ligne date la session de jeu (écran d'ouverture)."""
        previous_powerplay = self._powerplay_live_address(self.clock())
        if self.live.saw(stamp):
            self._emit("journal_seen", {"at": stamp})
            if self._powerplay_live_address(self.clock()) != previous_powerplay:
                self._request_powerplay_interest()

    def _recent(self, stamp: str) -> bool:
        """Un horodatage de journal à moins de SESSION_WINDOW de l'horloge : un événement vécu, pas rejoué."""
        try:
            moment = parse_timestamp(stamp)
        except ValueError:
            return False
        return abs(self.clock() - moment) <= SESSION_WINDOW

    # --- tâches ----------------------------------------------------------------------------------------------

    def _connection(self) -> sqlite3.Connection:
        """Connexion d'écriture des tâches, ouverte dans le thread de l'ordonnanceur ; à utiliser sous `_job_lock`."""
        if self._job_conn is None:
            if self.stop_event.is_set():
                raise JobDeferred(timedelta(0))
            if self._ranking_origin is not None:
                self._ranking_origin.invalidate()
                self._ranking_origin = None
                self._ranking_publication = None
                self._advance_ranking_inputs()
            path = self.settings.db_path
            self._job_conn = db.connect(path, check_same_thread=False)
            self._job_conn_path = str(path)
            self._job_conn.execute("PRAGMA busy_timeout=60000")
            if self._ranking_display_writer.path == path:
                self._job_conn._ranking_display_writer = self._ranking_display_writer
        return self._job_conn

    def _starter_data_matches(self, snapshot: tuple[sqlite3.Connection, str, tuple[tuple[str, Any], ...]]) -> bool:
        """Qualify a recorded connection and its captured opening argument using RAM only."""
        conn, path, _markers = snapshot
        return (
            not self.stop_event.is_set()
            and self._job_conn is conn
            and self._job_conn_path == path == str(self.settings.db_path)
        )

    def _capture_starter_data(
        self, conn: sqlite3.Connection
    ) -> tuple[sqlite3.Connection, str, tuple[tuple[str, Any], ...]] | None:
        """Read the two raw marker keys once on the already owned startup connection."""
        path = self._job_conn_path
        if path is None:
            return None
        candidate = (conn, path, ())
        if not self._starter_data_matches(candidate):
            return None
        keys = (seed.INSTALLED_META_KEY, seed.DECLINED_META_KEY)
        try:
            rows = conn.execute("SELECT key, value FROM meta WHERE key IN (?, ?)", keys).fetchall()
            markers = tuple((row[0], row[1]) for row in rows if len(row) == 2)
            if (
                len(rows) != len(markers)
                or len(markers) > 2
                or len({key for key, _value in markers}) != len(markers)
                or any(
                    type(key) is not str or key not in keys or type(value) not in (str, bytes, int, float, type(None))
                    for key, value in markers
                )
            ):
                return None
        except Exception:  # noqa: BLE001 - informational failure must not turn unknown into an empty record
            return None
        candidate = (conn, path, markers)
        return candidate if self._starter_data_matches(candidate) else None

    def _starter_data_health(self, path: str) -> dict[str, Any] | None:
        """Return a detached local record, invalidating observed foreign ownership permanently."""
        snapshot = self._starter_data
        if snapshot is None:
            return None
        if snapshot[1] != path or not self._starter_data_matches(snapshot):
            if self._starter_data is snapshot:
                self._starter_data = None
            return None
        return {"path": snapshot[1], "markers": dict(snapshot[2])}

    def _client(
        self,
        conn: sqlite3.Connection,
        *,
        request_scope: Callable[[], AbstractContextManager] = nullcontext,
        request_ids: list[int] | None = None,
        before_request: Callable[[], None] | None = None,
    ) -> HttpClient:
        def log_request(entry: dict[str, Any]) -> None:
            with request_scope():
                request_id = repo.record_source_request(
                    conn,
                    entry["requested_at"],
                    entry["method"],
                    entry["host"],
                    entry["path"],
                    entry["status"],
                    entry["bytes"],
                    entry["duration_ms"],
                    entry.get("error"),
                )
            if request_ids is not None:
                request_ids.append(request_id)

        return HttpClient(self.settings, request_log=log_request, cancel=self.stop_event, before_request=before_request)

    def _record_requests(self, entries: list[dict[str, Any]]) -> None:
        """Les requêtes d'un téléchargement sans connexion, journalisées après coup : la
        requête ne tient pas le verrou des tâches."""
        if not entries:
            return
        with self._job_lock:
            conn = self._connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                for entry in entries:
                    repo.record_source_request(
                        conn,
                        entry["requested_at"],
                        entry["method"],
                        entry["host"],
                        entry["path"],
                        entry["status"],
                        entry["bytes"],
                        entry["duration_ms"],
                        entry.get("error"),
                    )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _register_jobs(self) -> None:
        settings = self.settings
        with self._job_lock:
            conn = self._connection()
            last = {name: self._last_finished(conn, name) for name in ("prune", "discord")}
            deadlines = {}
            for name in repo.COMMUNITY_COLLECTIONS:
                finished = collection_pass.last_attempt(settings.db_path, conn, name, self.clock)
                deadlines[name] = finished + NETWORK_FLOORS[name] if finished is not None else None
            completed = {name: repo.collection_result(conn, name) for name in repo.COMMUNITY_COLLECTIONS}
            archive_schedule = repo.get_meta(conn, "job:history:local_schedule")
            archive_zone_request = archive_zones.requested_check(repo.get_meta(conn, archive_zones.REQUEST_KEY))
            self.update_history = update_checks.load(conn)
            update_state = self.update_history if settings.update_check and settings.update_url else None
            sites_stale = repo.get_meta(conn, SITES_META_KEY) != sources_signature()
            factions_missing = self._galaxy_dump().is_file() and not repo.get_meta(conn, FACTIONS_IMPORT_META_KEY)
            if repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY) is None:
                with db.write_transaction(conn):
                    repo.preserve_general_powerplay_time(conn)
            discord_status, discord_ok = self._discord_run_state(conn, last["discord"])
            saved_ranking = conn.execute("SELECT 1 FROM candidate_runs LIMIT 1").fetchone() is not None
            self._discord_orphan_marker = repo.get_meta(conn, "job:discord:unfinished") or None
            discord_interrupted = self._discord_orphan_marker is not None
            self._discord_orphan_not_before = self.clock() + NETWORK_FLOORS["discord"] if discord_interrupted else None
        if self.update_history.finished:
            self._emit("update_history", {})
        add = self.scheduler.add
        add(Job("role_context", N_("paramètres des vaisseaux"), self._job_role_context), run_at_start=True)
        add(Job("rescan", "relecture des journaux", self._job_rescan))
        add(Job("derive", "tables dérivées des journaux", self._job_derive), run_at_start=True)
        add(
            Job(
                "candidates",
                "table des destinations",
                self._job_candidates,
                interval=timedelta(minutes=settings.candidates_interval_minutes),
                # A previous run keeps the ordinary startup deadline. Eligibility
                # for historical display is checked separately when the player opens it.
                requested=ranking_diagnostics.STARTUP_VALIDATION if saved_ranking else None,
            ),
            last_finished_at=None,
        )
        add(
            Job(
                "markets",
                "marchés Ardent",
                self._job_markets,
                interval=timedelta(hours=settings.markets_interval_hours),
                network=True,
                min_gap=NETWORK_FLOORS["markets"],
                not_before=deadlines["markets"],
            ),
            previous=completed["markets"],
        )
        add(
            Job(
                "powerplay",
                "états Powerplay Spansh",
                self._job_powerplay,
                interval=timedelta(hours=settings.powerplay_interval_hours),
                network=True,
                min_gap=NETWORK_FLOORS["powerplay"],
                not_before=deadlines["powerplay"],
                boundary=tick_boundary,  # les états changent au tick du jeudi : un passage une heure après
            ),
            previous=completed["powerplay"],
        )
        add(
            Job(
                "sites",
                "listes communautaires",
                self._job_sites,
                interval=timedelta(days=settings.sites_interval_days),
                network=True,
                min_gap=NETWORK_FLOORS["sites"],
                not_before=deadlines["sites"],
            ),
            previous=completed["sites"],
            # une source nouvelle sur une base qui a déjà importé des listes : relire sans attendre l'intervalle
            run_at_start=sites_stale and completed["sites"].succeeded is not None,
        )
        add(
            Job(
                "enrich",
                "enrichissement Spansh des meilleures destinations",
                self._job_enrich,
                interval=timedelta(hours=1),
                network=True,
                min_gap=NETWORK_FLOORS["enrich"],
                not_before=deadlines["enrich"],
            ),
            previous=completed["enrich"],
        )
        # historique des factions : la zone de ta puissance suivie d'office, et les journées d'archive EDDN des heures
        # où Emerit ne tournait pas ; une journée n'est publiée qu'une fois finie, d'où un passage toutes les 12 h
        history_job = add(
            Job(
                "history",
                "historique des factions (archives EDDN)",
                self._job_history,
                interval=timedelta(hours=12),
                min_gap=NETWORK_FLOORS["history"],
                not_before=deadlines["history"],
                local_triggers=frozenset(archive_zones.ZONE_DELAYS),
                boundary=tick_boundary,  # le territoire bouge au tick : zones recalculées une heure après
            ),
            previous=completed["history"],
        )
        if archive_schedule and not settings.offline_mode:
            try:
                checked, due = (parse_timestamp(value) for value in archive_schedule.split())
            except (ValueError, OverflowError):
                pass
            else:
                if checked <= due <= checked + history_job.interval and (
                    history_job.last_finished_at is None or checked >= history_job.last_finished_at
                ):
                    history_job.local_checked_at = checked
                    history_job.due_at = self.scheduler._floored(history_job, due)
        if archive_zone_request:
            self._resume_archive_zone(archive_zone_request)
        add(Job("prune", "élagage", self._job_prune, interval=timedelta(hours=24)), last_finished_at=last["prune"])
        discord_job = add(
            Job(
                "discord",
                "partage Discord automatique",
                lambda: self._job_discord(paced=True),
                interval=DISCORD_INTERVAL,
                network=True,
                min_gap=NETWORK_FLOORS["discord"],
                not_before=self._discord_orphan_not_before,
            ),
            last_finished_at=last["discord"],
        )
        discord_job.last_status = "erreur" if discord_interrupted else discord_status
        discord_job.last_ok_at = discord_ok
        if discord_interrupted:
            discord_job.last_summary = tr(
                "Passage Discord interrompu : résultat inconnu, prochain essai après le délai de sécurité."
            )
        # une base importée avant le schéma 24 ne sait pas quelle faction tient chaque station : le dump galactique
        # déjà sur le disque le dit, une fois (cinq à dix minutes, en tâche de fond)
        add(
            Job("factions", "factions des stations (dump Spansh local)", self._job_factions),
            run_at_start=self.collecting and factions_missing,
        )
        if update_state is not None:
            startup = self.clock() + UPDATE_START_DELAY
            update_job = add(
                Job(
                    "update",
                    "mise à jour d'Emerit",
                    self._job_update,
                    interval=UPDATE_INTERVAL,
                    network=True,
                    min_gap=NETWORK_FLOORS["update"],
                    not_before=max(startup, update_state.next_allowed(NETWORK_FLOORS["update"]) or startup),
                ),
                last_finished_at=update_state.finished,
            )
            self._restore_update_job(update_job, update_state)
            self.scheduler.request("update", trigger="démarrage", delay=UPDATE_START_DELAY)
        self._schedule_powerplay()

    def _galaxy_dump(self) -> Path:
        return self.settings.data_dir / GALAXY_DUMP_NAME

    @staticmethod
    def _last_finished(conn: sqlite3.Connection, name: str) -> datetime | None:
        value = repo.get_meta(conn, f"job:{name}:finished_at")
        if not value:
            return None
        try:
            return parse_timestamp(value)
        except ValueError:
            return None

    def _record_job(
        self,
        job: Job,
        trigger: str,
        started: datetime,
        finished: datetime | None,
        status: str | None,
        summary: str | None,
    ) -> None:
        with self._job_lock:
            if self.stop_event.is_set():
                return
            conn = self._connection()
            owns_publication = False
            if job.name == "candidates":
                started_at = iso_utc(started)
                previous = self._candidate_record_attempt
                if previous is not None and previous[0] is job and previous[1:] == (job.runs, started_at):
                    return  # an uncertain or already recorded attempt is never repeated
                self._candidate_record_attempt = (job, job.runs, started_at)
                active, published = self._candidate_active_attempt, self._ranking_publication_attempt
                self._candidate_active_attempt = None
                owns_publication = (
                    active is not None
                    and published is not None
                    and active[0] is job
                    and published[0] is job
                    and active[1:] == published[1:] == (job.runs, started_at, threading.get_ident())
                )
            if (
                job.name == "candidates"
                and status == "ok"
                and owns_publication
                and self._ranking_publication is not None
            ):
                outcome = ranking_admission.record_candidates_job(
                    self._ranking_publication,
                    inputs_reader=self._ranking_job_inputs,
                    version_reader=self._ranking_job_versions,
                    trigger=trigger,
                    started_at=iso_utc(started),
                    finished_at=iso_utc(finished or started),
                    summary=summary,
                )
                if outcome.state in {"recorded", "already_recorded"}:
                    self._ranking_publication = outcome.publication
                    return
                if outcome.state in {"recorded_without_continuity", "ambiguous"}:
                    self._ranking_publication = None
                    log.warning("candidate job record has no continuity: %s", outcome.reason)
                    return  # a committed or ambiguous attempt must never be repeated
                if outcome.state != "refused_before_write":
                    self._ranking_publication = None
                    log.warning("candidate job record outcome is unavailable")
                    return
                # A confirmed refusal or rollback is the only permitted fallback.
                self._ranking_publication = None
            elif job.name == "candidates":
                # An older publication cannot certify this distinct scheduler pass.
                self._ranking_publication = None
            conn.execute("BEGIN IMMEDIATE")
            try:
                repo.record_job_run(
                    conn, job.name, trigger, iso_utc(started), iso_utc(finished or started), status or "?", summary
                )
                if job.name not in ("discord", "update", "powerplay") and status == "ok":
                    repo.record_job_finish(conn, job.name, iso_utc(finished or started))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _job_started(self, job: Job, trigger: str) -> None:
        """Une tâche démarre : la fenêtre doit pouvoir dire ce qui tourne, pas seulement ce qui a fini."""
        if job.name == "candidates" and job.last_started_at is not None:
            with self._job_lock:
                self._candidate_active_attempt = (
                    job,
                    job.runs + 1,
                    iso_utc(job.last_started_at),
                    threading.get_ident(),
                )
        self._emit("job", {"name": job.name, "label": job.label, "status": "en cours", "running": True})

    def _job_done(self, job: Job, status: str) -> None:
        if job.name == "update" and self._update_completed is not None and status in ("ok", "erreur"):
            with closing(self._read()) as reader:
                state = update_checks.load(reader)
            self._sync_update_schedule(state, reported=self._update_completed)
            status = state.status or status
            self._update_completed = None
        if job.name == "powerplay" and status != "deferred":
            self._schedule_powerplay()
        self._emit(
            "job",
            {
                "name": job.name,
                "label": job.label,
                "status": status,
                "summary": "" if status in ("roles_pending", "deferred") else job.last_summary,
                "running": False,
            },
        )

    def request(self, name: str, *, trigger: str = "manuel") -> None:
        self.scheduler.request(name, trigger=trigger, inputs_changed=name == "candidates")

    # --- écritures de la fenêtre --------------------------------------------------------------------------

    def _write(
        self,
        label: str,
        write: Callable[[sqlite3.Connection], Any],
        after: Callable[[], None] | None = None,
        *,
        on_settled: Callable[[_WriteHandle], None] | None = None,
    ) -> _WriteHandle:
        """Écrit pour la fenêtre sur son fil dédié, puis lance `after` (tâches, événements). En arrière-plan, rend la
        main tout de suite (une erreur arrive en événement `write_error`) ; sinon attend la fin et relance l'erreur."""
        handle = (
            self._writes.submit(label, write, after)
            if on_settled is None
            else self._writes.submit(label, write, after, on_settled=on_settled)
        )
        if not self.background_writes:
            handle.result(WINDOW_WRITE_TIMEOUT)
        return handle

    def _write_failed(self, label: str, exc: BaseException) -> None:
        self.write_failure = {"label": label, "error": str(exc), "at": iso_utc(self.clock())}
        self._emit("write_error", {"label": label, "error": str(exc)})

    def follow_outing(self, plan: dict | None, expected_owner: str | None) -> None:
        at = plan["selected"] if plan else iso_utc(self.clock())

        def save(conn: sqlite3.Connection) -> dict | None:
            identity = outings.owner(conn)
            if not identity or identity != expected_owner:
                raise Refusal(N_("Emerit doit d’abord identifier ton commandant dans les journaux du jeu."))
            ship = plan.get("ship_key") if plan else None
            if ship and (len(ship) != 4 or f"{ship[0]}:{ship[1]}" != identity):
                raise Refusal(N_("Le profil de vaisseau a changé. Sélectionne à nouveau la sortie."))
            return outings.select(conn, identity, plan, at)

        def settled(handle: _WriteHandle) -> None:
            if handle.committed:
                self.outing_revision += 1
                self._emit(
                    "tracked_outing",
                    {
                        "owner": expected_owner,
                        "revision": self.outing_revision,
                        "plan": handle.receipt,
                        "name": plan["name"] if plan else None,
                    },
                )
            else:
                reason = (
                    i18n.reason(handle.error)
                    if isinstance(handle.error, Refusal)
                    else tr("Impossible d’enregistrer le suivi.")
                )
                self._emit("outing_error", {"owner": expected_owner, "reason": reason})

        self._write(N_("Sortie suivie"), save, on_settled=settled)

    def follow_instruction(
        self, card, expected_owner: str | None, action: str = "", faction: str | None = None
    ) -> None:
        now = self.clock()
        plan = (
            None
            if card is None
            else {
                "at": iso_utc(now),
                "until": strategy_follow.deadline(card, now),
                "kind": card["kind"],
                "margin": card.get("bgs_tick_margin"),
                "cycle": cycle_id(now),
                "name": card["name"],
                "address": card["address"],
                "action": action,
                "faction": faction if card["kind"] == "bgs" else None,
                "power": self.power,
                "owner_power": card.get("power"),
            }
        )

        def save(conn):
            identity = outings.owner(conn)
            if not identity or identity != expected_owner:
                raise ValueError(tr("Emerit doit d’abord identifier ton commandant dans les journaux du jeu."))
            strategy_follow.save(conn, plan, identity)

        self._write(N_("Consigne suivie"), save, lambda: self._emit("strategy_instruction", {}))

    def instruction_progress(self):
        with closing(self._read()) as conn, repo.fleet_read_snapshot(conn):
            return strategy_follow.progress(conn, self.rules, self.clock())

    def _write_done(self) -> None:
        """Une écriture de la fenêtre est validée : l'erreur d'écriture, s'il y en avait une, est résolue."""
        if self.write_failure is not None:
            self.write_failure = None
            self._emit("health", {"write": "ok"})

    def flush_writes(self, timeout: float = 30.0) -> bool:
        """Attend que les écritures déjà demandées par la fenêtre soient faites ; False au-delà du délai."""
        return self._writes.submit("attente", lambda _conn: None).done.wait(timeout)

    def _revisit_current(
        self, context: revisit_choices.RevisitContext, settings: Settings, stopped: Callable[[], bool]
    ) -> bool:
        with self._revisit_lock:
            return (
                context is self._revisit_context
                and context.engine_id == id(self)
                and settings is self._revisit_settings
                and self.settings is settings
                and not self.stop_event.is_set()
                and not stopped()
                and first_launch._current(settings, context.startup)
            )

    def _issue_revisit(
        self, owner: int, request: int, policy: bool | None
    ) -> tuple[revisit_choices.RevisitContext, Settings, bool]:
        if (
            type(owner) is not int
            or owner <= 0
            or type(request) is not int
            or request <= 0
            or (policy is not None and type(policy) is not bool)
        ):
            raise ValueError("Invalid revisit request")
        with self._revisit_lock:
            if self._revisit_policy_received and policy is not self._revisit_policy:
                raise ValueError("Revisit journal policy cannot change within this engine session")
            previous = self._revisit_context
            if previous is not None and previous.owner == owner and request <= previous.request:
                raise ValueError("Revisit request is not newer")
            settings = self.settings
            captured = True
            try:
                startup = first_launch.capture_context(settings, owner=owner, serial=request)
            except Exception:
                captured = False
                startup = first_launch.StartupContext(
                    owner, request, id(settings), str(settings.db_path), str(settings.journal_dir), None
                )
            context = revisit_choices.RevisitContext(id(self), owner, request, startup, policy)
            self._revisit_policy, self._revisit_policy_received = policy, True
            self._revisit_context, self._revisit_settings = context, settings
            self._revisit_facts_known = False
            return context, settings, captured

    @staticmethod
    def _unknown_revisit(context: revisit_choices.RevisitContext) -> revisit_choices.RevisitFacts:
        return revisit_choices.RevisitFacts(context, first_launch._unknown_facts(context.startup))

    def _receive_revisit(
        self,
        context: revisit_choices.RevisitContext,
        settings: Settings,
        facts: first_launch.StartupFacts,
        stopped: Callable[[], bool],
        choice: str | None = None,
    ) -> revisit_choices.RevisitFacts:
        with self._revisit_lock:
            if not self._revisit_current(context, settings, stopped):
                return self._unknown_revisit(context)
            self._revisit_facts_known = facts.snapshot.state == "received" and revisit_choices.valid_fields(
                facts.snapshot.fields
            )
        return revisit_choices.RevisitFacts(context, facts, choice)

    def admit_revisit_read(self, value: revisit_choices.RevisitFacts) -> bool:
        """Admit a returned observation against the latest owner token using RAM only."""
        if type(value) is not revisit_choices.RevisitFacts or not revisit_choices.valid_context(value.context):
            return False
        with self._revisit_lock:
            return (
                value.context is self._revisit_context
                and value.context.engine_id == id(self)
                and self._revisit_settings is self.settings
                and not self.stop_event.is_set()
            )

    def read_revisit_choices(
        self,
        *,
        owner: int,
        request: int,
        journal_choice_allowed: bool | None,
        stopped: Callable[[], bool],
    ) -> revisit_choices.RevisitFacts:
        """Acquire one owned post-engine observation without the startup flow."""
        context, settings, captured = self._issue_revisit(owner, request, journal_choice_allowed)
        if not captured:
            return self._unknown_revisit(context)

        def guard() -> bool:
            return not self._revisit_current(context, settings, stopped)

        try:
            snapshot = first_launch.read_choice_snapshot(settings, context.startup, stopped=guard)
            facts = first_launch._observe_choice_facts(
                settings, context.startup, snapshot, stopped=guard, selected=False, rules=self.rules
            )
        except Exception:
            facts = first_launch._unknown_facts(context.startup)
        return self._receive_revisit(context, settings, facts, stopped)

    def read_revisit_journal_choice(
        self,
        current: revisit_choices.RevisitFacts,
        folder: str,
        *,
        request: int,
        stopped: Callable[[], bool],
    ) -> revisit_choices.RevisitFacts:
        """Observe a detached folder while issuing a new active-session ticket."""
        if type(current) is not revisit_choices.RevisitFacts or not revisit_choices.valid_context(current.context):
            raise ValueError("Invalid revisit facts")
        with self._revisit_lock:
            if current.context is not self._revisit_context:
                raise ValueError("Revisit ticket was not issued by this engine")
            previous_settings = self._revisit_settings
        was_current = previous_settings is not None and self._revisit_current(
            current.context, previous_settings, stopped
        )
        context, settings, captured = self._issue_revisit(
            current.context.owner, request, current.context.journal_choice_allowed
        )
        if (
            not was_current
            or not captured
            or context.journal_choice_allowed is not True
            or type(folder) is not str
            or not folder
        ):
            return self._unknown_revisit(context)

        def guard() -> bool:
            return not self._revisit_current(context, settings, stopped)

        choice = None
        try:
            selected = str(Path(folder).expanduser())
            detached = replace(settings, journal_dir=Path(selected))
            probe = first_launch.capture_context(detached, owner=context.owner, serial=context.request)
            snapshot = first_launch.read_choice_snapshot(detached, probe, stopped=guard)
            facts = first_launch._observe_choice_facts(
                detached, probe, snapshot, stopped=guard, selected=True, rules=self.rules
            )
            if (
                facts.snapshot.state == "received"
                and facts.game is not None
                and facts.game.directory_state == "accepted"
            ):
                choice = selected
        except Exception:
            facts = first_launch._unknown_facts(context.startup)
        return self._receive_revisit(context, settings, facts, stopped, choice)

    def save_revisited_choices(
        self, attempt: revisit_choices.RevisitAttempt, *, stopped: Callable[[], bool]
    ) -> _WriteHandle:
        """Submit exactly one admitted choice transaction to the existing writer."""
        if (
            type(attempt) is not revisit_choices.RevisitAttempt
            or not revisit_choices.valid_context(attempt.context)
            or not revisit_choices.valid_fields(attempt.baseline)
            or type(attempt.now) is not datetime
            or attempt.now.tzinfo is None
            or revisit_choices.normalize_choices(attempt.choices, rules=self.rules) != attempt.choices
        ):
            raise ValueError("Invalid revisit attempt")
        with self._revisit_lock:
            previous = self._revisit_admission
            if previous is not None:
                if previous.handle is None:
                    raise ValueError("Previous revisit submission is still reserved")
                result = self.revisit_result(previous.handle, previous.attempt)
                if result.state in {"pending", "unknown_non_retryable", "saved_projection_failed"}:
                    raise ValueError("Previous revisit save cannot be repeated")
                if previous.attempt.context is attempt.context and (
                    result.state != "admission_refused"
                    or result.receipt is None
                    or attempt is previous.attempt
                    or attempt.baseline != result.receipt.current_fields
                ):
                    raise ValueError("Revisit save needs a new confirmation")
            settings, known = self._revisit_settings, self._revisit_facts_known
            admission = _RevisitAdmission(attempt, threading.Event())
            self._revisit_admission = admission
        changes: dict[str, Any] = {}
        faction_payload: dict[str, str] = {}

        def refused(reason: str, fields: tuple[first_launch.MetaField, ...] = ()) -> revisit_choices.RevisitReceipt:
            receipt = revisit_choices.RevisitReceipt("admission_refused", attempt, fields, reason=reason)
            admission.receipt = receipt
            return receipt

        def current() -> bool:
            return settings is not None and self._revisit_current(attempt.context, settings, stopped)

        def write(conn: sqlite3.Connection) -> revisit_choices.RevisitReceipt:
            if not current():
                return refused("context")
            if not known:
                return refused("facts_unknown")
            first_launch._meta_shape(conn)
            fields = first_launch._read_fields(conn, first_launch._WRITE_KEYS)
            choices_fields = tuple(field for field in fields if field.key in first_launch.CHOICE_KEYS)
            if not first_launch._baseline_matches(fields, attempt.baseline):
                return refused("changed", choices_fields)
            if attempt.choices.journal_dir is not None and attempt.context.journal_choice_allowed is not True:
                return refused("journal_policy", choices_fields)
            chosen = attempt.choices
            if chosen.journal_dir is not None:
                directory_state = first_launch._directory_state(settings, Path(chosen.journal_dir))
                if not current():
                    return refused("context", choices_fields)
                if directory_state != "accepted":
                    reason = {"missing": "journal_missing", "data": "journal_data"}.get(
                        directory_state, "journal_unknown"
                    )
                    return refused(reason, choices_fields)
            state = first_launch._strict_squadron(fields)
            now = attempt.now.astimezone(UTC)
            plan = first_launch._choice_squadron_plan(state, chosen, now)
            warning = None
            if (plan.changed or plan.redate) and plan.since:
                warning = repo.squadron_change_warning(conn, state, plan, self.rules)
            power_field = next(field for field in choices_fields if field.key == POWER_META_KEY)
            if not power_field.present or power_field.raw != chosen.power or self.settings.power != chosen.power:
                changes["power"] = chosen.power
            if plan.payload and state["faction"] != chosen.faction:
                changes["faction"] = chosen.faction
                faction_payload.update(dict(plan.payload))
            if chosen.activities is not None:
                changes["activities"] = chosen.activities
            if chosen.methods is not None:
                changes["methods"] = chosen.methods
            if chosen.journal_dir is not None:
                changes["journal_dir"] = chosen.journal_dir
            if not current():
                return refused("context", choices_fields)
            # Every controlled refusal precedes the first mutation.
            if "power" in changes:
                repo.set_meta(conn, POWER_META_KEY, chosen.power)
            if first_launch._apply_membership_choice(conn, state, chosen, now):
                changes["no_squadron"] = chosen.no_squadron
            if "faction" in changes:
                repo.apply_squadron_change(conn, plan)
            if chosen.activities is not None:
                repo.set_chosen_activities(conn, chosen.activities)
            if chosen.methods is not None:
                repo.set_mining_methods(conn, chosen.methods)
            if chosen.journal_dir is not None:
                repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, chosen.journal_dir)
            received = first_launch._read_fields(conn, first_launch.CHOICE_KEYS)
            if not current():
                raise RuntimeError("Revisit context changed during the transaction")
            receipt = revisit_choices.RevisitReceipt("applied", attempt, received, tuple(sorted(changes)), warning)
            admission.receipt = receipt
            return receipt

        def after() -> None:
            receipt = admission.receipt
            if receipt is None or receipt.state != "applied":
                return
            if "methods" in changes:
                self._role_inputs_changed("profil")
            if "power" in changes:
                self._apply_power(changes["power"], window_choice=True)
            if "activities" in changes:
                self.activities = changes["activities"]
            if "methods" in changes:
                self.mining_methods = changes["methods"]
            if "journal_dir" in changes:
                selected = changes["journal_dir"]
                self.journal_choice = selected if Path(selected) != self.settings.journal_dir else None
                self._emit("health", {"journal_choice": self.journal_choice})
            if "power" in changes:
                self._request_safely("derive", "puissance")
            if set(changes) & {"power", "activities", "methods", "faction", "no_squadron"}:
                self._request_safely("candidates", "profil", timedelta(seconds=5 if "power" in changes else 2))
            if "no_squadron" in changes:
                self._emit("squadron", {"membership": True})
            elif faction_payload:
                self._emit("squadron", faction_payload)
            self._local_inputs_revision = uuid4().hex
            self._advance_ranking_inputs()
            self._emit("profile", {"changed": sorted(changes)})
            admission.projected.set()

        try:
            handle = self._writes.submit("revisit choices", write, after)
        except Exception as exc:
            handle = _WriteHandle()
            handle.error = exc
            handle.done.set()
        with self._revisit_lock:
            admission.handle = handle
        return handle

    def revisit_result(
        self, handle: _WriteHandle, attempt: revisit_choices.RevisitAttempt
    ) -> revisit_choices.RevisitResult:
        """Read owner-held RAM evidence without inferring rollback or retry."""
        with self._revisit_lock:
            admission = self._revisit_admission
            if admission is None or admission.handle is not handle or admission.attempt is not attempt:
                return revisit_choices.RevisitResult("unknown_non_retryable")
            if not handle.done.is_set():
                return revisit_choices.RevisitResult("pending")
            receipt = handle.receipt
            if (
                handle.committed is not True
                or handle.error is not None
                or type(receipt) is not revisit_choices.RevisitReceipt
                or receipt is not admission.receipt
                or receipt.attempt is not attempt
                or not revisit_choices.valid_fields(receipt.current_fields, optional=True)
            ):
                return revisit_choices.RevisitResult("unknown_non_retryable")
            if receipt.state == "admission_refused" and not receipt.changed:
                return revisit_choices.RevisitResult("admission_refused", receipt)
            if receipt.state != "applied" or not revisit_choices.valid_fields(receipt.current_fields):
                return revisit_choices.RevisitResult("unknown_non_retryable")
            state = (
                "saved" if handle.callback_error is None and admission.projected.is_set() else "saved_projection_failed"
            )
            return revisit_choices.RevisitResult(state, receipt)

    def set_activities(self, activities: frozenset[str] | set[str]) -> None:
        """Change les activités évaluées, les mémorise et demande un recalcul des candidats.

        Le score d'un système devient celui de sa meilleure activité cochée : sans cases, plus de score
        du tout, alors il en faut au moins une."""
        chosen = frozenset(activities)
        if not chosen or not chosen <= frozenset(candidate_engine.SCOREABLE_ACTIVITIES):
            raise ValueError(f"activités invalides : {sorted(activities)}")
        if chosen == self.activities:
            return
        self.activities = chosen
        self._local_inputs_revision = uuid4().hex
        self._advance_ranking_inputs()
        prose = self.ranking_prose()
        reranked = threading.Event()

        def apply(conn: sqlite3.Connection) -> None:
            repo.set_chosen_activities(conn, chosen)
            if self._rerank_candidates(conn, chosen, prose=prose):
                reranked.set()

        def after() -> None:
            if reranked.is_set():
                # la table portait déjà ce que vaut chaque activité : elle est reclassée, pas recalculée
                self._emit("candidates", {**(self.last_candidates or {}), "reranked": True})
            else:
                self._request_safely("candidates", "activités")
            self._emit("activities", {"activities": sorted(chosen)})

        self._write("activités", apply, after)

    def _rerank_candidates(
        self, conn: sqlite3.Connection, chosen: frozenset[str], *, prose: rank_prose.RankProseContext | None = None
    ) -> bool:
        """A sealed or unadmitted ranking cannot be re-ranked in place."""
        return False

    def set_mining_methods(self, methods: frozenset[str] | set[str]) -> None:
        """Change les méthodes de minage évaluées, les mémorise et demande un recalcul des candidats."""
        chosen = frozenset(methods)
        if not chosen or not chosen <= set(METHODS):
            raise ValueError(f"méthodes de minage invalides : {sorted(methods)}")
        if chosen == self.mining_methods:
            return
        self.mining_methods = chosen
        self._local_inputs_revision = uuid4().hex
        self._advance_ranking_inputs()

        def after() -> None:
            self._role_inputs_changed(N_("méthodes de minage"))
            self._request_safely("candidates", N_("méthodes de minage"))
            self._emit("methods", {"mining_methods": sorted(chosen)})

        self._write(N_("méthodes de minage"), lambda conn: repo.set_mining_methods(conn, chosen), after)

    def rules_view(self) -> str:
        """Les règles des mérites en HTML : catalogue des activités et modificateurs, avec tes mesures."""
        return sheet.render_html_doc(self._rules_document())

    def rules_document_for_ui(self, *, lang: i18n.Lang | None = None) -> activities.RulesDocumentView:
        """Acquire and render one document together with its immutable local outline."""
        language = i18n.interface() if lang is None else lang
        document = self._rules_document(navigation=True, lang=lang)
        document.sections.extend(activities.market_questions(self.rules, language))
        document.sections.append(activities.mineral_price_question(self.rules, self.settings, language))
        document.sections.append(activities.mining_payment_question(self.rules, language))
        document.sections.extend(activities.situation_sections(self.rules, language))
        document.sections.append(
            present.rules_glossary(self.rules, lang=language, terms_code=terms.current(), power=self.power)
        )
        return activities.RulesDocumentView.from_document(document, lang=lang)

    def _rules_document(self, *, navigation: bool = False, lang: i18n.Lang | None = None) -> sheet.Document:
        """Share the existing local acquisition without a second pass for navigation."""
        calibration = None
        try:
            conn = self._read()
        except FileNotFoundError:
            conn = None
        if conn is not None:
            try:
                calibration = scoring.calibrate(conn, self.rules, power=self.settings.power)
            except sqlite3.Error:
                log.warning("calibrage indisponible pour la fiche des règles", exc_info=True)
            finally:
                conn.close()
        names: dict[int, str] = {}
        if calibration is not None:
            conn = None
            try:
                conn = self._read()
                names = {
                    int(row[0]): str(row[1])
                    for row in conn.execute(
                        "SELECT DISTINCT system_address, star_system FROM handins WHERE system_address IS NOT NULL"
                        " UNION SELECT DISTINCT system_address, star_system FROM bounties"
                        " WHERE system_address IS NOT NULL"
                    )
                }
            except (FileNotFoundError, sqlite3.Error):
                names = {}
            finally:
                if conn is not None:
                    conn.close()
        ranges: dict[str, tuple[float, float, float, int]] = {}
        acquired = self._ranking_acquire("activity_ranges")
        if acquired is not None:
            stack, current, decision, epoch, publication = acquired
            try:
                if decision.state == "current":
                    received = views.activity_ranges(current.reader.connection)
                    if self._ranking_finish(current, epoch, publication, "activity_ranges").state == "current":
                        ranges = received
            finally:
                stack.close()
        if lang is not None:
            return activities.rules_document(
                self.rules,
                self.settings,
                calibration,
                names,
                ranges,
                navigation=navigation,
                lang=lang,
                activity_links=navigation,
            )
        if navigation:
            return activities.rules_document(
                self.rules, self.settings, calibration, names, ranges, navigation=True, activity_links=True
            )
        return activities.rules_document(self.rules, self.settings, calibration, names, ranges)

    def squadron(self) -> dict[str, str]:
        """Escadron déclaré : nom, faction, avantages choisis et date du dernier choix.

        Vide tant qu'aucune base n'existe : la fenêtre s'ouvre avant la première collecte."""
        try:
            conn = self._read()
        except FileNotFoundError:
            return {}
        try:
            return repo.squadron_state(conn)
        finally:
            conn.close()

    def set_squadron_absence(self, absent: bool, expected: Mapping[str, str]) -> _WriteHandle:
        """Change only the displayed membership, dated at the player's click."""
        if type(absent) is not bool or self.stop_event.is_set():
            raise ValueError("Invalid squadron membership request")
        observed = dict(expected)
        now = self.clock()

        def write(conn: sqlite3.Connection) -> bool:
            keys = (*repo.SQUADRON_META_KEYS.values(), repo.SQUADRON_HISTORY_META_KEY, repo.SQUADRON_ABSENT_META_KEY)
            current = first_launch._strict_squadron(first_launch._read_fields(conn, keys))
            if current != observed or absent == bool(current.get("declared_absent_at")):
                return False
            if absent:
                repo.declare_no_squadron(conn, now)
            else:
                repo.clear_declared_squadron_absence(conn, now)
            # A newer dated journal observation may supersede this request.
            return bool(repo.get_meta(conn, repo.SQUADRON_ABSENT_META_KEY)) == absent

        def settled(handle: _WriteHandle) -> None:
            if handle.committed and handle.receipt is True:
                self._local_inputs_revision = uuid4().hex
                self._advance_ranking_inputs()
                self._request_safely("candidates", "escadron", timedelta(seconds=2))
                self._emit("squadron", {"membership": True})

        return self._writes.submit(tr("Escadron"), write, on_settled=settled)

    def set_squadron(self, values: dict[str, str]) -> str | None:
        """Mémorise l'escadron et ses deux avantages, puis relance les candidats.

        Un changement d'avantages (ou de faction) ouvre une période de l'historique à sa date (`changed_at`, celle que
        la fenêtre propose, sinon maintenant ; jamais avant ton entrée relevée dans tes journaux) : les gains d'avant
        gardent les avantages de leur période, plus rien ne réécrit le passé (2 octobre 2026). Les mêmes avantages à une
        autre date corrigent le début de la période en cours. Renvoie un avertissement quand une vente d'après la date
        saisie porte encore l'avantage d'avant (`squadron_date_warning`), None sinon."""
        current = self.squadron()
        if current.get("declared_absent_at"):
            return None
        plan = plan_squadron_change(current, values, self.clock())
        payload, merged = dict(plan.payload), dict(plan.merged)
        warning = (
            self.squadron_date_warning(current, merged, plan.since)
            if (plan.changed or plan.redate) and plan.since
            else None
        )

        applied = False

        def write(conn: sqlite3.Connection) -> None:
            nonlocal applied
            active = repo.squadron_state(conn)
            if not active.get("id") and not current.get("id") and active.get("name") != current.get("name"):
                return
            if active.get("declared_absent_at") or any(
                key not in payload and active[key] != current[key] for key in ("id", "joined_at")
            ):
                return
            repo.apply_squadron_change(conn, plan)
            applied = True

        def after() -> None:
            if not applied:
                self._emit("squadron", {"membership": True})
                return
            self._request_safely("candidates", "escadron", timedelta(seconds=2))
            self._emit("squadron", payload)

        self._write("escadron", write, after)
        return warning

    def squadron_date_warning(self, current: Mapping[str, str], merged: Mapping[str, str], since: str) -> str | None:
        """Flag a start date contradicted by a subsequent award matching the preceding squadron advantage."""
        try:
            conn = self._read()
        except FileNotFoundError:
            return None
        try:
            plan = SquadronChange((), tuple(merged.items()), True, since, False)
            facts = repo.squadron_change_warning(conn, current, plan, self.rules)
        except sqlite3.Error:
            return None
        finally:
            conn.close()
        return present.squadron_sale_warning(facts) if facts is not None else None

    def set_mining_capacity(self, tons: int | None) -> None:
        """Persist the hold size used for mining estimates and request a ranking update. Zero or None restores the
        last mining ship's capacity, falling back to the current ship. Market demand caps the sale only under
        the corresponding rule.
        """
        value = int(tons) if tons and int(tons) > 0 else 0
        if value == (self.mining_capacity or 0):
            return
        self.mining_capacity = value or None
        self._local_inputs_revision = uuid4().hex
        self._advance_ranking_inputs()

        def after() -> None:
            self._role_inputs_changed(N_("soute de minage"))
            self._request_safely("candidates", N_("soute de minage"), timedelta(seconds=2))
            self._emit("capacity", {"mining_capacity": value or None})

        self._write(
            N_("soute de minage"), lambda conn: repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, str(value)), after
        )

    # --- puissance, pénalités affichées, page de candidats ----------------------------------------------------

    def _request_safely(
        self,
        name: str,
        trigger: str,
        delay: timedelta | None = None,
        join_running: tuple[Callable[[], str], object] | None = None,
        *,
        keep_pending: bool = False,
    ) -> None:
        """Demande une tâche si l'ordonnanceur la connaît (moteur démarré) ; sinon, rien à relancer."""
        try:
            self.scheduler.request(
                name,
                trigger=trigger,
                delay=delay,
                # A persisted reading preference can revoke freshness, but cannot
                # repair an oversized payload. Actual terms/profile owners have
                # their own requests below.
                inputs_changed=name == "candidates" and trigger not in {CANDIDATE_REPROBE_TRIGGER, "interface"},
                keep_pending=keep_pending
                or (name == "candidates" and trigger == ranking_diagnostics.STARTUP_VALIDATION),
                join_running=join_running,
            )
        except KeyError:
            log.debug("tâche %s inconnue : moteur non démarré", name)

    @property
    def power(self) -> str:
        return self.settings.power

    def _current_configuration_sources(self, settings: Settings) -> session_configuration.SourceReceipt | None:
        """Read under the source lock; an uncontrolled Settings replacement has no cause."""
        receipt = self._configuration_source_receipt
        if (
            session_configuration.valid_sources(settings, receipt)
            and receipt.owner is self
            and receipt.generation == self._configuration_source_generation
        ):
            return receipt
        return None

    def configuration_sources(self, *, expected_settings: Settings) -> session_configuration.SourceReceipt | None:
        """Read only the received in-memory causes for one exact configuration."""
        with self._configuration_source_lock:
            if self.stop_event.is_set() or self.settings is not expected_settings:
                return None
            return self._current_configuration_sources(expected_settings)

    def _replace_configuration_settings(self, *, window_choice: bool = False, **changes: Any) -> Settings:
        """Carry untouched causes only through this explicit owner transition."""
        with self._configuration_source_lock:
            receipt = self._current_configuration_sources(self.settings)
            chosen = receipt.chosen_keys if receipt is not None else frozenset()
            touched = frozenset(changes)
            effective = replace(self.settings, **changes)
            chosen = chosen - touched
            if window_choice is True:
                chosen |= touched & session_configuration.SOURCE_KEYS
            self._configuration_source_generation += 1
            self.settings = effective
            self._local_inputs_revision = uuid4().hex
            self._advance_ranking_inputs()
            self._configuration_source_receipt = session_configuration.SourceReceipt(
                self, effective, self._configuration_source_generation, chosen
            )
            return effective

    def _receive_configuration_source(self, expected_settings: Settings, chosen_keys: frozenset[str]) -> bool:
        """A completed choice cannot promote a retired Settings object."""
        with self._configuration_source_lock:
            if (
                self.stop_event.is_set()
                or self.settings is not expected_settings
                or type(chosen_keys) is not frozenset
                or not chosen_keys <= session_configuration.SOURCE_KEYS
                or any(type(key) is not str for key in chosen_keys)
            ):
                return False
            receipt = self._current_configuration_sources(expected_settings)
            chosen = receipt.chosen_keys if receipt is not None else frozenset()
            self._configuration_source_generation += 1
            self._configuration_source_receipt = session_configuration.SourceReceipt(
                self, expected_settings, self._configuration_source_generation, chosen | chosen_keys
            )
            return True

    def _apply_power(self, power: str, *, window_choice: bool = False) -> Settings:
        with self._recap_lock:
            changed = power != self.settings.power
            effective = self._replace_configuration_settings(power=power, window_choice=window_choice)
            if changed:
                self._recap_generation += 1
                self._recap_cache.clear()
                self._recap_profiles.clear()
        self.live.set_settings(self.settings)
        return effective

    def _apply_pad(self, pad: str, *, window_choice: bool = False) -> Settings:
        effective = self._replace_configuration_settings(required_pad=pad, window_choice=window_choice)
        self.live.set_settings(self.settings)
        return effective

    def set_profile(
        self,
        *,
        power: str | None = None,
        activities: frozenset[str] | set[str] | None = None,
        methods: frozenset[str] | set[str] | None = None,
        capacity: Any = KEEP,
        pad: str | None = None,
        reference: Any = KEEP,
        ship_roles_document: Any = KEEP,
        ship_roles_expected: Any = KEEP,
    ) -> dict[str, Any]:
        """Validate and apply all Destinations profile changes in a single transaction.

        An omitted argument preserves the setting. An empty reference follows the player,
        and zero capacity uses the current ship. A committed edit requests one calculation.
        Activity changes filter the previous result for display while its stored ranking remains intact."""
        changes: dict[str, Any] = {}
        role_raw = KEEP
        if ship_roles_document is not KEEP:
            if ship_roles_expected is KEEP:
                raise Refusal(N_("Les réglages de vaisseaux doivent être relus avant d'appliquer."))
            role_raw = ship_roles.dump_roles(ship_roles_document)
            if role_raw != ship_roles_expected:
                changes["ship_roles"] = role_raw
        if power is not None:
            canonical = profile.normalize_power(power)
            if canonical != self.settings.power:
                changes["power"] = canonical
        if activities is not None:
            chosen = frozenset(activities)
            if not chosen or not chosen <= frozenset(candidate_engine.SCOREABLE_ACTIVITIES):
                raise ValueError(f"activités invalides : {sorted(activities)}")
            if chosen != self.activities:
                changes["activities"] = chosen
        if methods is not None:
            wanted = frozenset(methods)
            if not wanted or not wanted <= set(METHODS):
                raise ValueError(f"méthodes de minage invalides : {sorted(methods)}")
            if wanted != self.mining_methods:
                changes["methods"] = wanted
        if capacity is not KEEP:
            tons = int(capacity) if capacity and int(capacity) > 0 else 0
            if tons != (self.mining_capacity or 0):
                changes["capacity"] = tons
        if pad is not None:
            if pad not in PAD_RANK:
                raise ValueError(f"pad inconnu : {pad}")
            if pad != self.settings.required_pad:
                changes["pad"] = pad
        if reference is not KEEP:
            place = self._checked_reference(reference)
            if (place or None) != self._reference_override:
                changes["reference"] = place
        if not changes:
            return {"changed": [], "reranked": False, "reference": None, "handle": None}
        # seules les activités changent : la table qui chiffre déjà chacune se reclasse ; le reste demande un calcul
        rerank = set(changes) == {"activities"}
        prose = self.ranking_prose()
        reranked = threading.Event()

        def write(conn: sqlite3.Connection) -> None:
            if role_raw is not KEEP:
                previous = ship_role_reader.read_document(conn)
                if previous.status not in ("absent", "valid"):
                    raise Refusal(
                        N_("Les réglages de vaisseaux conservés sont illisibles ; ils ne sont pas remplacés.")
                    )
                if type(previous.raw) is not type(ship_roles_expected) or previous.raw != ship_roles_expected:
                    raise Refusal(N_("Les réglages de vaisseaux ont changé ailleurs. Relis-les avant d'appliquer."))
            if "power" in changes:
                repo.set_meta(conn, POWER_META_KEY, changes["power"])
            if "activities" in changes:
                repo.set_chosen_activities(conn, changes["activities"])
            if "methods" in changes:
                repo.set_mining_methods(conn, changes["methods"])
            if "capacity" in changes:
                repo.set_meta(conn, repo.MINING_CAPACITY_META_KEY, str(changes["capacity"]))
            if "pad" in changes:
                repo.set_meta(conn, PAD_META_KEY, changes["pad"])
            if "reference" in changes:
                repo.set_meta(conn, f"ui:{REFERENCE_UI_KEY}", changes["reference"])
            if "ship_roles" in changes:
                repo.set_meta(conn, ship_role_reader.META_KEY, changes["ship_roles"])
            if rerank and self._rerank_candidates(conn, changes["activities"], prose=prose):
                reranked.set()

        def after() -> None:
            if set(changes) & {"methods", "capacity", "pad", "ship_roles"}:
                self._role_inputs_changed("profil")
            if "power" in changes:
                self._apply_power(changes["power"], window_choice=True)
            if "activities" in changes:
                self.activities = changes["activities"]
            if "methods" in changes:
                self.mining_methods = changes["methods"]
            if "capacity" in changes:
                self.mining_capacity = changes["capacity"] or None
            if "pad" in changes:
                self._apply_pad(changes["pad"], window_choice=True)
            if "reference" in changes:
                self._reference_override = changes["reference"] or None
            if reranked.is_set():
                self._emit("candidates", {**(self.last_candidates or {}), "reranked": True})
            else:
                if "power" in changes:
                    self._request_safely("derive", "puissance")
                # la puissance passe d'abord par les tables dérivées (comme `set_power`) ; une seule demande, que
                # l'ordonnanceur ne duplique pas
                delay = timedelta(seconds=5) if "power" in changes else timedelta(seconds=2)
                self._request_safely("candidates", "profil", delay)
            if changes.get("reference"):
                self._request_safely("markets", "départ", timedelta(seconds=5))
            self._local_inputs_revision = uuid4().hex
            self._advance_ranking_inputs()
            self._emit("profile", {"changed": sorted(changes)})

        handle = self._write("profil", write, after)
        return {
            "changed": sorted(changes),
            "reranked": reranked.is_set(),
            "reference": self.reference_info()
            if "reference" in changes and getattr(handle, "committed", False)
            else None,
            "handle": handle,
        }

    def _checked_reference(self, name: Any) -> str:
        """Le départ demandé, sous son nom connu localement ; vide : suivre ta position. Refusé (ValueError) quand le
        système est inconnu localement ou que ses coordonnées manquent (l'enrichissement est alors demandé)."""
        wanted = str(name or "").strip()
        if not wanted:
            return ""
        conn = self._read()
        try:
            found = views.resolve_local(conn, wanted)
            if found is None:
                raise Refusal(N_("système inconnu localement : {0}"), wanted)
            if candidate_engine._reference_position(conn, found[1]) is None:
                # l'enrichissement (une fiche Spansh, sous son plancher) apporte les coordonnées : demandé ici
                asked = self.request_enrichment(int(found[0]), found[1])
                # des refus que la fenêtre dit dans sa langue (`i18n.reason`), en français ailleurs
                raise Refusal(
                    N_("coordonnées de {0} inconnues : enrichissement demandé, réessaie dans quelques minutes")
                    if asked
                    else N_("coordonnées de {0} inconnues : hors ligne ou enrichissement coupé"),
                    found[1],
                )
        finally:
            conn.close()
        return found[1]

    def set_power(self, power: str) -> None:
        """Change ta puissance (mémorisée), puis relance les tables dérivées et les candidats."""
        canonical = profile.normalize_power(power)
        if canonical == self.settings.power:
            return
        applied = self._apply_power(canonical)

        def after() -> None:
            self._receive_configuration_source(applied, frozenset({"power"}))
            self._request_safely("derive", "puissance")
            self._request_safely("candidates", "puissance", timedelta(seconds=5))
            self._emit("power", {"power": canonical})

        self._write("puissance", lambda conn: repo.set_meta(conn, POWER_META_KEY, canonical), after)

    def set_system_penalties(
        self, address: int, name: str | None, ssp: str | None, bfp: str | None, note: str | None = None
    ) -> None:
        """Mémorise les pénalités affichées par le jeu pour un système et relance les candidats."""
        moment = self.clock()

        def write(conn: sqlite3.Connection) -> None:
            repo.set_system_penalties(conn, address, name, ssp, bfp, cycle_id(moment), iso_utc(moment), note)

        def after() -> None:
            self._request_safely("candidates", "pénalités", timedelta(seconds=2))
            self._emit("penalties", {"system_address": address})

        self._write("pénalités", write, after)

    def set_system_focus(
        self,
        address: int,
        name: str | None,
        focused: bool | None,
        *,
        day: str | None = None,
        origin: str = repo.FOCUS_NOTED,
        evidence: str | None = None,
        power: str | None = None,
    ) -> None:
        """Mémorise si ta puissance ciblait ce système un jour du jeu (aujourd'hui par défaut, `FocusRules.day`), puis
        relance la dérivation et les candidats. `origin` : ta case, ou ta décision sur une proposition des compteurs
        (confirmée, refusée) ; `evidence` : la preuve que tu avais sous les yeux.

        Le ciblage vaut pour un jour : le bonus « Focused Undermining » s'ajoute au bonus général dans le score d'un
        système ciblé aujourd'hui, sort des points de déstabilisation de ce jour-là, et le calibrage de la loi des
        mérites le retire des ventes de ce jour-là.
        """
        moment = self.clock()
        chosen = day or self.rules.focus.day(moment)
        owner = power or (self.power if chosen == self.rules.focus.day(moment) else None)

        def write(conn: sqlite3.Connection) -> None:
            repo.set_system_focus(
                conn, address, name, chosen, focused, iso_utc(moment), origin=origin, evidence=evidence, power=owner
            )

        def after() -> None:
            self._request_safely("derive", "ciblage")
            self._request_safely("candidates", "ciblage", timedelta(seconds=2))
            self._emit("focus", {"system_address": address, "day": chosen})

        self._write("ciblage", write, after)

    def focus_days(self, address: int) -> dict[str, Any] | None:
        """Les jours de déstabilisation d'un système et leur ciblage, pour l'écran Ici (`strategy.focus_days`) : tes
        relevés, ce que les compteurs en disent, les propositions à confirmer. None hors de la table des systèmes."""
        prefs = self.strategy_prefs()
        conn = self._read()
        try:
            return strategy_engine.focus_days(conn, self.rules, prefs, int(address), self.clock())
        finally:
            conn.close()

    def set_res_note(self, address: int, name: str | None, body_name: str, res_class: str, material: str = "") -> None:
        """Note un RES vu dans la carte du système (ou « none ») pour un anneau, puis relance les candidats.

        `material` nomme le hotspot qui porte ce RES : la note vaut alors recoupement certain.
        """
        moment = self.clock()

        def write(conn: sqlite3.Connection) -> None:
            repo.set_res_note(conn, address, name, body_name, res_class, iso_utc(moment), material=material)

        def after() -> None:
            self._request_safely("candidates", "note RES", timedelta(seconds=2))
            self._emit("res_note", {"system_address": address})

        self._write("note RES", write, after)

    def clear_res_notes(self, address: int, body_name: str | None = None) -> None:
        """Efface tes notes de RES d'un anneau (ou du système), puis relance les candidats."""

        def after() -> None:
            self._request_safely("candidates", "note RES", timedelta(seconds=2))
            self._emit("res_note", {"system_address": address})

        self._write("notes RES effacées", lambda conn: repo.clear_res_notes(conn, address, body_name), after)

    # --- lieu de départ ----------------------------------------------------------------------------------

    def departure(self) -> tuple[str, str]:
        """Ton point de départ et son origine (« choisi », « commandant », « profil ») : `profile.departure`, le même
        calcul que la ligne de commande, pour les distances comme pour le périmètre Discord (décision 8)."""
        chosen = self._reference_override
        if (chosen or "").strip():
            return profile.departure(chosen, None, self.settings, self.rules)
        current = self.live.snapshot(self.clock()).get("star_system")
        return profile.departure(self._reference_override, current, self.settings, self.rules)

    @property
    def reference_system(self) -> str:
        """Départ des distances : le système choisi, sinon ta dernière position connue, sinon celui du profil."""
        return self.departure()[0]

    @property
    def profile_reference(self) -> str:
        """Le départ du profil (la configuration, sinon le siège de ta puissance) : celui des distances quand aucun
        n'est choisi et que ta position est inconnue."""
        return self.settings.reference_system or profile.default_reference(self.settings.power, self.rules)

    def reference_info(self) -> dict[str, Any]:
        """Départ effectif, son origine (« choisi », « commandant », « profil ») et si ses coordonnées sont connues."""
        name, mode = self.departure()
        conn = self._read()
        try:
            known = candidate_engine._reference_position(conn, name) is not None
        finally:
            conn.close()
        return {"name": name, "mode": mode, "known": known}

    def role_snapshot(self) -> ship_role_reader.Snapshot | None:
        """Read the admitted RAM context only; pending is never an absent document."""
        with self._role_lock:
            return self._role_snapshot if self._role_received_revision == self._role_input_revision else None

    def role_editor_generation(self) -> tuple[int, int, int]:
        """Distinguish pending input from its receipt even when effective roles are unchanged."""
        with self._role_lock:
            return self._role_database_revision, self._role_input_revision, self._role_received_revision

    def role_context_stamp(self, assignments: Sequence[str] = ROLE_ASSIGNMENTS) -> tuple[Any, ...]:
        """Capture only the requested owners without SQL or reading a clock."""
        with self._role_lock:
            return self._role_context_stamp_locked(assignments)

    def _role_context_stamp_locked(self, assignments: Sequence[str] = ROLE_ASSIGNMENTS) -> tuple[Any, ...]:
        if self._role_received_revision != self._role_input_revision or self._role_snapshot is None:
            return "pending", self._role_database_revision, self._role_input_revision
        snapshot = self._role_snapshot
        contexts = self._role_fingerprints(snapshot, self._role_legacy_profile)
        return (
            "received",
            self._role_database_revision,
            snapshot.document.status,
            tuple((key, contexts.get(key)) for key in sorted(assignments)),
            snapshot.fingerprint if snapshot.document.status not in ("valid", "absent") else None,
        )

    @staticmethod
    def _role_fingerprints(snapshot: ship_role_reader.Snapshot, legacy: tuple[Any, ...]) -> dict[str, Any]:
        if snapshot.document.status != "absent":
            result = {
                context.assignment: context.fingerprint
                for context in snapshot.contexts
                if context.assignment in ROLE_ASSIGNMENTS
            }
        else:
            methods, capacity, pad, problems = legacy
            mining = (None if methods is None else tuple(sorted(methods)), capacity, pad, problems)
            result = {key: mining if key in ("ring_mining", "planetary_mining") else (pad,) for key in ROLE_ASSIGNMENTS}
        for key in ROLE_ASSIGNMENTS:
            fleet_options = snapshot.fleet_for(key)
            if key in snapshot.fleet_assignments or fleet_options:
                owner = result.get(key)
                if key in ship_roles.CARGO_ASSIGNMENTS:
                    owner = dict(snapshot.document.assignments).get(key, ship_roles.ASSIGNMENTS[key][0])
                result[key] = (owner, tuple(sorted(item.fingerprint for item in fleet_options)))
        return result

    @staticmethod
    def _coherent_role_read(conn: sqlite3.Connection, read: Callable[[], Any]) -> tuple[Any, int]:
        """Use the caller's snapshot, or own at most three complete read snapshots."""

        def version() -> int:
            row = conn.execute("PRAGMA data_version").fetchone()
            if row is None or type(row[0]) is not int:
                raise ship_role_reader.RoleReadFailure("role_source_incomplete")
            return row[0]

        def materialize() -> tuple[Any, int]:
            conn.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
            token = version()
            return read(), token

        if conn.in_transaction:
            # Ranking's read-only capability forbids transaction control. Its
            # owner keeps the snapshot and all subsequent admission checks.
            return materialize()

        def revision() -> tuple[int, int]:
            return conn.execute("PRAGMA schema_version").fetchone()[0], ship_role_reader.input_revision(conn)

        def snapshot():
            conn.execute("SAVEPOINT role_inputs")
            try:
                return *materialize(), revision()
            finally:
                conn.execute("RELEASE role_inputs")

        value, token, fleet_version = snapshot()
        for attempt in range(3):
            current = version()
            if current == token:
                return value, token
            # The fleet revision covers the document, legacy choices, journal
            # identities and fleet events. A combat scan or a price update can
            # advance data_version without changing any of those inputs.
            with repo.fleet_read_snapshot(conn):
                if revision() == fleet_version:
                    return value, version()
            if attempt == 2:
                break
            fresh, token, fleet_version = snapshot()
            if fresh != value:
                raise ship_role_reader.RoleReadFailure("role_source_changed")
            value = fresh
        raise ship_role_reader.RoleReadFailure("role_source_unstable")

    def _role_observation(self, conn: sqlite3.Connection, read: Callable[[], Any]) -> tuple[Any, int]:
        """Retain a ranking attempt's context when a transient role read fails."""
        scope = getattr(self._role_read_scope, "ranking", None)
        expected = getattr(self._role_read_scope, "reserved_context", None)
        if scope is not None and expected is None:
            expected = self._role_retry_context()
        try:
            return AppEngine._coherent_role_read(conn, read)
        except ship_role_reader.RoleReadFailure as exc:
            if scope is not None and _retryable_role_failure(exc):
                scope["failed_context"] = expected
            raise

    def _read_role_inputs(self, conn: sqlite3.Connection) -> tuple[ship_role_reader.Snapshot, tuple[Any, ...], int]:
        """Receive the book and legacy scalars together, at one evaluation time."""
        settings, rules, moment = self._role_initial_settings, self.rules, self.clock()

        def read() -> tuple[ship_role_reader.Snapshot, tuple[Any, ...]]:
            return (
                ship_role_reader.load(conn, settings, rules, moment, methods=None),
                ship_role_reader.committed_profile(conn, settings),
            )

        # The successful job receipt reconstructs its evidence through its own read-only facade.
        with self._fleet_history.using(conn) if isinstance(conn, sqlite3.Connection) else nullcontext():
            (snapshot, legacy), version = self._role_observation(conn, read)
        return snapshot, legacy, version

    @contextmanager
    def _role_read_reservation(self, reader: sqlite3.Connection):
        """Briefly fence writers when unrelated commits prevent a whole role read."""
        if reader.in_transaction:
            raise ship_role_reader.RoleReadFailure("role_source_unstable")
        settings = self.settings
        path = settings.db_path
        source = path.stat()
        identity = source.st_dev, source.st_ino
        databases = reader.execute("PRAGMA database_list").fetchall()
        main = next((row[2] for row in databases if row[1] == "main"), None)
        if not main or not os.path.samefile(path, main):
            raise ship_role_reader.RoleReadFailure("role_source_unstable")
        # mode=rw cannot create a replacement if the database disappears.
        # The normal usage lease protects the installation while reserved.
        with ExitStack() as stack:
            try:
                lease = usage.Lease(path, timeout=0.25)
            except usage.UsageError as exc:
                if str(exc) == "The database is in use":
                    raise ship_role_reader.RoleReadFailure("role_source_unstable") from exc
                raise
            stack.callback(lease.close)
            writer = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.25, isolation_level=None)
            stack.callback(writer.close)
            try:
                writer.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise RoleReadBusy() from exc
                raise
            stack.callback(writer.rollback)
            current = path.stat()
            if self.settings is not settings or identity != (current.st_dev, current.st_ino):
                raise ship_role_reader.RoleReadFailure("role_source_unstable")
            yield settings, identity, time.monotonic() + ROLE_RESERVATION_SECONDS

    @contextmanager
    def _reserved_role_reader(self, settings: Settings, deadline: float, expected: tuple[Any, ...]):
        """Interrupt a slow SQLite read before it can hold writers indefinitely."""
        reader = sqlite3.connect(
            settings.db_path.as_uri() + "?mode=ro", uri=True, timeout=max(0, deadline - time.monotonic())
        )
        previous = getattr(self._role_read_scope, "reserved_context", None)
        self._role_read_scope.reserved_context = expected
        try:
            reader.row_factory = sqlite3.Row
            reader.execute("PRAGMA query_only=ON")
            reader.set_progress_handler(lambda: int(self.stop_event.is_set() or time.monotonic() >= deadline), 10000)
            try:
                yield reader
                if self.stop_event.is_set():
                    raise ship_role_reader.RoleReadFailure("role_source_unstable")
                if time.monotonic() >= deadline:
                    raise RoleReadBusy()
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_INTERRUPT:
                    if not self.stop_event.is_set() and time.monotonic() >= deadline:
                        raise RoleReadBusy() from exc
                    raise ship_role_reader.RoleReadFailure("role_source_unstable") from exc
                raise
            finally:
                reader.set_progress_handler(None, 0)
        finally:
            self._role_read_scope.reserved_context = previous
            reader.close()

    @contextmanager
    def _role_receipt_locks(self, deadline: float | None):
        """Do not keep the SQLite writer reserved while waiting indefinitely for RAM locks."""
        with ExitStack() as held:
            for lock in (self._configuration_source_lock, self._role_lock):
                acquired = (
                    lock.acquire() if deadline is None else lock.acquire(timeout=max(0, deadline - time.monotonic()))
                )
                if not acquired:
                    raise ship_role_reader.RoleReadFailure("role_source_unstable")
                held.callback(lock.release)
            if deadline is not None and time.monotonic() >= deadline:
                raise ship_role_reader.RoleReadFailure("role_source_unstable")
            yield

    def _read_role_inputs_resilient(
        self, conn: sqlite3.Connection
    ) -> tuple[ship_role_reader.Snapshot, tuple[Any, ...], int | _ReservedRoleVersion]:
        """Retry noise under a bounded writer reservation, never inside a caller's transaction."""
        settings = self.settings
        expected = self._role_retry_context()
        stamp = self.role_context_stamp()
        try:
            return self._read_role_inputs(conn)
        except ship_role_reader.RoleReadFailure as exc:
            if exc.args != ("role_source_unstable",) or conn.in_transaction:
                raise
            # Materialize the caller's own snapshot before holding up writers.
            conn.execute("SAVEPOINT role_pending_observation")
            try:
                observed = self._read_role_inputs(conn)
            finally:
                conn.execute("RELEASE role_pending_observation")
            fresh = None
            try:
                with self._role_read_reservation(conn) as source:
                    with self._reserved_role_reader(source[0], source[2], expected) as fresh_reader:
                        fresh = self._read_role_inputs(fresh_reader)
                    current = source[0].db_path.stat()
                    if self.settings is not source[0] or source[1] != (current.st_dev, current.st_ino):
                        raise RoleCaptureSuperseded("Role receipt changed during fresh verification") from None
            except RoleReadBusy as busy:
                # Only the sheet can retry locally, and only for an unchanged
                # received observation on the same database. It admits no result.
                current = settings.db_path.stat()
                with self._role_lock:
                    if (
                        self.settings is settings
                        and expected[4] == (current.st_dev, current.st_ino)
                        and expected == self._role_retry_context()
                        and expected[0] == expected[1]
                        and observed[:2] == (self._role_snapshot, self._role_legacy_profile)
                        and (fresh is None or fresh[:2] == observed[:2])
                    ):
                        raise
                raise ship_role_reader.RoleReadFailure("role_source_unstable") from busy
            if fresh[:2] != observed[:2]:
                if not self._roles_match_received(fresh[0], fresh[1]):
                    self._role_inputs_changed(N_("source du calcul modifiée"), expected=expected, expected_stamp=stamp)
                raise RoleCaptureSuperseded("Reader snapshot predates the received role context") from None
            # Force a fresh-connection check at admission: an unfinished
            # cursor can hold a WAL snapshot even when in_transaction is false.
            return observed[0], observed[1], _ReservedRoleVersion(source[0], source[1])

    def _fleet_ranking_changed(self) -> None:
        if self._ranking_needs_fleet():
            self._advance_ranking_inputs()

    def _role_inputs_changed(
        self,
        trigger: str,
        *,
        expected: tuple[Any, ...] | None = None,
        expected_stamp: tuple[Any, ...] | None = None,
        journal: bool = False,
    ) -> bool:
        """Retire receipts after a relevant durable input, without clearing dated facts."""
        superseded = False
        with self._role_lock:
            if expected is not None:
                revision, received, snapshot, database_revision, database_identity, sequence = expected
                if (
                    revision != self._role_input_revision
                    or received != self._role_received_revision
                    or (
                        snapshot is not self._role_snapshot
                        and (expected_stamp is None or self._role_context_stamp_locked() != expected_stamp)
                    )
                    or database_revision != self._role_database_revision
                    or database_identity != self._role_database_identity
                    or sequence != self._role_retry_sequence
                ):
                    superseded = True
            if not superseded:
                self._role_input_revision += 1
                self._role_generation_database[self._role_input_revision] = self._role_database_revision
                while len(self._role_generation_database) > 128:
                    del self._role_generation_database[next(iter(self._role_generation_database))]
        if superseded:
            self._request_safely("role_context", trigger, ROLE_CONTEXT_DELAY)
            return False
        if journal:
            # Revoke the display receipt immediately. Let the worker check
            # whether the newly observed ships change any ranking input.
            if self._ranking_needs_fleet():
                self._ranking_epoch = uuid4().hex
        else:
            self._fleet_ranking_changed()
        self._request_safely("role_context", trigger, ROLE_CONTEXT_DELAY)
        return True

    def _role_retry_context(self) -> tuple[Any, ...]:
        with self._role_lock:
            return (
                self._role_input_revision,
                self._role_received_revision,
                self._role_snapshot,
                self._role_database_revision,
                self._role_database_identity,
                self._role_retry_sequence,
            )

    def _role_retry_remaining(self) -> float:
        with self._role_lock:
            return max(0.0, self._role_retry_not_before - time.monotonic())

    def _arm_role_retry(self, error: ship_role_reader.RoleReadFailure, expected=None) -> None:
        """Schedule a recovery for a transient observation that is still current."""
        if not _retryable_role_failure(error):
            return
        with self._role_lock:
            if self.stop_event.is_set():
                return
            if expected is not None:
                revision, received, snapshot, database_revision, database_identity, sequence = expected
                if (
                    revision != self._role_input_revision
                    or received != self._role_received_revision
                    or snapshot is not self._role_snapshot
                    or database_revision != self._role_database_revision
                    or database_identity != self._role_database_identity
                    or sequence != self._role_retry_sequence
                ):
                    return
            self._role_retry_sequence += 1
            if self._role_received_revision == self._role_input_revision:
                self._role_input_revision += 1
                self._role_generation_database[self._role_input_revision] = self._role_database_revision
                while len(self._role_generation_database) > 128:
                    del self._role_generation_database[next(iter(self._role_generation_database))]
                self._fleet_ranking_changed()
            index = min(self._role_retry_failures, len(ROLE_RETRY_SECONDS) - 1)
            self._role_retry_failures += 1
            delay = ROLE_RETRY_SECONDS[index]
            self._role_retry_not_before = max(self._role_retry_not_before, time.monotonic() + delay)
            remaining = max(0.0, self._role_retry_not_before - time.monotonic())
        self._request_safely("role_context", N_("source modifiée"), timedelta(seconds=remaining))

    def _job_role_context(self, *, request_ranking: bool = True) -> str:
        """Receive the one bounded immutable book on an existing worker/job."""
        with self._role_refresh_lock:
            if self.stop_event.is_set():
                raise RoleRetryDeferred(None)
            remaining = self._role_retry_remaining()
            if remaining:
                raise RoleRetryDeferred(timedelta(seconds=remaining))
            with self._role_lock:
                token = self._role_input_revision, self._role_database_revision
                previous = self._role_snapshot
                previous_legacy = self._role_legacy_profile
            settings = self.settings
            source = settings.db_path.stat()
            source_key = source.st_dev, source.st_ino
            reservation_deadline = None
            with ExitStack() as reservation:
                reader = self._read()
                try:
                    try:
                        try:
                            snapshot, legacy, _version = self._read_role_inputs(reader)
                        except ship_role_reader.RoleReadFailure as exc:
                            if exc.args != ("role_source_unstable",) or reader.in_transaction:
                                raise
                            expected = self._role_retry_context()
                            source = reservation.enter_context(self._role_read_reservation(reader))
                            reservation_deadline = source[2]
                            with self._reserved_role_reader(source[0], source[2], expected) as fresh_reader:
                                snapshot, legacy, _version = self._read_role_inputs(fresh_reader)
                    finally:
                        reader.close()
                except ship_role_reader.RoleReadFailure as exc:
                    reservation.close()
                    self._arm_role_retry(exc)
                    raise
                try:
                    reservation.enter_context(self._role_receipt_locks(reservation_deadline))
                except ship_role_reader.RoleReadFailure as exc:
                    reservation.close()
                    self._arm_role_retry(exc)
                    raise
                received = self.settings.db_path.stat()
                received_key = received.st_dev, received.st_ino
                if source_key != received_key or (
                    self._role_database_identity is not None and self._role_database_identity != received_key
                ):
                    self._role_database_identity = received_key
                    self._role_database_revision += 1
                    self._role_input_revision += 1
                    self._role_received_revision = -1
                    self._role_snapshot = None
                    self._role_generation_database = {self._role_input_revision: self._role_database_revision}
                    stale = True
                else:
                    stale = self.settings is not settings or token != (
                        self._role_input_revision,
                        self._role_database_revision,
                    )
                if not stale:
                    old = self._role_fingerprints(previous, previous_legacy) if previous else {}
                    new = self._role_fingerprints(snapshot, legacy)
                    changed = [key for key in ROLE_ASSIGNMENTS if old.get(key) != new.get(key)]
                    if previous is None or previous.document.status != snapshot.document.status:
                        changed = list(ROLE_ASSIGNMENTS)
                    if changed:
                        self._ranking_fleet_revision += 1
                        self._fleet_ranking_changed()
                    # A replacement database also starts with an empty book, but is a new input.
                    initial_receipt = previous is None and self._role_database_identity is None
                    first_request = request_ranking and initial_receipt
                    self._role_snapshot = snapshot
                    self._role_legacy_profile = legacy
                    self._role_received_revision = token[0]
                    self._role_database_identity = received_key
                    self._role_retry_failures = 0
                    self._role_retry_not_before = 0.0
                    waiting_ranking = self._role_retry_waiting_ranking
                    self._role_retry_waiting_ranking = False
                    if initial_receipt:
                        ranking_diagnostics.info("fleet_receipt state=initial inside_ranking=%s", not request_ranking)
                    if first_request:
                        # Reserve this receipt before another worker can consume it or a listener can delay it.
                        self._request_safely(
                            "candidates",
                            ranking_diagnostics.STARTUP_VALIDATION,
                            ROLE_CONTEXT_DELAY,
                            (self._job_candidates, token),
                        )
            if stale:
                self._fleet_ranking_changed()
                self._request_safely("role_context", N_("source modifiée"), ROLE_CONTEXT_DELAY)
                return tr(N_("Paramètres de vaisseaux modifiés pendant la lecture ; nouvelle lecture prévue."))
            self._emit("ship_roles", {"assignments": changed, "received": True})
            if ((changed and self._ranking_needs_fleet()) or waiting_ranking) and not first_request:
                if request_ranking:
                    self._request_safely("candidates", "vaisseaux", ROLE_CONTEXT_DELAY)
                else:
                    self._role_read_scope.ranking["deferred_role_request"] = True
            return tr(N_("Paramètres de vaisseaux reçus."))

    def _roles_for_worker(self) -> ship_role_reader.Snapshot:
        """Refresh a pending book only on a calculation worker, never while painting."""
        snapshot = self.role_snapshot()
        if snapshot is None:
            try:
                scope = getattr(self._role_read_scope, "ranking", None)
                if scope is not None and scope.get("capturing_roles"):
                    self._job_role_context(request_ranking=False)
                else:
                    self._job_role_context()
            except RoleRetryDeferred:
                raise RoleRetryPending("roles_pending") from None
            snapshot = self.role_snapshot()
        if snapshot is None:
            raise RoleRetryPending("roles_pending")
        return snapshot

    def guide_roles_match(self, requested: tuple[Any, ...]) -> bool:
        """Receive the worker's fleet before spending time on a superseded sheet."""
        self._roles_for_worker()
        return self.role_context_stamp() == requested

    def _worker_role_inputs(self, conn: sqlite3.Connection) -> tuple[Any, ...]:
        """Receive choices on the calculation connection, then compare the RAM receipt."""
        self._roles_for_worker()
        stamp = self.role_context_stamp()
        expected = self._role_retry_context()
        snapshot, legacy, version = self._read_role_inputs_resilient(conn)
        if stamp != self.role_context_stamp():
            raise RoleCaptureSuperseded("Role receipt changed during input capture")
        if not self._roles_match_received(snapshot, legacy):
            if conn.in_transaction and self._old_role_snapshot_matches_received(expected):
                raise RoleCaptureSuperseded("Reader snapshot predates the received role context")
            retired = self._role_inputs_changed(
                N_("source du calcul modifiée"), expected=expected, expected_stamp=stamp
            )
            if not retired:
                raise RoleCaptureSuperseded("Role receipt changed during fresh verification")
            raise RoleContextChanged("Committed role inputs differ from the RAM receipt")
        return snapshot, legacy, stamp, version

    def _roles_match_received(self, snapshot: ship_role_reader.Snapshot, legacy: tuple[Any, ...]) -> bool:
        with self._role_lock:
            current = self._role_snapshot
            return bool(
                current is not None
                and self._role_received_revision == self._role_input_revision
                and current.document.status == snapshot.document.status
                and self._role_fingerprints(current, self._role_legacy_profile)
                == self._role_fingerprints(snapshot, legacy)
                and (snapshot.document.status in ("valid", "absent") or current.fingerprint == snapshot.fingerprint)
            )

    def _old_role_snapshot_matches_received(self, expected: tuple[Any, ...]) -> bool:
        """Prove a pinned reader is old before preserving a newer role receipt."""
        settings = self.settings
        try:
            before = settings.db_path.stat()
            source = before.st_dev, before.st_ino
            reader = self._read()
            try:
                snapshot, legacy, _version = self._read_role_inputs(reader)
            finally:
                reader.close()
            after = settings.db_path.stat()
            if (
                self.settings is not settings
                or source != (after.st_dev, after.st_ino)
                or source != expected[4]
                or self._role_retry_context() != expected
            ):
                return False
            return self._roles_match_received(snapshot, legacy) and self._role_retry_context() == expected
        except (OSError, sqlite3.Error, ship_role_reader.RoleReadFailure, usage.UsageError):
            return False

    def _admit_worker_roles(self, conn: sqlite3.Connection, inputs: tuple[Any, ...]) -> None:
        """Re-read only after an intervening commit; never publish mixed role inputs."""
        snapshot, legacy, stamp, version = inputs
        if stamp is None:
            if self._ranking_needs_fleet() or snapshot != ship_role_reader.UNUSED:
                raise RoleContextChanged("Ranking now requires ship assignments")
            return
        expected = self._role_retry_context()
        if stamp != self.role_context_stamp():
            raise RoleCaptureSuperseded("Role receipt changed during calculation")
        if isinstance(version, _ReservedRoleVersion) or conn.execute("PRAGMA data_version").fetchone()[0] != version:
            if isinstance(version, _ReservedRoleVersion):
                source = version.settings.db_path.stat()
                if self.settings is not version.settings or version.identity != (source.st_dev, source.st_ino):
                    raise RoleCaptureSuperseded("Role receipt changed during fresh verification")
                fresh_reader = self._read()
                try:
                    fresh, fresh_legacy, _fresh_version = self._read_role_inputs_resilient(fresh_reader)
                finally:
                    fresh_reader.close()
                source = version.settings.db_path.stat()
                if self.settings is not version.settings or version.identity != (source.st_dev, source.st_ino):
                    raise RoleCaptureSuperseded("Role receipt changed during fresh verification")
            else:
                fresh, fresh_legacy, _fresh_version = self._read_role_inputs_resilient(conn)
            if (
                fresh.document.status != snapshot.document.status
                or self._role_fingerprints(fresh, fresh_legacy) != self._role_fingerprints(snapshot, legacy)
                or fresh.document.status not in ("valid", "absent")
                and fresh.fingerprint != snapshot.fingerprint
            ):
                if not self._role_inputs_changed(
                    N_("source du calcul modifiée"), expected=expected, expected_stamp=stamp
                ):
                    raise RoleCaptureSuperseded("Role receipt changed during fresh verification")
                raise RoleContextChanged("Committed role inputs changed during calculation")
        if self.role_snapshot() is None:
            self._roles_for_worker()
        if stamp != self.role_context_stamp():
            raise RoleContextChanged("Role receipt changed during calculation")

    def _admit_sheet_roles(
        self,
        settings: Settings,
        expected: tuple[Any, ...],
        stamp: tuple[Any, ...],
        *,
        visit: navigation_trace.Visit | None = None,
    ) -> None:
        """Compare a fresh committed fleet with the receipt that owns this local sheet."""

        def require_source() -> None:
            current = settings.db_path.stat()
            received = self._role_retry_context()
            if (
                self.settings is not settings
                or expected[4] != (current.st_dev, current.st_ino)
                or received[:2] != expected[:2]
                or received[3:5] != expected[3:5]
                or self.role_context_stamp() != stamp
            ):
                raise RoleCaptureSuperseded("Role receipt changed during fresh verification")

        require_source()
        with closing(self._read()) as reader, _guide_read_scope(reader, visit), self._fleet_history.using(reader):
            for _ in range(3):
                with repo.fleet_read_snapshot(reader):
                    revision = ship_role_reader.input_revision(reader)
                    fresh, legacy, _version = self._read_role_inputs(reader)
                require_source()
                if ship_role_reader.input_revision(reader) != revision:
                    continue
                if not self._roles_match_received(fresh, legacy):
                    if not self._role_inputs_changed(
                        N_("source du calcul modifiée"), expected=expected, expected_stamp=stamp
                    ):
                        raise RoleCaptureSuperseded("Role receipt changed during fresh verification")
                    raise RoleContextChanged("Committed role inputs changed during calculation")
                require_source()
                return
        # A fleet input changed during all three reads.
        # The sheet owns this short retry. The ranking and the received fleet remain usable.
        raise RoleReadBusy()

    def _role_worker_settings(self, snapshot: ship_role_reader.Snapshot, legacy: tuple[Any, ...]) -> Settings:
        """Keep older UI setters' pending pad/method choices out of role calculations."""
        methods, _capacity, pad, _problems = legacy
        if snapshot.document.status == "absent" and (methods is None or pad is None):
            raise Refusal(
                N_("Les anciens paramètres de vaisseau sont illisibles ; cette évaluation reste indisponible.")
            )
        return replace(self.settings, required_pad=pad or self._role_initial_settings.required_pad)

    @staticmethod
    def _role_editor_version(reader: sqlite3.Connection) -> int:
        """Read an exact token on the form's single connection, including inside R1."""
        try:
            row = reader.execute("PRAGMA data_version").fetchone()
        except sqlite3.Error as exc:
            raise RoleEditorReadFailure("version_unavailable") from exc
        if row is None or type(row[0]) is not int:
            raise RoleEditorReadFailure("version_unavailable")
        return row[0]

    def _role_editor_inputs(self, reader: sqlite3.Connection, moment: datetime) -> tuple[tuple[Any, ...], int]:
        """Materialize the whole bounded form under one primed read snapshot."""
        reader.execute("SAVEPOINT role_editor_context")
        try:
            reader.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
            version = self._role_editor_version(reader)
            snapshot, native = ship_role_reader.load_with_fleet(
                reader, self._role_initial_settings, self.rules, moment, methods=None
            )
            legacy = ship_role_reader.committed_profile(reader, self._role_initial_settings)
            return (snapshot, legacy, native), version
        finally:
            reader.execute("RELEASE role_editor_context")

    def role_editor_context(self) -> dict[str, Any]:
        """Receive coherent form data; unrelated commits do not invalidate equal inputs."""
        self._roles_for_worker()
        settings = self.settings
        source = settings.db_path.stat()
        source_key = source.st_dev, source.st_ino
        generation = self.role_editor_generation()
        stamp = self.role_context_stamp()
        moment = self.clock()

        def admit() -> None:
            received = settings.db_path.stat()
            if self.settings is not settings or source_key != (received.st_dev, received.st_ino):
                raise RoleEditorReadFailure("identity_changed")
            with self._role_lock:
                if self._role_database_identity is not None and self._role_database_identity != source_key:
                    raise RoleEditorReadFailure("identity_changed")
            if generation != self.role_editor_generation() or stamp != self.role_context_stamp():
                raise RoleEditorReadFailure("generation_changed")

        reader = self._read()
        try:
            admit()
            inputs, version = self._role_editor_inputs(reader, moment)
            # R1 has been released. A changed token requires one complete second
            # snapshot on this connection, not a comparison within the pinned R1.
            if self._role_editor_version(reader) != version:
                fresh, _fresh_version = self._role_editor_inputs(reader, moment)
                if fresh != inputs:
                    raise RoleEditorReadFailure("inputs_changed")
            snapshot, legacy, native = inputs
            with self._role_lock:
                current = self._role_snapshot
                equivalent = (
                    current is not None
                    and current.document.status == snapshot.document.status
                    and self._role_fingerprints(current, self._role_legacy_profile)
                    == self._role_fingerprints(snapshot, legacy)
                    and (snapshot.document.status in ("valid", "absent") or current.fingerprint == snapshot.fingerprint)
                )
            if not equivalent:
                self._role_inputs_changed(N_("source du calcul modifiée"))
                raise RoleEditorReadFailure("ram_changed")
            admit()
            document = snapshot.document
            draft = document
            if document.status == "absent":
                draft = ship_roles.convert_legacy(
                    mining_capacity=legacy[1],
                    methods=tuple(m for m in METHODS if m in (legacy[0] or ())),
                    pad=legacy[2],
                )
            choices = []
            for ship in native.get("ships") or []:
                if ship.get("ownership") == "sold":
                    continue
                name = (ship.get("name") or "").strip()
                ident = (ship.get("ident") or "").strip()
                label = " · ".join(value for value in (name, ship_name(ship.get("model")), ident) if value) or tr(
                    N_("Modèle inconnu")
                )
                ref = ship.get("loadout_ref")
                equipment = ship.get("mining_equipment") or {}
                counts = equipment.get("tool_counts")
                methods = None
                vehicle = equipment.get("vehicle")
                hangars = equipment.get("hangars") or ()
                proposed_vehicle = vehicle is None and len(hangars) == 1
                if counts is not None:
                    available = self.rules.tool_methods("+".join(key for key, _count in counts))
                    methods = tuple(method for method in METHODS if method in available)
                if not ident and not name:
                    label = tr(N_("{0} · exemplaire {1}")).format(label, ship["key"][2])
                choices.append(
                    {
                        "key": ship["key"],
                        "label": label,
                        "reference": ship_roles.LoadoutReference(**ref) if ref else None,
                        "capacity": equipment.get("capacity"),
                        "methods": methods,
                        "pad": self.rules.hull_pads.get((ship.get("model") or "").lower()),
                        "vehicle": hangars[0] if proposed_vehicle else vehicle,
                        "vehicle_proposed": proposed_vehicle,
                    }
                )
        finally:
            reader.close()
        admit()
        return {
            "document": draft,
            "expected": document.raw,
            "status": document.status,
            "resolved": {role.role: role for role in snapshot.roles},
            "automatic": {role.role: role for role in snapshot.automatic_roles},
            "fleet_options": {
                role: snapshot.fleet_for(key) for key, role in draft.assignments if key in snapshot.fleet_assignments
            },
            "choices": tuple(choices),
            "limited": native.get("status") == "received" and native.get("ship_count", 0) > len(choices),
            "fleet_status": native.get("status", "unknown"),
            "fleet_complete": native.get("complete", False),
            "legacy_profile": {
                "methods": legacy[0],
                "capacity": legacy[1],
                "pad": legacy[2],
            },
            "stamp": stamp,
        }

    def rare_nearby_ram_key(self) -> tuple[str, int]:
        """Return the configured path token and known database generation without I/O."""
        with self._role_lock:
            path = os.path.normcase(os.path.abspath(self.settings.db_path))
            return hashlib.sha256(path.encode("utf-8")).hexdigest(), self._role_database_revision

    def rare_nearby_source(self) -> tuple[str, int, int, int]:
        """Capture the file identity and the generation of a known database transition."""
        with self._role_lock:
            settings = self.settings
            generation = self._role_database_revision
        try:
            status = settings.db_path.stat()
        except OSError as exc:
            raise rare_nearby.SearchFailure("source_unavailable") from exc
        if type(status.st_ino) is not int or status.st_ino <= 0:
            raise rare_nearby.SearchFailure("source_unavailable")
        with self._role_lock:
            if self.settings is not settings or generation != self._role_database_revision:
                raise rare_nearby.SearchFailure("source_changed")
        path = os.path.normcase(os.path.abspath(settings.db_path))
        path_token = hashlib.sha256(path.encode("utf-8")).hexdigest()
        return path_token, status.st_dev, status.st_ino, generation

    def search_rare_nearby(
        self,
        request: rare_nearby.Request,
        *,
        cancel: threading.Event | None = None,
        time_budget_seconds: float | None = None,
        monotonic: Callable[[], float] | None = None,
        include_catalogue: bool = False,
    ) -> rare_nearby.Result:
        """Read one dated local snapshot; the optional budget starts in its reader.

        Cancellation cannot interrupt a native connection open or source stat
        already in progress. No network job is started.
        """

        if type(include_catalogue) is not bool:
            raise ValueError("Invalid catalogue option")

        def check_cancel() -> None:
            if cancel is not None and cancel.is_set():
                raise rare_nearby.SearchFailure("cancelled")

        check_cancel()
        source = self.rare_nearby_source()
        check_cancel()
        try:
            conn = self._read()
        except (OSError, sqlite3.Error) as exc:
            raise rare_nearby.SearchFailure("source_unavailable") from exc
        try:
            check_cancel()
            try:
                options = {}
                if include_catalogue:
                    options["include_catalogue"] = True
                if time_budget_seconds is not None:
                    options["time_budget_seconds"] = time_budget_seconds
                if monotonic is not None:
                    options["monotonic"] = monotonic
                result = rare_nearby.read(conn, request, now=self.clock(), cancel=cancel, **options)
            except sqlite3.Error as exc:
                changed = self.rare_nearby_source() != source
                raise rare_nearby.SearchFailure("source_changed" if changed else "source_unavailable") from exc
        finally:
            conn.close()
        check_cancel()
        if self.rare_nearby_source() != source:
            raise rare_nearby.SearchFailure("source_changed")
        check_cancel()
        return replace(result, database_identity=source[:3], database_generation=source[3])

    def estimate_rare_sellers(self, request: Any, *, cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
        """Receive one dated, bounded seller batch; never schedule network work."""
        from emerit import rare_local, rare_seller_batch

        if not isinstance(request, rare_seller_batch.Request):
            raise ValueError("Invalid seller estimate request")
        request.checked()
        # This deadline includes admission and opening, but cannot interrupt a
        # filesystem call already inside the operating system.
        deadline = time.monotonic() + 3.0
        stamp = request.context_stamp
        captured, semantic, mode = self._rare_context_capture()
        if captured != stamp or semantic is None:
            raise candidate_engine.CandidateSelectionChanged("Seller estimate inputs changed")

        def checkpoint() -> None:
            if self.stop_event.is_set() or (cancelled is not None and cancelled()):
                raise RareReadCancelled("Seller estimate cancelled")
            if stamp != self.rare_circuit_context_stamp:
                raise candidate_engine.CandidateSelectionChanged("Seller estimate inputs changed")
            if time.monotonic() >= deadline:
                raise TimeoutError("Seller estimate deadline")

        checkpoint()
        if self.writer is not None and not self.writer.barrier(max(0.0, deadline - time.monotonic())):
            raise candidate_engine.CandidateSelectionChanged("Seller journal commit pending")
        checkpoint()
        source = self.rare_nearby_source()
        if request.nearby.database_identity != source[:3] or request.nearby.database_generation != source[3]:
            raise candidate_engine.CandidateSelectionChanged("Seller list source changed")
        rules, moment = self.rules, self.clock()
        conn = self._read()
        personal_deadline: float | None = None
        interrupted = False
        personal_interrupted = False

        def progress() -> int:
            nonlocal interrupted, personal_interrupted
            if self.stop_event.is_set() or (cancelled is not None and cancelled()) or time.monotonic() >= deadline:
                interrupted = True
                return 1
            if personal_deadline is not None and time.monotonic() >= personal_deadline:
                personal_interrupted = True
                return 1
            return 0

        try:
            checkpoint()
            version = conn.execute("PRAGMA data_version").fetchone()[0]
            conn.execute("SAVEPOINT rare_seller_batch_inputs")
            conn.set_progress_handler(progress, 1000)
            try:
                selection = market_selection.load(conn)
                strict_status, strict_stamp = market_selection.initial_stamp_strict(conn)
                market_verified = strict_status in {"initial", "legacy", "received"} and strict_stamp == selection.stamp
                checkpoint()
                role_context = None
                if mode == "role":
                    roles = ship_role_reader.load(
                        conn, self._role_initial_settings, rules, moment, rare_goods_only=True
                    )
                    role_context = rare_role_context.from_snapshot(roles)
                    if role_context.status != "received" or role_context.semantic_key != semantic[1]:
                        raise candidate_engine.CandidateSelectionChanged("Seller role changed")
                    selected = {
                        "status": "received",
                        "source_kind": "role",
                        "capacity": role_context.planning.nominal_capacity,
                        "required_pad": role_context.planning.required_pad,
                        "role_identity": role_context.semantic_key,
                        "selection_key": None,
                        "maximum_jump_range": None,
                    }
                else:
                    ships = fleet.load(conn, rules, now=moment, selection=stamp[0][0])
                    selected = ships.get("selected") or {}
                checkpoint()
                if selected.get("status") != "received":
                    raise candidate_engine.CandidateSelectionChanged("Seller ship unavailable")

                def personal_facts(addresses: tuple[int, ...], rarity_budget: Any) -> dict[str, Any]:
                    nonlocal personal_deadline, personal_interrupted
                    selected_key = selected.get("selection_key")
                    if (
                        not isinstance(selected_key, tuple | list)
                        or len(selected_key) != 4
                        or not isinstance(selected_key[1], str)
                        or len(selected_key[1]) != 64
                    ):
                        return {
                            "facts_by_system": {},
                            "coverage": {
                                "complete": False,
                                "requested": len(addresses),
                                "examined": 0,
                                "reasons": ["personal_identity_unavailable"],
                            },
                        }
                    personal_deadline = min(time.monotonic() + 1.0, deadline - 0.5)
                    personal_interrupted = False

                    class PersonalDeadline(Exception):
                        pass

                    class PersonalCleanupError(RuntimeError):
                        pass

                    def personal_check() -> None:
                        checkpoint()
                        if time.monotonic() >= personal_deadline:
                            raise PersonalDeadline()

                    def cleanup(release: Callable[[], None]) -> None:
                        try:
                            conn.set_progress_handler(None, 0)
                            try:
                                release()
                            finally:
                                conn.set_progress_handler(progress, 1000)
                        except Exception as exc:
                            raise PersonalCleanupError("Personal snapshot cleanup failed") from exc

                    try:
                        personal_check()
                        with self._rare_source_lock:
                            revision = self._rare_personal_revision
                        fingerprint = trials.fingerprint(conn, self.settings, rules)
                        if repo.get_meta(conn, trials.META_KEY) != fingerprint:
                            return {
                                "facts_by_system": {},
                                "coverage": {
                                    "complete": False,
                                    "requested": len(addresses),
                                    "examined": 0,
                                    "reasons": ["personal_derivation_pending"],
                                },
                            }
                        received = rare_local.load_many(
                            conn,
                            rules,
                            now=moment,
                            power=self.power,
                            system_addresses=addresses,
                            checkpoint=personal_check,
                            cleanup=cleanup,
                            rarity_budget=rarity_budget,
                        )
                        personal_check()
                        with self._rare_source_lock:
                            stable = (
                                revision == self._rare_personal_revision
                                and not self._rare_personal_pending
                                and not self._rare_personal_needs_derive
                                and not self._rare_personal_failed
                                and not self._rare_personal_failed_batches
                            )
                        if not stable:
                            raise candidate_engine.CandidateSelectionChanged("Personal source changed")
                        return received
                    except (PersonalDeadline, sqlite3.Error) as exc:
                        checkpoint()
                        if isinstance(exc, sqlite3.Error) and not personal_interrupted:
                            raise
                        return {
                            "facts_by_system": {},
                            "coverage": {
                                "complete": False,
                                "requested": len(addresses),
                                "examined": 0,
                                "reasons": [
                                    "personal_deadline"
                                    if personal_interrupted or time.monotonic() >= personal_deadline
                                    else "personal_read_failed"
                                ],
                            },
                        }
                    finally:
                        personal_deadline = None
                        personal_interrupted = False

                result = rare_seller_batch.read(
                    conn,
                    request,
                    rules,
                    now=moment,
                    power=self.power,
                    selected=selected,
                    selection=selection,
                    checkpoint=checkpoint,
                    role_context=role_context,
                    facts_for_bs=personal_facts if mode == "session" else None,
                )
                checkpoint()
            finally:
                conn.set_progress_handler(None, 0)
                conn.execute("RELEASE rare_seller_batch_inputs")
            changed = conn.execute("PRAGMA data_version").fetchone()[0] != version
        finally:
            conn.close()
        checkpoint()
        if changed or self.rare_nearby_source() != source:
            raise candidate_engine.CandidateSelectionChanged("Seller source changed before admission")
        checkpoint()
        result.update(
            request=request,
            context_stamp=stamp,
            database_identity=source[:3],
            database_generation=source[3],
            market_selection_stamp=selection.stamp,
            market_selection_verified=market_verified,
            semantic_key=semantic,
            source_mode=mode,
            ship={
                name: selected.get(name)
                for name in ("selection_key", "at", "capacity", "maximum_jump_range", "source_kind")
            },
        )
        return result

    def mineral_search_context(self) -> mineral_search.Context:
        """Build an immutable mining choice from RAM; pending never means legacy."""
        with self._role_lock:
            snapshot = self.role_snapshot()
            methods, capacity, _pad, _problems = self._role_legacy_profile
        return mineral_role_context.from_snapshot(snapshot, methods=methods, capacity=capacity, rules=self.rules)

    def search_mineral(
        self,
        request: mineral_search.Request,
        context: mineral_search.Context,
        *,
        cancel: threading.Event | None = None,
    ) -> mineral_search.Result:
        """A local read-only search; no scheduler, enrichment or outbound work."""
        conn = self._read()
        try:
            with self._role_lock:
                generation = self._role_input_revision
                database_generation = self._role_database_revision
            rules = self.rules
            conn.execute("SAVEPOINT mineral_role_inputs")
            try:
                snapshot, legacy, version = self._read_role_inputs(conn)
                actual = mineral_role_context.from_snapshot(
                    snapshot, methods=legacy[0], capacity=legacy[1], rules=rules
                )
                if context.key != actual.key:
                    raise mineral_search.SearchFailure("settings_changed")
                result = mineral_search_reader.read(
                    conn,
                    request,
                    context,
                    rules,
                    received_at=iso_utc(self.clock()),
                    cancel=cancel,
                )
            finally:
                conn.execute("RELEASE mineral_role_inputs")
            if conn.execute("PRAGMA data_version").fetchone()[0] != version:
                fresh, fresh_legacy, _fresh_version = self._read_role_inputs(conn)
                current = mineral_role_context.from_snapshot(
                    fresh, methods=fresh_legacy[0], capacity=fresh_legacy[1], rules=rules
                )
                if current.key != context.key:
                    self._role_inputs_changed(N_("recherche modifiée"))
                    raise mineral_search.SearchFailure("settings_changed")
            with self._role_lock:
                if database_generation != self._role_database_revision:
                    raise mineral_search.SearchFailure("settings_changed")
            return replace(
                result,
                role_generation=generation,
                input_context_key=context.key,
                input_document_status=snapshot.document.status,
            )
        finally:
            conn.close()

    def mineral_result_current(self, result: mineral_search.Result) -> bool:
        """Admit a result only against a received current mining context."""
        with self._role_lock:
            if self._role_received_revision != self._role_input_revision:
                return False
            if (
                type(result.role_generation) is not int
                or self._role_generation_database.get(result.role_generation) != self._role_database_revision
            ):
                return False
            key, status = result.input_context_key, result.input_document_status
            if key is None and status is None:
                # Older pure results did not pass through the enriching worker.
                key = result.context.key
            elif (
                not isinstance(key, str)
                or not key
                or status not in ("absent", "valid")
                or self._role_snapshot is None
                or status != self._role_snapshot.document.status
                or status == "absent"
                and result.role_generation != self._role_input_revision
            ):
                return False
            try:
                return key == self.mineral_search_context().key
            except mineral_search.SearchFailure:
                return False

    def mining_ship(self) -> dict[str, Any] | None:
        """Ton dernier vaisseau équipé d'un outil de minage (`repo.Fleet.mining`) : nom, soute, outillage, méthodes
        qu'il permet, instant du Loadout ; None sans base ou sans un tel vaisseau. « Ce que j'évalue » en dit l'écart
        avec ton réglage, sans le changer (D195)."""
        try:
            conn = self._read()
        except FileNotFoundError:
            return None
        try:
            ship = repo.fleet(conn).mining
        except sqlite3.Error:
            log.warning("vaisseau de minage illisible", exc_info=True)
            return None
        finally:
            conn.close()
        if ship is None:
            return None
        return {
            "name": ship.name,
            "capacity": ship.capacity,
            "tools": ship.tools,
            "methods": sorted(self.rules.tool_methods(ship.tools)),
            "at": ship.at,
        }

    def reference_position(self) -> tuple[float, float, float] | None:
        conn = self._read()
        try:
            return candidate_engine._reference_position(conn, self.reference_system)
        finally:
            conn.close()

    def set_reference_system(self, name: str | None) -> dict[str, Any]:
        """Choisit le lieu de départ (None ou vide : suivre ta position). Le système doit être connu localement
        avec ses coordonnées. Mémorisé ; relance les candidats et, pour un lieu choisi, les marchés autour de
        lui."""
        wanted = self._checked_reference(name)
        self._reference_override = wanted or None
        self._local_inputs_revision = uuid4().hex
        self._advance_ranking_inputs()
        self.set_ui_state(REFERENCE_UI_KEY, wanted)
        self._request_safely("candidates", "départ", timedelta(seconds=2))
        if wanted:
            self._request_safely("markets", "départ", timedelta(seconds=5))
        self._emit("reference", {"name": self.reference_system})
        return self.reference_info()

    def ranking_prose(self) -> rank_prose.RankProseContext:
        """Capture the current interface prose and game client at a work boundary."""
        return rank_prose.RankProseContext(i18n.interface(), terms.current())

    def ranking_job_state(self) -> dict[str, Any]:
        """Read actual local scheduler facts without requesting or performing work."""
        job = next((item for item in self.scheduler.describe() if item["name"] == "candidates"), None)
        return {
            **(job or {}),
            "declared": job is not None,
            "jobs_enabled": self.settings.jobs_enabled,
            "available": bool(job is not None and self.settings.jobs_enabled and job["enabled"]),
        }

    @contextmanager
    def _ranking_read_lock(self):
        timeout = _ranking_read_timeout.get()
        if timeout is None:
            with self._job_lock:
                yield
            return
        _check_ranking_interest()
        with navigation_trace.phase("ranking_lock_wait"):
            acquired = self._job_lock.acquire(timeout=timeout)
        if not acquired:
            _check_ranking_interest()
            raise RankingReadBusy()
        try:
            _check_ranking_interest()
            yield
        finally:
            self._job_lock.release()

    def ranking_origin_ready(self) -> bool:
        """Return a nonblocking RAM hint, never a ranking admission."""
        origin, writer = self._ranking_origin, self._job_conn
        return bool(not self.stop_event.is_set() and origin is not None and origin.active and origin.writer is writer)

    def ranking_comparison_possible(self) -> bool:
        """A sheet comparison needs a current native publication before reading any rows."""
        publication = self._ranking_publication
        return bool(publication is not None and publication.current and publication.origin is self._ranking_origin)

    def prepare_ranking_origin(self) -> bool:
        """Open the current writer's ranking origin on a worker, without admitting a ranking."""
        with self._ranking_read_lock():
            if self.stop_event.is_set() or self._job_conn is None:
                return False
            writer = self._job_conn
            if self._ranking_origin is None:
                origin = open_origin(writer)
                if self.stop_event.is_set() or self._job_conn is not writer:
                    origin.invalidate()
                    return False
                self._ranking_origin = origin
                self._advance_ranking_inputs()
            return self.ranking_origin_ready()

    def _ranking_acquire(
        self,
        usage: str,
        *,
        prose: rank_prose.RankProseContext | None = None,
        locked: bool = False,
        _captured_roles: list[Any] | None = None,
        _dated_owner: list[Any] | None = None,
        report_read_error: bool = False,
    ):
        """Receive one ranking decision and keep its reader snapshot open for the caller.

        The caller must close the returned ExitStack. ``locked`` is only for
        existing owners already holding the non-reentrant job lock.
        """
        stack = ExitStack()

        def refused(reason: str) -> None:
            if usage == "destinations":
                ranking_diagnostics.info("read_acquire_refused reason=%s", reason)

        try:
            with nullcontext() if locked else self._ranking_read_lock():
                if self.stop_event.is_set() or self._job_conn is None:
                    refused("stopped_or_writer_missing")
                    return None
                if self._ranking_origin is None:
                    self._ranking_origin = open_origin(self._job_conn)
                    self._advance_ranking_inputs()
                origin = self._ranking_origin
                if origin.writer is not self._job_conn:
                    refused("writer_changed")
                    return None
                epoch, publication = self._ranking_epoch, self._ranking_publication
                owner = (
                    _RankingDatedOwner(self, origin, origin._lease, self._ranking_dated_versions())
                    if usage == "destinations" and _dated_owner is not None
                    else None
                )
                reader = stack.enter_context(origin.open_reader())
            source = reader.connection
            if _ranking_read_cancel.get() is not None:
                stack.enter_context(_ranking_filter_reader(source))
            received = self._received_ranking_roles(source)
            if received is None:
                stack.close()
                refused("ship_receipt_changed")
                return None
            roles, legacy = received
            settings = self._role_worker_settings(roles, legacy)
            plain_rules, plain_source = self._plain_ranking_rules()
            projection = prose or self.ranking_prose()
            if projection.key != self.ranking_prose().key:
                stack.close()
                refused("language_changed")
                return None
            _arg, used_roles, _methods = self._ranking_evaluation_inputs(
                source, roles, legacy, settings, plain_rules, self.clock()
            )
            context = self._ranking_context(
                source,
                roles,
                legacy,
                used_roles,
                settings,
                plain_rules,
                plain_source,
                self.reference_system,
                projection,
                market_selection.load(source),
            )
            if frozenset(self.activities) != frozenset(context["activities"]):
                stack.close()
                refused("activity_selection_changed")
                return None
            limits = ranking_admission.RankingLimits(
                candidate_engine.RANKING_MAX_ROWS,
                candidate_engine.RANKING_MAX_ROW_BYTES,
                candidate_engine.RANKING_MAX_SPOOL_BYTES,
                candidate_engine.RANKING_MAX_PARAMETERS_BYTES,
            )
            current = ranking_admission.read_context(
                origin, reader, settings, plain_rules, context=context, limits=limits
            )
            with nullcontext() if locked else self._ranking_read_lock():
                if self._ranking_origin is not origin or (
                    not self._ranking_dated_owner_current(owner) if owner is not None else self._ranking_epoch != epoch
                ):
                    stack.close()
                    refused("origin_or_owner_changed")
                    return None
                decision = ranking_admission.qualify_use(
                    current.head_proof, current, usage=usage, publication=publication
                )
            if _captured_roles is not None and decision.state == "current":
                _captured_roles.append(copy.deepcopy(used_roles))
            if _dated_owner is not None:
                _dated_owner.append(owner)
            return stack, current, decision, epoch, publication
        except (
            ranking_admission.RankingAdmissionError,
            RankingOriginError,
            repo.CandidateWriteError,
            sqlite3.Error,
            OSError,
            ValueError,
        ) as exc:
            stack.close()
            _check_ranking_interest()
            if usage == "destinations":
                ranking_diagnostics.info("read_acquire_failure category=%s", ranking_diagnostics.error(exc))
            if report_read_error and isinstance(exc, (sqlite3.Error, OSError)):
                raise
            return None
        except BaseException:
            # This stack was not transferred to the caller. Preserve the
            # original exception even if closing a reader itself fails.
            try:
                stack.close()
            except BaseException:  # noqa: BLE001 - do not mask the original failure
                pass
            raise

    def ranking_still_current(self, epoch: str) -> bool:
        """Reacquire current source and writer timeline; an epoch alone is not proof."""
        if type(epoch) is not str:
            return False
        acquired = self._ranking_acquire("current_comparison")
        if acquired is None:
            return False
        stack, current, decision, actual_epoch, publication = acquired
        try:
            return (
                actual_epoch == epoch
                and decision.state == "current"
                and self._ranking_finish(current, actual_epoch, publication, "current_comparison").state == "current"
            )
        finally:
            stack.close()

    def _advance_ranking_inputs(self) -> None:
        """Revoke both displayed reads and calculations on a configuration or owner transition."""
        self._ranking_calculation_epoch = self._ranking_epoch = uuid4().hex

    def ranking_epoch(self) -> str:
        """Return the current opaque RAM token, without SQL or source admission."""
        return self._ranking_epoch

    def ranking_epoch_matches(self, epoch: object) -> bool:
        """Reject an older RAM token; this alone never proves source freshness."""
        return type(epoch) is str and epoch == self.ranking_epoch()

    def _ranking_dated_versions(self) -> tuple[Any, ...]:
        """Read relevant RAM owners without the broad epoch or live-event count."""
        roles = self.role_editor_generation() if self._ranking_needs_fleet() else None
        if self.stop_event.is_set() or (roles is not None and (roles[1] != roles[2] or self.role_snapshot() is None)):
            raise ranking_admission.RankingAdmissionError("Ranking roles are not received")
        with self._configuration_source_lock:
            configuration = self._configuration_source_generation
        with self._configuration_term_lock:
            term_generation = self._configuration_term_generation
        return (
            self._rules_owner.stamp(self.rules, self._rules_source),
            configuration,
            term_generation,
            roles,
            self._local_inputs_revision,
            0 if self._reference_override else self.live.departure_revision(),
            self.reference_system,
            self.ranking_prose().key,
            self.settings,
            frozenset(self.activities),
            self.mining_methods,
            self.mining_capacity,
            self._ranking_dated_barrier,
        )

    def _ranking_dated_owner_current(self, owner: object) -> bool:
        """Check the captured RAM owners without waiting for W."""
        if (
            type(owner) is not _RankingDatedOwner
            or owner.engine is not self
            or self.stop_event.is_set()
            or self._ranking_origin is not owner.origin
            or not owner.origin.active
            or self._job_conn is not owner.origin.writer
            or getattr(owner.origin.writer, "_lease", None) is not owner.lease
            or owner.lease.closed
            or owner.lease.handle is None
        ):
            return False
        try:
            return owner.versions == self._ranking_dated_versions()
        except (ranking_admission.RankingAdmissionError, ValueError):
            return False

    def ranking_dated_owner_matches(self, owner: object) -> bool:
        """Fence an actually received dated response using RAM only."""
        return (
            type(owner) is _RankingDatedOwner
            and owner in self._ranking_dated_owners
            and self._ranking_dated_owner_current(owner)
        )

    def _ranking_destinations_finish(self, current, decision, epoch, publication, owner):
        """Keep strict current admission, or receive compatibility in one final R2."""
        if not self._ranking_dated_owner_current(owner):
            return ranking_admission.RankingUse("unavailable", "owner_generation_changed")
        if decision.state == "current":
            try:
                strict = self._ranking_finish(current, epoch, publication, "current_comparison")
            except (ship_role_reader.RoleReadFailure, candidate_engine.CandidateSelectionChanged):
                strict = ranking_admission.RankingUse("unavailable", "context_changed")
            if strict.state == "current":
                return strict
        try:
            with self._ranking_read_lock():
                if not self._ranking_dated_owner_current(owner):
                    return ranking_admission.RankingUse("unavailable", "owner_generation_changed")
                with current.origin.open_reader() as reader, _ranking_filter_reader(reader.connection):
                    source = reader.connection
                    received = self._received_ranking_roles(source)
                    if received is None:
                        return ranking_admission.RankingUse("unavailable", "role_context_changed")
                    roles, legacy = received
                    settings = self._role_worker_settings(roles, legacy)
                    rules, rules_source = self._plain_ranking_rules()
                    _arg, used_roles, _methods = self._ranking_evaluation_inputs(
                        source, roles, legacy, settings, rules, self.clock()
                    )
                    context = self._ranking_context(
                        source,
                        roles,
                        legacy,
                        used_roles,
                        settings,
                        rules,
                        rules_source,
                        self.reference_system,
                        self.ranking_prose(),
                        market_selection.load(source),
                    )
                    if frozenset(self.activities) != frozenset(context["activities"]):
                        return ranking_admission.RankingUse("unavailable", "activity_context_changed")
                    received = ranking_admission.read_context(
                        current.origin, reader, settings, rules, context=context, limits=current.limits
                    )
                    result = ranking_admission.qualify_dated_snapshot(current, received)
                    if not self._ranking_dated_owner_current(owner):
                        return ranking_admission.RankingUse("unavailable", "owner_generation_changed")
                    if result.state == "dated":
                        self._ranking_dated_owners.add(owner)
                    return result
        except (
            ranking_admission.RankingAdmissionError,
            RankingOriginError,
            ship_role_reader.RoleReadFailure,
            candidate_engine.CandidateSelectionChanged,
            repo.CandidateWriteError,
            sqlite3.Error,
            OSError,
            ValueError,
        ):
            return ranking_admission.RankingUse("unavailable", "context_changed")

    def _ranking_finish(self, current, epoch, publication, usage, *, locked: bool = False):
        """Requalify the same live reader and current RAM inputs before returning."""
        # An automatic decision requires the original reader's source timeline to still be current.
        # Its fleet and market inputs can be rebuilt on that reader between two short writer checks.
        strict_reader = usage == "automatic" and not locked
        whole_read = nullcontext if locked or strict_reader else self._ranking_read_lock
        writer_check = self._ranking_read_lock if strict_reader else nullcontext
        with whole_read():
            try:
                with writer_check():
                    if (
                        self.stop_event.is_set()
                        or self._ranking_origin is not current.origin
                        or self._job_conn is not current.origin.writer
                        or self._ranking_epoch != epoch
                    ):
                        return ranking_admission.RankingUse("unavailable", "origin_changed")
                    # Destinations may show a compatible dated reader after an unrelated write.
                    finish_timeline = (
                        current.origin.check_writer(current.origin.writer)
                        if usage == "destinations"
                        else current.timeline
                    )
                    if strict_reader and (
                        self._ranking_publication is not publication
                        or not current.origin.check_writer(current.origin.writer).same_sources(finish_timeline)
                    ):
                        return ranking_admission.RankingUse("unavailable", "owner_generation_changed")
                    owner_versions = self._ranking_job_versions()
                    if owner_versions[0] != epoch:
                        return ranking_admission.RankingUse("unavailable", "owner_generation_changed")
                source = current.reader.connection if strict_reader else current.origin.writer
                received = self._received_ranking_roles(source)
                if received is None:
                    return ranking_admission.RankingUse("unavailable", "role_context_changed")
                roles, legacy = received
                settings = self._role_worker_settings(roles, legacy)
                plain_rules, plain_source = self._plain_ranking_rules()
                _arg, used_roles, _methods = self._ranking_evaluation_inputs(
                    source, roles, legacy, settings, plain_rules, self.clock()
                )
                context = self._ranking_context(
                    source,
                    roles,
                    legacy,
                    used_roles,
                    settings,
                    plain_rules,
                    plain_source,
                    self.reference_system,
                    self.ranking_prose(),
                    market_selection.load(source),
                )
                if frozenset(self.activities) != frozenset(context["activities"]):
                    return ranking_admission.RankingUse("unavailable", "activity_context_changed")
                refreshed = ranking_admission.read_context(
                    current.origin,
                    current.reader,
                    settings,
                    plain_rules,
                    context=context,
                    limits=current.limits,
                )
                with writer_check():
                    if strict_reader and (
                        self._ranking_origin is not current.origin
                        or self._job_conn is not current.origin.writer
                        or self._ranking_publication is not publication
                    ):
                        return ranking_admission.RankingUse("unavailable", "origin_changed")
                    result = ranking_admission.qualify_use(
                        refreshed.head_proof, refreshed, usage=usage, publication=publication
                    )
                    if (
                        self._ranking_job_versions() != owner_versions
                        or not current.origin.check_writer(current.origin.writer).same_sources(finish_timeline)
                        or self._ranking_epoch != epoch
                        or self.stop_event.is_set()
                    ):
                        return ranking_admission.RankingUse("unavailable", "owner_generation_changed")
                    return result
            except (
                ranking_admission.RankingAdmissionError,
                RankingOriginError,
                repo.CandidateWriteError,
                sqlite3.Error,
                OSError,
                ValueError,
            ):
                return ranking_admission.RankingUse("unavailable", "context_changed")

    def _ranking_head_presence(self) -> tuple[str, str]:
        """Observe run presence on a stable leased snapshot, without admitting it.

        An empty received run and a legacy run are both present. If the job
        writer is not open yet, the temporary origin remains read-only.
        """
        with self._ranking_read_lock():
            epoch = self._ranking_epoch
            if self.stop_event.is_set():
                return "unknown", epoch
            path = self.settings.db_path
            owned_writer = None
            origin = None
            writer = self._job_conn
            try:
                if writer is None:
                    owned_writer = db.connect_readonly(path)
                    writer = owned_writer
                elif self._job_conn_path != str(path):
                    return "unknown", epoch
                origin = open_origin(writer)
                with origin.open_reader() as reader:
                    row = reader.connection.execute("SELECT EXISTS(SELECT 1 FROM candidate_runs LIMIT 1)").fetchone()
                    reader.check()
                    if (
                        row is None
                        or row[0] not in (0, 1)
                        or self.stop_event.is_set()
                        or self._ranking_epoch != epoch
                        or self.settings.db_path != path
                        or (owned_writer is None and self._job_conn is not writer)
                        or (owned_writer is not None and self._job_conn is not None)
                        or not origin.check_writer(writer).same_sources(reader.baseline)
                        or self.stop_event.is_set()
                        or self._ranking_epoch != epoch
                        or self.settings.db_path != path
                        or (owned_writer is None and self._job_conn is not writer)
                        or (owned_writer is not None and self._job_conn is not None)
                    ):
                        return "unknown", epoch
                    return ("present" if row[0] else "absent"), epoch
            except (RankingOriginError, sqlite3.Error, OSError, db.UsageError, ValueError):
                return "unknown", epoch
            finally:
                if origin is not None:
                    origin.close()
                if owned_writer is not None:
                    owned_writer.close()

    def candidates_page(
        self,
        spec: Any,
        sort: Any,
        limit: int,
        *,
        prose: rank_prose.RankProseContext | None = None,
        offset: int = 0,
        filter_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Page de la dernière table, filtrée et triée par la base, distances depuis le lieu de départ du moment."""
        context = prose or self.ranking_prose()
        dated_owner = []
        reason = "unqualified"
        try:
            acquired = self._ranking_acquire(
                "destinations", prose=context, _dated_owner=dated_owner, report_read_error=True
            )
        except (sqlite3.Error, OSError):
            acquired, reason = None, "read_failed"
        if acquired is None:
            _log_ranking_read_refusal("acquire", reason)
            presence, presence_epoch = self._ranking_head_presence()
            return {
                "run": None,
                "rows": [],
                "total": 0,
                "filtered": 0,
                "ranking_state": "unavailable",
                "ranking_reason": reason,
                "ranking_snapshot_at": None,
                "ranking_epoch": presence_epoch,
                "ranking_head_presence": presence,
                "ranking_job": self.ranking_job_state(),
                "prose_context": context,
            }
        stack, current, decision, epoch, publication = acquired
        try:
            conn = current.reader.connection
            if decision.state == "unavailable":
                _log_ranking_read_refusal("qualify", decision.reason)
                presence, presence_epoch = self._ranking_head_presence()
                return {
                    "run": None,
                    "rows": [],
                    "total": 0,
                    "filtered": 0,
                    "ranking_state": "unavailable",
                    "ranking_reason": _closed_ranking_reason(decision.reason),
                    "ranking_snapshot_at": None,
                    "ranking_epoch": epoch,
                    "ranking_head_presence": presence if presence_epoch == epoch else "unknown",
                    "ranking_job": self.ranking_job_state(),
                    "prose_context": context,
                }
            reference = (
                candidate_engine._reference_position(conn, self.reference_system)
                if decision.state == "current"
                else None
            )
            page = views.candidates_page(
                conn, spec, sort, limit, now=filter_at or self.clock(), reference=reference, offset=offset
            )
            final = self._ranking_destinations_finish(current, decision, epoch, publication, dated_owner[0])
            if final.state == "unavailable":
                _log_ranking_read_refusal("finish", final.reason)
                presence, presence_epoch = self._ranking_head_presence()
                return {
                    "run": None,
                    "rows": [],
                    "total": 0,
                    "filtered": 0,
                    "ranking_state": "unavailable",
                    "ranking_reason": _closed_ranking_reason(final.reason),
                    "ranking_snapshot_at": None,
                    "ranking_epoch": epoch,
                    "ranking_head_presence": presence if presence_epoch == epoch else "unknown",
                    "ranking_job": self.ranking_job_state(),
                    "prose_context": context,
                }
            if decision.state == "current" and final.state == "dated" and reference is not None:
                page = views.candidates_page(
                    conn, spec, sort, limit, now=filter_at or self.clock(), reference=None, offset=offset
                )
            selection = market_selection.load(conn)
            page["market_selection_stamp"] = selection.stamp
            page["market_selection_pending"] = self._selection_pending(page.get("run"), selection.stamp)
            page["prose_context"] = context
            page["ranking_compatibility"] = rank_prose.run_compatibility(
                (page.get("run") or {}).get("parameters"),
                context,
                selection_stamp=selection.stamp,
                checks_signature=checks.SIGNATURE,
            )
            page["ranking_job"] = self.ranking_job_state()
            page["ranking_state"] = final.state
            if final.state == "dated":
                page["ranking_dated_owner"] = dated_owner[0]
            page["ranking_snapshot_at"] = final.snapshot_at
            page["ranking_epoch"] = epoch
            presence, presence_epoch = self._ranking_head_presence()
            page["ranking_head_presence"] = presence if presence_epoch == epoch and presence == "present" else "unknown"
            for row in page.get("rows") or []:
                row["market_selection_pending"] = page["market_selection_pending"]
            return page
        finally:
            stack.close()

    def inspect_destinations(self, systems, filters, *, local_request=None):
        if not 1 <= len(systems) <= 3:
            raise ValueError("Select one to three systems")
        context = self.ranking_prose()
        if local_request is not None:
            try:
                with terms.using(context.terms_code):
                    data = self._local_ranking.inspect(
                        local_request, systems, filters, self.clock(), self.rules, context
                    )
                    missing = [row for row in data["rows"] if "absent" in row]
                    if missing:
                        conn = self._read()
                        try:
                            for row in missing:
                                row["absent"] = destination_inspection.absence_evidence(
                                    conn, row["address"], row["name"], self.rules, context.lang, context.terms_code
                                )
                        finally:
                            conn.close()
                return data if self._local_ranking.is_request_current(local_request) else None
            except (ValueError, sqlite3.Error, repo.CandidateWriteError):
                return None
        dated_owner = []
        try:
            acquired = self._ranking_acquire("destinations", prose=context, _dated_owner=dated_owner)
        except (RankingReadBusy, ValueError, sqlite3.Error):
            return None
        if acquired is None:
            return None
        stack, current, decision, epoch, publication = acquired
        try:
            if decision.state not in ("current", "dated"):
                return None
            conn = current.reader.connection
            reference = (
                candidate_engine._reference_position(conn, self.reference_system)
                if decision.state == "current"
                else None
            )
            with terms.using(context.terms_code):
                rows = destination_inspection.inspect(
                    conn,
                    current.head.run_id,
                    systems,
                    filters,
                    self.clock(),
                    self.rules,
                    context.lang,
                    context.terms_code,
                    reference,
                )
            final = self._ranking_destinations_finish(current, decision, epoch, publication, dated_owner[0])
            if final.state != decision.state or rows is None:
                return None
            return {"rows": rows, "at": final.snapshot_at}
        except (ValueError, sqlite3.Error, repo.CandidateWriteError):
            log.warning("Could not inspect selected destinations", exc_info=True)
            return None
        finally:
            stack.close()

    def historical_candidates_page(
        self,
        spec: Any,
        sort: Any,
        limit: int,
        *,
        prose: rank_prose.RankProseContext | None = None,
        offset: int = 0,
        filter_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Read a proved stored head for display only, without admitting current use.

        One leased readonly snapshot owns the head, proof and page. This is not
        a RankingUse, a current-context comparison or a full payload digest check.
        """
        epoch = self.ranking_epoch()
        settings = self.settings
        path = settings.db_path

        def unavailable(reason: str) -> dict[str, Any]:
            return {
                "run": None,
                "rows": [],
                "total": 0,
                "filtered": 0,
                "ranking_state": "unavailable",
                "ranking_reason": reason,
                "ranking_snapshot_at": None,
                "ranking_epoch": epoch,
                "historical_context": None,
            }

        def source_unchanged(identity: tuple[int, int]) -> bool:
            if self.stop_event.is_set() or self.settings is not settings or self.settings.db_path != path:
                return False
            if self.ranking_epoch() != epoch:
                return False
            stat_result = path.stat()
            return (stat_result.st_dev, stat_result.st_ino) == identity

        if (
            type(limit) is not int
            or not 1 <= limit <= present.ROWS_MAX
            or type(offset) is not int
            or not 0 <= offset <= 2**31 - 1
            or self.stop_event.is_set()
        ):
            return unavailable("unqualified")
        connection = None
        try:
            before = path.stat()
            identity = before.st_dev, before.st_ino
            connection = db.connect_readonly(path)
            connection.execute("SAVEPOINT historical_candidates")
            connection.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
            if not source_unchanged(identity) or not connection.in_transaction:
                return unavailable("source_changed")
            maximum = candidate_engine.RANKING_MAX_PARAMETERS_BYTES
            run = repo.candidate_head_run(connection, max_parameters_bytes=maximum)
            if run is None:
                if connection.in_transaction and source_unchanged(identity):
                    return {**unavailable("unqualified"), "ranking_head_presence": "absent"}
                return unavailable("source_changed")
            head = repo.candidate_head_token(connection, max_parameters_bytes=maximum)
            if head.run_id is None:
                return unavailable("unqualified")
            proof = ranking_admission.historical_head(run["parameters"])
            if (
                type(proof) is not ranking_admission.HistoricalHead
                or proof.run_id != head.run_id
                or proof.head_revision != head.revision
                or proof.run_id != run["run_id"]
                or proof.count != run["candidate_count"]
                or proof.count > candidate_engine.RANKING_MAX_ROWS
            ):
                return unavailable("invalid_provenance")
            parameters = run["parameters"]
            policy = parameters.get(ranking_admission.MINING_POLICY_PARAMETER)
            legacy_mining_policy = type(policy) is not int or policy != ranking_admission.MINING_POLICY_VERSION
            recorded_reference = run.get("reference_system")
            if type(recorded_reference) is not str or not recorded_reference.strip():
                recorded_reference = None
            if recorded_reference is None and (
                getattr(spec, "max_distance", None) is not None or any(key == "distance" for key, _ in sort or ())
            ):
                return unavailable("historical_reference_unknown")
            recorded_activities = parameters.get("activities")
            preview = None
            distance_origin = None
            position = None
            if (
                not legacy_mining_policy
                and isinstance(recorded_activities, list)
                and all(isinstance(item, str) for item in recorded_activities)
                and frozenset(recorded_activities) != self.activities
            ):
                # Only keep former winners that are still eligible. The next
                # calculation can promote a different activity in other systems.
                preview = frozenset(self.activities)
                if {loops.TRANSPORT, loops.FLOOD} <= preview:
                    preview = preview | {loops.COMBINED}
                departure = self.reference_system
                if recorded_reference and departure != recorded_reference:
                    position = candidate_engine._reference_position(connection, departure)
                    if position is not None:
                        distance_origin = departure
            context = prose or self.ranking_prose()
            with terms.using(context.terms_code):
                page = views.candidates_page(
                    connection,
                    spec,
                    sort,
                    limit,
                    now=filter_at or self.clock(),
                    reference=position,
                    offset=offset,
                    neutral_historical=legacy_mining_policy,
                    preview_activities=preview,
                )
            if not connection.in_transaction or not source_unchanged(identity):
                return unavailable("source_changed")
            if not page.get("run") or page["run"].get("run_id") != proof.run_id:
                return unavailable("invalid_provenance")
            if recorded_reference is None:
                for row in page["rows"]:
                    row["distance_ly"] = None
            if legacy_mining_policy:
                for row in page["rows"]:
                    row["mining_policy_legacy"] = True

            def recorded_text(value: Any) -> str | None:
                return value if type(value) is str and value else None

            methods = parameters.get("mining_methods")
            methods = (
                list(methods)
                if type(methods) is list and methods and all(type(item) is str and item in METHODS for item in methods)
                else None
            )
            pad = parameters.get("required_pad")
            stored_terms = parameters.get(candidate_engine.TERMS_PARAMETER)
            language = parameters.get(rank_prose.PROSE_LANGUAGE_PARAMETER)
            prose_version = parameters.get(rank_prose.PROSE_VERSION_PARAMETER)
            historical_context = {
                "run_id": proof.run_id,
                "snapshot_at": proof.snapshot_at,
                "generated_at": (
                    run.get("generated_at") if present.valid_snapshot_time(run.get("generated_at")) else None
                ),
                "power": recorded_text(run.get("power")),
                "mode": recorded_text(run.get("mode")),
                "reference_system": recorded_reference,
                "required_pad": pad if type(pad) is str and pad in PAD_RANK else None,
                "rules_reference_date": recorded_text(parameters.get("rules_reference_date")),
                "terms": stored_terms if type(stored_terms) is str and stored_terms in terms.LANGS else None,
                "prose_language": language if type(language) is str and language in terms.LANGS else None,
                "prose_version": prose_version if type(prose_version) is int and prose_version >= 1 else None,
                "mining_methods": methods,
                "ship_configuration_recorded": bool(
                    candidate_engine.received_ship_catalogue(parameters.get(candidate_engine.FLEET_CATALOGUE_PARAMETER))
                    or any((row.get("evidence") or {}).get("activity_ships") for row in page["rows"])
                ),
                "mining_policy_legacy": legacy_mining_policy,
                "activity_preview": preview is not None,
                "distance_origin": distance_origin,
            }
            return {
                **page,
                "ranking_state": "historical",
                "ranking_snapshot_at": proof.snapshot_at,
                "ranking_epoch": epoch,
                "historical_context": historical_context,
            }
        except (
            sqlite3.Error,
            OSError,
            db.UsageError,
            repo.CandidateWriteError,
            ranking_admission.RankingAdmissionError,
            ValueError,
            TypeError,
            OverflowError,
        ):
            return unavailable("read_failed")
        finally:
            if connection is not None:
                connection.close()

    def latest_run(self) -> tuple[int, str] | None:
        """Identité de la dernière table de candidats (numéro, date) : savoir sans la relire si elle a changé."""
        acquired = self._ranking_acquire("destinations")
        if acquired is None:
            return None
        stack, current, decision, epoch, publication = acquired
        try:
            if decision.state == "unavailable":
                return None
            final = self._ranking_finish(current, epoch, publication, "destinations")
            if final.state == "unavailable" or current.head.run_id is None or final.snapshot_at is None:
                return None
            return current.head.run_id, final.snapshot_at
        finally:
            stack.close()

    @staticmethod
    def _selection_pending(run: Any, stamp: str) -> bool:
        """Older rankings remain identifiable while their local replacement is pending."""
        if run is None:
            return True
        raw = run["parameters"]
        try:
            parameters = json.loads(raw) if isinstance(raw, str) else raw
        except (ValueError, TypeError):
            parameters = None
        return not isinstance(parameters, dict) or parameters.get(market_selection.PARAMETER) != stamp

    def market_selection_stamp(self) -> str:
        """Read the committed revision without scheduling any job."""
        conn = self._read()
        try:
            return market_selection.load(conn).stamp
        finally:
            conn.close()

    def initial_market_selection_stamp(self) -> tuple[str, str | None]:
        """Read a bounded strict initial market choice on a local worker."""
        try:
            conn = self._read()
            try:
                return market_selection.initial_stamp_strict(conn)
            finally:
                conn.close()
        except (sqlite3.Error, OSError, db.UsageError):
            return "unavailable", None

    def candidate_choices(self) -> dict[str, Any]:
        """Valeurs des listes déroulantes de la dernière table, recalculées seulement quand la table change ; sous
        `lead`, ce que chaque activité rapporte et où elle est en tête (menu « Activité en tête »), lus dans la même
        passe (`views.candidate_choices`)."""

        def empty():
            return {
                "power": [],
                "state": [],
                "method": [],
                "activity": [],
                "bgs": [],
                "doing": [],
                "lead": {},
                "_ranking_epoch": self.ranking_epoch(),
                "_ranking_state": "unavailable",
                "_ranking_snapshot_at": None,
            }

        dated_owner = []
        with navigation_trace.phase("choices_acquire"):
            acquired = self._ranking_acquire("destinations", _dated_owner=dated_owner)
        if acquired is None:
            return empty()
        stack, current, decision, epoch, publication = acquired
        try:
            if decision.state == "unavailable":
                return empty()
            cache_key = (
                epoch,
                current.head.revision,
                current.timeline.source_key,
                current.context_digest,
                decision.state,
            )
            cached = self._choices_cache
            if cached is not None and cached[0] == cache_key:
                with navigation_trace.phase("choices_cache"):
                    choices = cached[1]
            else:
                with navigation_trace.phase("choices_values"):
                    try:
                        choices = dict(views.candidate_choices(current.reader.connection))
                    except sqlite3.OperationalError:
                        _check_ranking_interest()
                        raise
            _check_ranking_interest()
            with navigation_trace.phase("choices_validation"):
                final = self._ranking_destinations_finish(current, decision, epoch, publication, dated_owner[0])
                _check_ranking_interest()
            if final.state == "unavailable":
                return empty()
            if final.state != decision.state:
                cache_key = (*cache_key[:-1], final.state)
            self._choices_cache = (cache_key, choices)
            return {
                **choices,
                **({"ranking_dated_owner": dated_owner[0]} if final.state == "dated" else {}),
                "_ranking_epoch": epoch,
                "_ranking_state": final.state,
                "_ranking_snapshot_at": final.snapshot_at,
            }
        finally:
            stack.close()

    def known_systems(self) -> int | None:
        """Combien de systèmes Emerit connaît (l'état vide « base presque vide » des Destinations) ; None sans base."""
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return None
        try:
            return int(conn.execute("SELECT COUNT(*) FROM systems").fetchone()[0])
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    # --- état d'interface mémorisé (tri, filtres) ------------------------------------------------------------

    def ui_state(self, key: str, default: str | None = None) -> str | None:
        """Valeur mémorisée par la fenêtre (clé `ui:<key>` de la table meta), ou `default`.

        Lue sur une connexion de lecture, sans `_job_lock` : une tâche qui télécharge ne retarde plus l'ouverture
        de la fenêtre, qui relit ici ses filtres, son tri et ses largeurs de colonnes.
        """
        conn = self._read()
        try:
            return repo.get_meta(conn, f"ui:{key}", default)
        finally:
            conn.close()

    def set_ui_state(self, key: str, value: str) -> None:
        writer_queue = self._writes

        def save_display(_conn: sqlite3.Connection) -> bool:
            return self._ranking_display_writer.save(key, value)

        def write(conn: sqlite3.Connection) -> bool:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (f"ui:{key}",)).fetchone()
            if row is not None and row[0] == value:
                return False
            repo.set_meta(conn, f"ui:{key}", value)
            return True

        def settled(handle: _WriteHandle) -> None:
            if (
                handle.committed
                and handle.error is None
                and handle.receipt is True
                and self.settings.jobs_enabled
                and not self.stop_event.is_set()
            ):
                self._request_safely("candidates", "interface", timedelta(seconds=2))

        label = f"état d'interface {key}"
        if type(key) is str and type(value) is str and key in DISPLAY_PREFERENCES:
            handle = writer_queue.submit(label, save_display, on_settled=settled, owns_transaction=True)
            if not self.background_writes:
                handle.result(WINDOW_WRITE_TIMEOUT)
        else:
            self._write(label, write, on_settled=settled)

    def startup_options(self) -> dict[str, startup_preferences.Value]:
        """Return confirmed next-launch choices without querying SQLite on the window thread."""
        with self._startup_options_lock:
            return self._startup_options_next.copy()

    def save_startup_options(self, changes: Mapping[str, object]) -> _WriteHandle:
        """Queue one atomic preference edit without changing the running services."""
        settings = self.settings
        if self.stop_event.is_set() or not changes or changes.keys() & settings.locked_startup_options:
            raise ValueError("Cannot save these startup preferences")
        requested = startup_preferences.validate(changes, self.startup_options())

        def write(conn: sqlite3.Connection) -> dict[str, startup_preferences.Value]:
            return startup_preferences.save(conn, settings, requested)

        def settled(handle: _WriteHandle) -> None:
            if handle.committed:
                with self._startup_options_lock:
                    self._startup_options_next.update(handle.receipt)

        return self._writes.submit(tr("Réglages"), write, on_settled=settled)

    def save_interface_language(self, code: str, *, expected_settings: Settings, token: int) -> _WriteHandle:
        """Submit one language choice without a foreground wait or optimistic cache."""
        if (
            type(code) is not str
            or code not in i18n.LANGUAGES
            or type(token) is not int
            or token <= 0
            or self.settings is not expected_settings
        ):
            raise interface_language.Refused("Interface language choice refused before submission")
        writer = self._writes
        path = expected_settings.db_path

        def current() -> bool:
            return (
                self.settings is expected_settings
                and self.settings.db_path == path
                and self._writes is writer
                and writer.db_path == path
                and not self.stop_event.is_set()
            )

        if not current():
            raise interface_language.Refused("Interface language choice refused before submission")

        def write(conn: sqlite3.Connection) -> interface_language.Receipt:
            if not current():
                raise RuntimeError("Interface language context changed after submission")
            repo.set_meta(conn, f"ui:{i18n.LANGUAGE_KEY}", code)
            return interface_language.Receipt(token, code)

        try:
            return writer.submit(tr("langue d'interface"), write)
        except Exception as exc:
            # Only the validations above can certify that submit was never called.
            raise RuntimeError("Interface language submission could not be confirmed") from exc

    # --- termes du jeu (décision 3 de la refonte) ---------------------------------------------------------------

    def game_terms(self) -> str | None:
        """Le réglage « Termes du jeu » : « fr » (client français), « en » (client anglais), ou None, ceux de la
        langue de l'interface (méta `ui:game_terms` absente)."""
        try:
            return terms.parse_choice(self.ui_state(terms.SETTING_KEY))
        except Exception:  # noqa: BLE001 - base absente au premier lancement : la langue de l'interface
            return None

    def apply_game_terms(self) -> str:
        """Pose les termes d'affichage d'après le réglage et la langue de l'interface active ; rend leur langue. Au
        lancement de la fenêtre, un classement rangé dans d'autres termes est recalculé (`_rank_in_terms`)."""
        active = self._install_configuration_terms(terms.resolve(self.game_terms(), i18n.current()))
        self._rank_in_terms(active)
        return active

    def _install_configuration_terms(self, code: str | None) -> str:
        """Install active terms and receive one optional annotation before notification."""
        with self._configuration_term_lock:
            active = terms.install(code)
            self._configuration_term_generation += 1
            generation = self._configuration_term_generation
            owner = self._configuration_term_owner
            self._configuration_terms_code = active
            self._configuration_term_receipt = None
        try:
            language = i18n.interface()
            found = terms.entry("item", "stronghold_carrier")
            if found is None or found.family != "item" or found.key != "stronghold_carrier":
                return active
            word = found.words.get(active)
            if type(word) is not str or not word:
                return active
            tooltip = terms.tip("item", "stronghold_carrier", active, translate=language.tr)
            if type(tooltip) is not str:
                return active
            received = session_configuration.TermReceipt(owner, generation, active, language, word, tooltip)
            language_current = i18n.interface() is language
        except Exception:
            return active  # An annotation failure does not undo active terms or retry their persistence.
        with self._configuration_term_lock:
            if (
                self._configuration_term_owner is owner
                and self._configuration_term_generation == generation
                and self._configuration_terms_code == active
                and language_current
                and not self.stop_event.is_set()
            ):
                self._configuration_term_receipt = received
        return active

    def configuration_term_context(self, *, expected_lang: Lang) -> session_configuration.TermReceipt | None:
        """Read this owner's current annotation using RAM only."""
        with self._configuration_term_lock:
            received = self._configuration_term_receipt
            if (
                isinstance(received, session_configuration.TermReceipt)
                and received.owner is self._configuration_term_owner
                and received.generation == self._configuration_term_generation
                and received.installed_code == self._configuration_terms_code
                and received.lang is expected_lang
                and received.family == "item"
                and received.key == "stronghold_carrier"
                and not self.stop_event.is_set()
            ):
                return received
        return None

    def _rank_in_terms(self, active: str) -> bool:
        """Request a local ranking when its game terms or structured-check version are outdated.

        Old rows remain readable while the existing candidate job rebuilds their metadata. No network job is added.
        """
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return False
        try:
            run = repo.latest_candidate_run(conn)
            stamp = market_selection.load(conn).stamp
        except sqlite3.Error:
            return False
        finally:
            conn.close()
        if run is None:
            return False
        try:
            parameters = json.loads(str(run["parameters"] or "{}"))
        except ValueError:
            parameters = {}
        if not isinstance(parameters, dict):
            parameters = {}
        context = rank_prose.RankProseContext(i18n.interface(), active)
        if (
            type(parameters.get(ranking_admission.MINING_POLICY_PARAMETER)) is int
            and parameters[ranking_admission.MINING_POLICY_PARAMETER] == ranking_admission.MINING_POLICY_VERSION
            and type(parameters.get(ranking_admission.CARGO_POLICY_PARAMETER)) is int
            and type(parameters.get(ranking_admission.BGS_PRICE_POLICY_PARAMETER)) is int
            and parameters[ranking_admission.CARGO_POLICY_PARAMETER] == ranking_admission.CARGO_POLICY_VERSION
            and parameters[ranking_admission.BGS_PRICE_POLICY_PARAMETER] == ranking_admission.BGS_PRICE_POLICY_VERSION
            and rank_prose.run_compatibility(
                parameters, context, selection_stamp=stamp, checks_signature=checks.SIGNATURE
            ).compatible
        ):
            return False
        self._request_safely("candidates", "termes du jeu", timedelta(seconds=2))
        return True

    def set_game_terms(self, code: str | None) -> str:
        """Change les termes d'affichage, sans redémarrage : la méta est écrite (effacée pour suivre l'interface), les
        termes posés, et l'évènement « terms » fait redessiner la fenêtre ; le classement, dont la prose est rangée,
        est recalculé s'il a été composé dans d'autres termes. Les messages Discord n'en dépendent pas : leurs couches
        passent leur langue. Rend la langue des termes active."""
        choice = terms.parse_choice(code) if code else None
        if code and choice is None:
            raise ValueError(f"termes du jeu inconnus : {code}")
        meta = f"ui:{terms.SETTING_KEY}"

        def write(conn: sqlite3.Connection) -> None:
            if choice is None:
                repo.delete_meta(conn, meta)
            else:
                repo.set_meta(conn, meta, choice)

        self._write("termes du jeu", write)
        active = self._install_configuration_terms(terms.resolve(choice, i18n.current()))
        self._emit("terms", {"choice": choice, "terms": active})
        # la prose des Destinations est rangée avec le classement : elle se recompose dans les nouveaux termes
        self._rank_in_terms(active)
        return active

    # --- tâches : implémentations -------------------------------------------------------------------------

    def _job_rescan(self) -> str:
        if self.writer is None or not self.enable_journal:
            return tr(N_("ignorée : ce processus ne collecte pas les journaux"))
        tailer = JournalTailer(
            self.settings,
            self.writer,
            None,
            self.stop_event,
            rules=self.rules,
            clock=self.clock,
            on_committed=self._on_fleet_committed,
            reserve_journal=self._rare_journal_begin,
        )
        lines, submitted = tailer.rescan()
        if not tailer.wait_rescan(600.0):
            raise RuntimeError("Journal replay did not commit completely")
        self._finish_journal_import()
        lang = i18n.interface()
        lines_read = lang.ntr("{0} ligne relue", "{0} lignes relues", lines).format(lang.num(lines))
        retained = lang.ntr("{0} événement retenu", "{0} événements retenus", submitted).format(lang.num(submitted))
        return lang.tr("{0}, {1}").format(lines_read, retained)

    def _finish_journal_import(self, initial_marker: str | None = None) -> None:
        writer = self.writer
        if writer is None or self.stop_event.is_set():
            raise RuntimeError("Journal import stopped before confirming coverage")
        confirmed = True
        if initial_marker is None:
            receipt = writer.submit_receipt(repo.set_meta, RETENTION_META_KEY, RETENTION_SIGNATURE)
        else:

            def confirm(conn: sqlite3.Connection) -> None:
                nonlocal confirmed
                # Another reader can skip a file and invalidate this import's cursors.
                stored = repo.get_meta(conn, RETENTION_META_KEY)
                confirmed = stored in (initial_marker, RETENTION_SIGNATURE)
                if stored == initial_marker:
                    repo.set_meta(conn, RETENTION_META_KEY, RETENTION_SIGNATURE)

            receipt = writer.submit_receipt(confirm)
        if not writer.barrier(60.0) or not receipt.wait(0):
            raise RuntimeError("Journal retention signature did not commit")
        if initial_marker is not None:
            self._initial_import_active = False
        if not confirmed:
            self.scheduler.request("rescan", trigger="relecture")
            return
        self._retention_ok = True
        self.scheduler.request("derive", trigger="relecture")

    def _refresh_sale_law(self, conn: sqlite3.Connection) -> None:
        """Réajuste la loi des mérites d'une vente sur les ventes dérivées (`score.sale_law`) et la pose dans le suivi
        temps réel : la ligne « Dernière vente » attend ce que le score attend. Sans elle, le suivi garde la loi
        seule."""
        try:
            self.live.set_law(scoring.sale_law(conn, self.rules, power=self.settings.power))
        except sqlite3.Error:
            log.warning("loi des ventes indisponible pour le suivi temps réel", exc_info=True)

    def _defer_derivation_conflict(self) -> None:
        """Schedule one confirmation and defer only a local job owned by this scheduler."""
        with self._derivation_state_lock:
            self._derivation_pending = True
            self._derivation_revision += 1
        if self.settings.jobs_enabled and not self.stop_event.is_set():
            self._request_safely("derive", "journaux", delay=DERIVE_CONFLICT_RETRY)
            # The scheduler can defer a local calculation without replacing
            # its last successful run or counting normal journal traffic as a failure.
            for name, worker in (("derive", self._job_derive), ("candidates", self._job_candidates)):
                if self.scheduler.dispatch_input_for(name, worker) is not None:
                    ranking_diagnostics.info("journal_snapshot_superseded job=%s", name)
                    raise JobDeferred(DERIVE_CONFLICT_RETRY, fallback_trigger="journaux") from None

    def _ensure_derived(self, conn: sqlite3.Connection) -> bool:
        """Refait les tables dérivées si leurs entrées ont changé (`trials.ensure_derived`), et avec elles la loi des
        ventes du suivi temps réel ; vrai si elles ont été refaites. À appeler sous `_job_lock`."""
        self._deriving.set()
        try:
            rebuilt = trials.ensure_derived(conn, self.settings, self.rules)
        except trials.DerivationSnapshotChanged:
            self._defer_derivation_conflict()
            raise
        except Exception:
            with self._derivation_state_lock:
                self._derivation_pending = True
                self._derivation_revision += 1
            raise
        finally:
            self._deriving.clear()
        with self._derivation_state_lock:
            pending = self._derivation_pending
        if pending and not self._derivation_confirming and self.settings.jobs_enabled and not self.stop_event.is_set():
            self._request_safely("derive", "journaux", delay=DERIVE_DELAY)
        if rebuilt:
            self._refresh_sale_law(conn)
        return rebuilt

    def _job_derive(self) -> str:
        if self.writer is not None and not self.writer.barrier(30.0):
            self._rare_personal_derivation_error()
            raise RuntimeError("Journal writes have not settled before derivation")
        with self._rare_source_lock:
            personal_revision = self._rare_personal_revision
        with self._cache_committed_lock:
            ground_sources = self._cache_committed_ground
            mining_sources = self._cache_committed_mining
            mining_overflow = self._cache_committed_mining_overflow
            known, overflow = self._cache_committed_known, self._cache_committed_overflow
            self._cache_committed_ground = set()
            self._cache_committed_mining = set()
            self._cache_committed_mining_overflow = False
            self._cache_committed_known = self._cache_committed_overflow = False
        try:
            with self._job_lock:
                conn = self._connection()
                self._derivation_confirming = True
                try:
                    rebuilt = self._ensure_derived(conn)
                    with self._derivation_state_lock:
                        confirmed_revision = self._derivation_revision
                finally:
                    self._derivation_confirming = False
        except Exception:
            with self._cache_committed_lock:
                self._cache_committed_ground.update(ground_sources)
                self._cache_committed_mining.update(mining_sources)
                self._cache_committed_mining_overflow |= mining_overflow
                if len(self._cache_committed_mining) >= CACHE_JOURNAL_HINT_MAX:
                    self._cache_committed_mining.clear()
                    self._cache_committed_mining_overflow = True
                self._cache_committed_known |= known
                self._cache_committed_overflow |= overflow
                if len(self._cache_committed_ground) >= CACHE_JOURNAL_HINT_MAX:
                    self._cache_committed_ground.clear()
                    self._cache_committed_overflow = True
            self._rare_personal_derivation_error()
            raise
        changes: dict[int | None, set[str]] = {None: {*CACHE_JOURNAL_DOMAINS, "powerplay"}}
        for address in ground_sources:
            changes.setdefault(address, set()).add("ground:survey")
        for address in mining_sources:
            changes.setdefault(address, set()).add("markets:here")
        cache_changes = (
            None
            if overflow or mining_overflow or (rebuilt and not known)
            else tuple(
                (address, tuple(sorted(domains)))
                for address, domains in sorted(changes.items(), key=lambda item: item[0] or 0)
            )
        )
        if rebuilt or known or overflow or mining_sources or mining_overflow:
            with self._job_lock:
                # The snapshot being evaluated still owns the old observations.
                self._ranking_epoch = uuid4().hex
        with self._rare_source_lock:
            personal_confirmed = (
                self._rare_personal_needs_derive
                and not self._rare_personal_pending
                and not self._rare_personal_failed
                and not self._rare_personal_failed_batches
                and self._rare_personal_revision == personal_revision
            )
            if personal_confirmed:
                self._rare_personal_needs_derive = False
                self._rare_personal_derive_failed = False
                self._rare_personal_revision += 1
                self._rare_source_revision += 1
                self._rare_eddn_watch.retire()
        if personal_confirmed:
            self._rare_eddn_notify_event.set()
        self._emit("derived", {"rebuilt": rebuilt, "cache_changes": cache_changes})
        with self._derivation_state_lock:
            if self._derivation_revision == confirmed_revision:
                self._derivation_pending = False
        job = self.ranking_job_state()
        if not self.stop_event.is_set() and (
            rebuilt or (job["available"] and not job["running"] and not self.ranking_still_current(self._ranking_epoch))
        ):
            self.scheduler.request(
                "candidates",
                trigger="journaux" if rebuilt else CANDIDATE_REPROBE_TRIGGER,
                delay=self._candidates_delay(),
                inputs_changed=rebuilt,
                advance_only=bool(job.get("running")) or self._last_ranking_publication_at is not None,
            )
        return tr(N_("reconstruites")) if rebuilt else tr(N_("à jour"))

    def _candidates_delay(self) -> timedelta:
        """Space journal-triggered runs from publication, even when calculation outlasts the spacing."""
        if self._last_ranking_publication_at is None:
            return CANDIDATES_DELAY
        since = self.clock() - self._last_ranking_publication_at
        return max(CANDIDATES_DELAY, CANDIDATES_SPACING - since)

    def prioritize_navigation_read(
        self, visit: navigation_trace.Visit, compute: Callable[[], Any]
    ) -> Callable[[], Any]:
        """Register the visible visit on submission. Dashboard work begins after acquiring its snapshot."""
        self._priority_visit = visit
        if visit.is_strategy_board:
            return compute
        return lambda: visit.first_read(compute)

    def prioritize_retained_guide(
        self, visit: navigation_trace.Visit, reader: navigation_trace.RetainedGuideRead
    ) -> None:
        """Give a compatible worker time on behalf of the tab now awaiting its result."""
        if reader.follow(visit):
            self._priority_visit = visit

    def _pace_evaluated_system(self, completed: int, seconds_used: float) -> float:
        """Release each row's share as it finishes, keeping unused time available until the batch ends."""
        # A CPU-heavy ranking otherwise repeatedly wins the GIL as each row
        # of journal history comes back from SQLite. Yield outside any writer.
        if self._deriving.is_set() or self._role_refresh_lock.locked():
            self.stop_event.wait(PACE_SECONDS)
        visit = self._priority_visit
        if visit is None:
            return seconds_used
        batch_size = candidate_engine.PACE_EVERY
        rows_in_batch = (completed - 1) % batch_size + 1
        available = VISIBLE_READ_PACE_SECONDS * rows_in_batch / batch_size - seconds_used
        if available > 0:
            start = time.monotonic()
            if visit.yield_to_priority_read(available):
                return seconds_used + (time.monotonic() - start)
        return seconds_used

    def _pace(self) -> None:
        visit = self._priority_visit
        if visit is None or not visit.yield_to_priority_read(VISIBLE_READ_PACE_SECONDS):
            time.sleep(PACE_SECONDS)

    @contextmanager
    def _archive_batch_writing(self):
        """The archive holds the job lock and has already acquired the SQLite writer."""
        done = threading.Event()
        self._archive_batch_done = done
        try:
            yield
        finally:
            self._archive_batch_done = None
            done.set()

    def _pace_global_ranking_for_archive(self) -> None:
        """Lend time to one active transaction, with an equal running interval before lending again."""
        done = self._archive_batch_done
        if done is None:
            return
        started = time.monotonic()
        if started >= self._archive_next_pause:
            done.wait(ARCHIVE_WRITE_PACE_SECONDS)
            ended = time.monotonic()
            self._archive_next_pause = ended + (ended - started)

    def _ranking_needs_fleet(self) -> bool:
        return candidate_engine.requires_fleet(self.activities)

    def _unused_ranking_roles(self):
        # Keep the same input shape at capture, qualification and publication.
        # Neither the role editor nor the independent system sheets use this projection.
        return ship_role_reader.UNUSED, (self.settings.mining_methods, None, self.settings.required_pad, ())

    def _received_ranking_roles(self, conn):
        if not self._ranking_needs_fleet():
            return self._unused_ranking_roles()
        stamp = self.role_context_stamp()
        if not stamp or stamp[0] != "received":
            return None
        roles, legacy, _version = self._read_role_inputs(conn)
        if self._roles_match_received(roles, legacy) and stamp == self.role_context_stamp():
            return roles, legacy
        return None

    def _ranking_worker_inputs(self, conn):
        if not self._ranking_needs_fleet():
            return *self._unused_ranking_roles(), None, None
        return self._worker_role_inputs(conn)

    def _ranking_evaluation_inputs(self, connection, roles, legacy, settings, rules, moment):
        """Receive the exact effective role snapshot and method argument used by ranking."""
        method_argument = None if roles.document.status != "absent" else legacy[0]
        used_roles = (
            roles
            if roles.document.status != "absent" or roles == ship_role_reader.UNUSED
            else self._role_observation(
                connection,
                lambda: ship_role_reader.load(connection, settings, rules, moment, methods=method_argument),
            )[0]
        )
        contexts = candidate_engine._calculation_contexts(used_roles)
        effective_methods = candidate_engine.ranking_mining_methods(
            used_roles,
            contexts,
            rules,
            method_argument,
            settings.mining_methods,
            candidate_engine._fleet_contexts(used_roles),
        )
        return method_argument, used_roles, effective_methods

    @staticmethod
    def _ranking_context(
        connection, roles, legacy, used_roles, settings, rules, source_info, reference, projection, selection
    ):
        """Build the same ranking context for native capture and later admission."""
        arguments = AppEngine._ranking_context_arguments(
            connection, roles, legacy, used_roles, settings, rules, source_info, reference, projection, selection
        )
        return ranking_admission.make_context(settings, rules, **arguments)

    @staticmethod
    def _ranking_context_arguments(
        connection, roles, legacy, used_roles, settings, rules, source_info, reference, projection, selection
    ):
        """Return the real inputs for the native context, not an externally supplied digest."""
        method_argument = None if roles.document.status != "absent" else legacy[0]
        contexts = candidate_engine._calculation_contexts(used_roles)
        effective_methods = candidate_engine.ranking_mining_methods(
            used_roles,
            contexts,
            rules,
            method_argument,
            settings.mining_methods,
            candidate_engine._fleet_contexts(used_roles),
        )
        return {
            "roles": {"received": roles, "legacy": legacy, "evaluation": used_roles},
            "market_selection": selection,
            "terms": projection.terms_code,
            "prose": {"language": projection.lang.code, "version": projection.version},
            "reference_system": reference,
            "activities": repo.chosen_activities(connection, candidate_engine.DEFAULT_ACTIVITIES),
            "methods": effective_methods,
            "evaluation": {
                "commodities": None,
                "methods_argument": method_argument,
                "bundled_rules": source_info.bundled
                if source_info is not None and source_info.rules is rules
                else None,
            },
        }

    def _ranking_job_versions(self):
        """Capture actual RAM owner generations for one technical candidate record."""
        needs_fleet = self._ranking_needs_fleet()
        if self.stop_event.is_set() or (needs_fleet and self.role_snapshot() is None):
            raise ranking_admission.RankingAdmissionError("Ranking owners are not available")
        with self._role_lock:
            role_input = self._role_input_revision if needs_fleet else 0
            role_database = self._role_database_revision
            role_received = self._role_received_revision if needs_fleet else 0
        with self._configuration_source_lock:
            configuration = self._configuration_source_generation
        with self._configuration_term_lock:
            term_generation = self._configuration_term_generation
        seen = self.live.snapshot(self.clock()).get("events_seen")
        if type(seen) is not int or seen < 0 or role_received < 0:
            raise ranking_admission.RankingAdmissionError("Ranking input generation is not received")
        return (
            self._ranking_epoch,
            self._rules_owner.stamp(self.rules, self._rules_source),
            configuration,
            term_generation,
            role_input,
            role_database,
            role_received,
            seen,
            i18n.current(),
            terms.current(),
        )

    def _ranking_calculation_versions(self):
        """Fence global calculation inputs without invalidating on every live row."""
        input_epoch = self._ranking_calculation_epoch
        versions = self._ranking_job_versions()
        departure = 0 if self._reference_override else self.live.departure_revision()
        if type(departure) is not int or departure < 0:
            raise ranking_admission.RankingAdmissionError("Ranking departure generation is not received")
        # A journal observation revokes strict reads immediately. The calculation
        # compares actual assignments and rechecks the full SQL context before
        # storage. A changed assignment, even A -> B -> A, advances the epoch.
        fleet_version = self._ranking_fleet_revision if self._ranking_needs_fleet() else 0
        received = versions[4] == versions[6]
        return (input_epoch, *versions[1:4], fleet_version, versions[5], received, departure, *versions[8:])

    def _ranking_require_calculation_versions(self, captured, *, before_commit: bool = False) -> None:
        """Report only changed owner kinds while retaining the existing publication fence."""
        current = self._ranking_calculation_versions()
        if current == captured:
            return
        names = (
            [
                name
                for name, before, after in zip(_RANKING_OWNER_NAMES, captured, current, strict=True)
                if before != after
            ]
            if len(captured) == len(current) == len(_RANKING_OWNER_NAMES)
            else ["unknown"]
        )
        phase = "before commit" if before_commit else "after calculation"
        try:
            log.warning("Ranking input generations changed %s: %s", phase, ", ".join(names) or "unknown")
        except Exception:
            pass  # Diagnostics must never replace the publication refusal.
        message = (
            "Ranking RAM owners changed before commit"
            if before_commit
            else "Ranking RAM owners changed during calculation"
        )
        raise ranking_admission.RankingAdmissionError(message)

    def _ranking_job_inputs(self, source):
        """Reconstruct the actual producer inputs on the kernel's read-only facade."""
        received = self._received_ranking_roles(source)
        if received is None:
            raise ranking_admission.RankingAdmissionError("Role inputs are not received")
        roles, legacy = received
        settings = self._role_worker_settings(roles, legacy)
        rules, rules_source = self._plain_ranking_rules()
        _arg, used_roles, _methods = self._ranking_evaluation_inputs(
            source, roles, legacy, settings, rules, self.clock()
        )
        arguments = self._ranking_context_arguments(
            source,
            roles,
            legacy,
            used_roles,
            settings,
            rules,
            rules_source,
            self.reference_system,
            self.ranking_prose(),
            market_selection.load(source),
        )
        if frozenset(self.activities) != frozenset(arguments["activities"]):
            raise ranking_admission.RankingAdmissionError("Activity choice changed")
        return ranking_admission.CandidatesJobInputs(settings, rules, arguments)

    def _job_candidates(self) -> str:
        previous_scope = getattr(self._role_read_scope, "ranking", None)
        started = time.monotonic()
        scope = {"failed_context": None, "diagnostic_trace": uuid4().hex[:12], "diagnostic_started": started}
        completed = False
        attempt = self._candidate_active_attempt
        pass_number = attempt[1] if attempt is not None and attempt[3] == threading.get_ident() else 0
        retry_handled = False
        retry_roles = False
        running = self.scheduler.dispatch_input_for("candidates", self._job_candidates)
        dispatch = running[1] if running else None
        scope["dispatch"] = dispatch
        owns_dispatch = dispatch is not None and not (
            isinstance(previous_scope, dict) and previous_scope.get("dispatch") is dispatch
        )
        ranking_diagnostics.info("calculation_start trace=%s pass=%d", scope["diagnostic_trace"], pass_number)
        self._role_read_scope.ranking = scope
        try:
            with ExitStack() as spool_scope:
                result = self._job_candidates_spooled(spool_scope)
                completed = True
                return result
        except candidate_engine.RankingMarketChanged:
            retry_handled = True
            ranking_diagnostics.info(
                "calculation_retry trace=%s reason=market_selection_changed", scope["diagnostic_trace"]
            )
            trigger = "market selection changed during calculation"
            delay = timedelta(seconds=2)
            if running is not None:
                raise JobDeferred(delay, fallback_trigger=trigger) from None
            self._request_safely("candidates", trigger, delay)
            return tr(N_("Choix de marché modifié pendant le calcul : classement local à reprendre."))
        except RoleCaptureSuperseded:
            retry_handled = True
            ranking_diagnostics.info(
                "calculation_retry trace=%s reason=role_capture_superseded", scope["diagnostic_trace"]
            )
            retry_roles = True
            raise RoleRetryPending("roles_pending") from None
        except (RoleRetryPending, ship_role_reader.RoleReadFailure) as exc:
            ranking_diagnostics.info(
                "calculation_retry trace=%s reason=role_read detail=%s",
                scope["diagnostic_trace"],
                role_read_detail(exc),
            )
            if isinstance(exc, RoleRetryPending) or _retryable_role_failure(exc):
                retry_handled = True
                if isinstance(exc, ship_role_reader.RoleReadFailure) and scope["failed_context"] is not None:
                    self._arm_role_retry(exc, scope["failed_context"])
                with self._role_lock:
                    received = (
                        self._role_received_revision == self._role_input_revision and self._role_snapshot is not None
                    )
                    if not received and not self.stop_event.is_set():
                        self._role_retry_waiting_ranking = True
                retry_roles = received
            else:
                retry_roles = bool(scope.get("deferred_role_request"))
            raise
        except JobDeferred as exc:
            if exc.fallback_trigger == "profil":
                retry_handled = True
                ranking_diagnostics.info("calculation_retry trace=%s reason=profile_changed", scope["diagnostic_trace"])
            ranking_diagnostics.info(
                "calculation_deferred trace=%s stopping=%s", scope["diagnostic_trace"], self.stop_event.is_set()
            )
            raise
        except (JobInputsRejected, candidate_engine.RankingDataRejected) as exc:
            retry_handled = True
            ranking_diagnostics.info(
                "calculation_failure trace=%s category=%s", scope["diagnostic_trace"], ranking_diagnostics.error(exc)
            )
            if isinstance(exc, candidate_engine.RankingDataRejected):
                raise JobInputsRejected(str(exc), reason="invalid_data") from exc
            raise  # The scheduler waits for changed inputs instead of retrying the same rejected data.
        except Exception as exc:
            ranking_diagnostics.info(
                "calculation_failure trace=%s category=%s", scope["diagnostic_trace"], ranking_diagnostics.error(exc)
            )
            retry_roles = bool(scope.get("deferred_role_request"))
            raise
        finally:
            revision = None
            if owns_dispatch:
                revision = self.scheduler.close_dispatch_input(*running)
                covered = revision == scope.get("stored_role_revisions")
                if revision is not None and not covered and not retry_handled:
                    retry_roles = True
            if retry_roles and not self.stop_event.is_set():
                if revision is not None:
                    self._request_safely("candidates", "vaisseaux", ROLE_CONTEXT_DELAY, keep_pending=True)
                else:
                    self._request_safely("candidates", "vaisseaux", ROLE_CONTEXT_DELAY)
            ranking_diagnostics.info(
                "calculation_end trace=%s returned_normally=%s seconds=%.3f",
                scope["diagnostic_trace"],
                completed,
                time.monotonic() - started,
            )
            self._role_read_scope.ranking = previous_scope

    def _ranking_profile_changed(self) -> bool:
        scope = getattr(self._role_read_scope, "ranking", None)
        if not scope or "profile_revision" not in scope:
            return False
        return (
            scope["profile_revision"] != self._local_inputs_revision
            or ("fleet_revision" in scope and scope["fleet_revision"] != self._ranking_fleet_revision)
            or ("departure_revision" in scope and scope["departure_revision"] != self.live.departure_revision())
        )

    def _check_ranking_stop(self) -> None:
        if self.stop_event.is_set():
            raise JobDeferred(timedelta(0))
        if self._ranking_profile_changed():
            raise JobDeferred(timedelta(0), fallback_trigger="profil")

    def _pace_ranking_preparation(self) -> None:
        """Share CPU with a visible reader before the ranking takes the writer."""
        self._check_ranking_stop()
        visit = self._priority_visit
        if visit is not None and visit.yield_to_priority_read(VISIBLE_READ_PACE_SECONDS):
            self._check_ranking_stop()
        self._pace_global_ranking_for_archive()

    def _prefetch_retiring_ranking(self, settings: Settings, trace: str) -> None:
        """Bring cold evidence pages into the file cache before the atomic purge."""
        started = time.monotonic()
        rows = size = next_pause = 0
        status = "complete"
        try:
            with closing(db.connect_readonly(settings.db_path)) as reader:
                reader.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, candidate_engine.RANKING_MAX_ROW_BYTES)
                # The new head will push this run outside the retention window.
                cursor = reader.execute(
                    "SELECT CAST(evidence AS BLOB) FROM candidates WHERE run_id = "
                    "(SELECT run_id FROM candidate_runs ORDER BY run_id DESC LIMIT 1 OFFSET ?) LIMIT ?",
                    (CANDIDATE_RUNS_KEPT - 1, candidate_engine.RANKING_MAX_ROWS),
                )
                for (evidence,) in cursor:
                    self._check_ranking_stop()
                    if rows % 64 == 0 or size >= next_pause:
                        self._pace_ranking_preparation()
                        next_pause = size + RETENTION_READ_PACE_BYTES
                    rows += 1
                    size += len(evidence)
                    if rows == candidate_engine.RANKING_MAX_ROWS or size >= candidate_engine.RANKING_MAX_SPOOL_BYTES:
                        status = "bounded"
                        break
        except JobDeferred:
            status = "stopped"
            raise
        except (OSError, sqlite3.Error, usage.UsageError):
            # Retention reselects and validates its own rows in the write transaction.
            status = "unavailable"
        finally:
            ranking_diagnostics.info(
                "retention_read trace=%s status=%s rows=%d bytes=%d seconds=%.3f",
                trace,
                status,
                rows,
                size,
                time.monotonic() - started,
            )

    def _job_candidates_spooled(self, spool_scope: ExitStack) -> str:
        limits = ranking_admission.RankingLimits(
            candidate_engine.RANKING_MAX_ROWS,
            candidate_engine.RANKING_MAX_ROW_BYTES,
            candidate_engine.RANKING_MAX_SPOOL_BYTES,
            candidate_engine.RANKING_MAX_PARAMETERS_BYTES,
        )

        with self._job_lock:
            self._check_ranking_stop()
            conn = self._connection()
            self._ensure_derived(conn)
            repo.initialize_candidate_head_revision(
                conn,
                max_runs=candidate_engine.RANKING_MAX_HISTORY_RUNS,
                max_parameters_bytes=candidate_engine.RANKING_MAX_PARAMETERS_BYTES,
                max_history_bytes=candidate_engine.RANKING_MAX_HISTORY_BYTES,
            )
            if self._ranking_origin is not None and self._ranking_origin.writer is not conn:
                self._ranking_origin.invalidate()
                self._ranking_origin = None
                self._ranking_publication = None
                self._advance_ranking_inputs()
            if self._ranking_origin is None:
                self._ranking_origin = open_origin(conn)
            origin = self._ranking_origin
            attempt = self._candidate_active_attempt
            if attempt is not None and attempt[3] != threading.get_ident():
                attempt = None
            stack = ExitStack()
            try:
                scope = self._role_read_scope.ranking
                if scope["dispatch"] is not None:
                    # Remember edits even if the player switches back to the original
                    # selection. Live collection updates alone keep the pass eligible.
                    scope["profile_revision"] = self._local_inputs_revision
                reader = stack.enter_context(origin.open_reader())
            except BaseException:
                stack.close()
                raise
        # R owns one real snapshot. Its work does not hold the W lock.
        try:
            source = reader.connection
            terms_lang = terms.current()
            projection = rank_prose.RankProseContext(i18n.interface(), terms_lang)
            snapshot_time = self.clock()
            captured_rules, rules_source = self._plain_ranking_rules()
            trace, started = scope["diagnostic_trace"], scope["diagnostic_started"]
            ranking_diagnostics.info(
                "calculation_stage trace=%s stage=snapshot seconds=%.3f", trace, time.monotonic() - started
            )
            scope["capturing_roles"] = True
            try:
                role_inputs = self._ranking_worker_inputs(source)
            finally:
                scope["capturing_roles"] = False
            roles, legacy, role_stamp, _version = role_inputs
            owner_versions = self._ranking_calculation_versions()
            role_revisions = self.role_editor_generation()
            if scope["dispatch"] is not None:
                if role_stamp is not None:
                    scope["fleet_revision"] = owner_versions[4]
                if not self._reference_override:
                    scope["departure_revision"] = owner_versions[7]
            roles, legacy = copy.deepcopy((roles, legacy))
            worker_settings = copy.deepcopy(self._role_worker_settings(roles, legacy))
            reference = self.reference_system
            selection = candidate_engine.ranking_market_selection(source)
            method_argument, used_roles, _effective_methods = self._ranking_evaluation_inputs(
                source, roles, legacy, worker_settings, captured_rules, snapshot_time
            )
            context = self._ranking_context(
                source,
                roles,
                legacy,
                used_roles,
                worker_settings,
                captured_rules,
                rules_source,
                reference,
                projection,
                selection,
            )
            capture = ranking_admission.begin_capture(
                origin,
                reader,
                worker_settings,
                captured_rules,
                context=context,
                snapshot_at=iso_utc(snapshot_time),
                limits=limits,
                projection_version=candidate_engine.RANKING_PROJECTION_VERSION,
            )
            ranking_diagnostics.info(
                "calculation_stage trace=%s stage=inputs_ready seconds=%.3f", trace, time.monotonic() - started
            )
            try:
                incremental = spool_scope.enter_context(
                    candidate_engine.incremental_ranking(projection, settings=worker_settings, summary=True)
                )
                streamed_counts = {"recommandable": 0, "à vérifier": 0, "exclu": 0}
                processed = 0
                seconds_used = 0.0
                previous = self._ranking_baseline
                if self._ranking_checkpoint_origin is not origin:
                    self._ranking_checkpoint_origin = origin
                    previous = ranking_checkpoint.load(worker_settings.db_path, source, origin, context)
                    self._ranking_baseline = previous
                refresh = ranking_refresh.Refresh(origin, context, snapshot_time, previous)

                def finish_batch():
                    nonlocal seconds_used
                    if seconds_used == 0:
                        self._pace()
                    seconds_used = 0.0

                def capture_candidate(candidate):
                    self._check_ranking_stop()
                    if isinstance(candidate, ranking_refresh.ReusedRow):
                        reuse_row(candidate)
                        advance(candidate.status)
                        return
                    incremental.add(candidate)
                    validity = ranking_refresh.observing.get()
                    if validity is not None and refresh.next is not None:
                        order, _, _, digest = incremental._offsets[-1]
                        refresh.next.rows[candidate.system_address] = ranking_refresh.Row(
                            order,
                            digest,
                            validity.until,
                            tuple(sorted(validity.origins)) if validity.origins is not None else None,
                            tuple(sorted(validity.means)),
                        )
                    advance(candidate.status)

                def reuse_row(row):
                    prior = row.source
                    if incremental._fleet_catalogue.parameter is None and refresh.previous.catalogue is not None:
                        incremental._fleet_catalogue = copy.deepcopy(refresh.previous.catalogue)
                    incremental.add(row)
                    digest = incremental._offsets[-1][3]
                    refresh.next.rows[row.system_address] = ranking_refresh.Row(
                        prior.order, digest, prior.until, prior.origins, prior.means
                    )
                    refresh.reused += 1

                def advance(status):
                    nonlocal processed, seconds_used
                    self._pace_global_ranking_for_archive()
                    processed += 1
                    seconds_used = self._pace_evaluated_system(processed, seconds_used)
                    if status in streamed_counts:
                        streamed_counts[status] += 1
                    if processed == 1 or processed % 1000 == 0:
                        ranking_diagnostics.info(
                            "calculation_progress trace=%s processed=%d evaluated=%d reused=%d seconds=%.3f",
                            trace,
                            processed,
                            processed - refresh.reused,
                            refresh.reused,
                            time.monotonic() - started,
                        )

                ranking_diagnostics.info(
                    "calculation_stage trace=%s stage=generation_started seconds=%.3f",
                    trace,
                    time.monotonic() - started,
                )
                source.set_progress_handler(
                    lambda: self.stop_event.is_set() or self._ranking_profile_changed(), 100_000
                )
                refresh_token = ranking_refresh.active.set(refresh)
                try:
                    result = candidate_engine.generate_messages(
                        source,
                        worker_settings,
                        captured_rules,
                        now=snapshot_time,
                        methods=method_argument,
                        pace=finish_batch,
                        reference_system=reference,
                        terms_lang=terms_lang,
                        selection=selection,
                        rules_source=rules_source,
                        role_snapshot=used_roles,
                        _stream_sink=capture_candidate,
                    )
                except sqlite3.OperationalError as exc:
                    if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                        self._check_ranking_stop()
                    raise
                finally:
                    ranking_refresh.active.reset(refresh_token)
                    source.set_progress_handler(None, 0)
                ranking_diagnostics.info(
                    "calculation_refresh trace=%s evaluated=%d reused=%d",
                    trace,
                    processed - refresh.reused,
                    refresh.reused,
                )
                ranking_diagnostics.info(
                    "calculation_stage trace=%s stage=evaluated rows=%d seconds=%.3f",
                    trace,
                    processed,
                    time.monotonic() - started,
                )
                incremental.prepare_order()
                ranking_diagnostics.info(
                    "calculation_stage trace=%s stage=ordered seconds=%.3f", trace, time.monotonic() - started
                )
                if role_stamp is not None and self.role_snapshot() is None:
                    self._roles_for_worker()
                self._check_ranking_stop()
                self._admit_worker_roles(source, role_inputs)
                if result:
                    if incremental._offsets:
                        raise candidate_engine.RankingSpoolError("Ranking produced both streamed and returned rows")
                    encoded = spool_scope.enter_context(
                        candidate_engine.spool_ranking(
                            result,
                            projection,
                            settings=worker_settings,
                            summary=True,
                            checkpoint=self._pace_ranking_preparation,
                        )
                    )
                else:
                    encoded = incremental.finish(
                        pace=self._pace_ranking_preparation, check_cancel=self._check_ranking_stop
                    )
                ranking_diagnostics.info(
                    "calculation_stage trace=%s stage=rows_ready rows=%d seconds=%.3f",
                    trace,
                    len(encoded),
                    time.monotonic() - started,
                )
            except candidate_engine.RankingCapacityExceeded as exc:
                raise JobInputsRejected(str(exc), reason="capacity") from exc
            except candidate_engine.RankingSpoolError as exc:
                raise JobStorageFailure("Ranking preparation failed") from exc
            receipt = ranking_admission.seal_capture(capture, encoded, checkpoint=self._pace_ranking_preparation)
            ranking_diagnostics.info(
                "calculation_stage trace=%s stage=sealed rows=%d seconds=%.3f",
                trace,
                len(encoded),
                time.monotonic() - started,
            )
        except ranking_admission.RankingSourceChanged:
            # A journal commit can land after _ensure_derived but before the reader opens.
            self._defer_derivation_conflict()
            raise
        finally:
            stack.close()
        role_fingerprint = candidate_engine.ranking_role_fingerprint(used_roles)
        candidate_engine.prepare_ranking_store(
            encoded,
            receipt=receipt,
            expected_selection_stamp=selection.stamp,
            expected_role_fingerprint=role_fingerprint,
            checkpoint=self._pace_ranking_preparation,
        )
        ranking_diagnostics.info(
            "calculation_stage trace=%s stage=storage_prepared seconds=%.3f", trace, time.monotonic() - started
        )
        self._check_ranking_stop()
        self._prefetch_retiring_ranking(worker_settings, trace)
        with self._job_lock:
            ranking_diagnostics.info(
                "calculation_stage trace=%s stage=storage_writer_available seconds=%.3f",
                trace,
                time.monotonic() - started,
            )
            self._check_ranking_stop()
            if self._job_conn is not origin.writer:
                origin.invalidate()
                raise ranking_admission.RankingAdmissionError("Ranking writer changed before storage")
            conn = self._connection()
            if role_stamp is not None and self.role_snapshot() is None:
                ranking_diagnostics.info("calculation_retry trace=%s reason=ships_unavailable", trace)
                self._request_safely("candidates", N_("vaisseaux modifiés"), ROLE_CONTEXT_DELAY)
                return tr(N_("Configurations modifiées pendant le calcul : classement local à reprendre."))
            if role_stamp is not None and role_stamp != self.role_context_stamp():
                ranking_diagnostics.info("calculation_retry trace=%s reason=ships_changed", trace)
                self._request_safely("candidates", N_("vaisseaux modifiés"), ROLE_CONTEXT_DELAY)
                return tr(N_("Configurations modifiées pendant le calcul : classement local à reprendre."))
            try:
                # Read one coherent view while other WAL writers continue collecting.
                # The write transaction below independently validates the inputs again.
                with repo.fleet_read_snapshot(conn):
                    current_roles, current_legacy, current_stamp, current_version = self._ranking_worker_inputs(conn)
                    ranking_diagnostics.info(
                        "calculation_stage trace=%s stage=storage_fleet_read seconds=%.3f",
                        trace,
                        time.monotonic() - started,
                    )
                    if current_stamp != role_stamp:
                        raise RoleContextChanged("Role receipt changed before ranking storage")
                    current_selection = candidate_engine.ranking_market_selection(conn, selection.stamp)
                    self._ranking_require_calculation_versions(owner_versions)
                    current_settings = self._role_worker_settings(current_roles, current_legacy)
                    current_rules, current_source = self._plain_ranking_rules()
                    current_projection = rank_prose.RankProseContext(i18n.interface(), terms.current())
                    _arg, current_used_roles, _methods = self._ranking_evaluation_inputs(
                        conn, current_roles, current_legacy, current_settings, current_rules, snapshot_time
                    )
                    current_context = self._ranking_context(
                        conn,
                        current_roles,
                        current_legacy,
                        current_used_roles,
                        current_settings,
                        current_rules,
                        current_source,
                        self.reference_system,
                        current_projection,
                        current_selection,
                    )
                    if frozenset(self.activities) != frozenset(current_context["activities"]):
                        raise ranking_admission.RankingAdmissionError("Activity choice changed before ranking storage")
            except ranking_admission.RankingAdmissionError:
                # Classify a concurrent market edit against the latest committed selection.
                candidate_engine.ranking_market_selection(conn, selection.stamp)
                raise
            parameters = {
                "required_pad": worker_settings.required_pad,
                "min_demand": worker_settings.min_demand,
                "market_max_age_hours": worker_settings.market_max_age_hours,
                "reference_system": reference,
                "rules_reference_date": captured_rules.reference_date,
                "mining_methods": sorted(legacy[0] or ()) if roles.document.status == "absent" else [],
                "activities": list(context["activities"]),
                candidate_engine.ALL_ACTIVITIES_KEY: sorted(candidate_engine.SCOREABLE_ACTIVITIES),
                candidate_engine.TERMS_PARAMETER: terms_lang,
                checks.PARAMETER: checks.SIGNATURE,
                market_selection.PARAMETER: selection.stamp,
                "trigger": "application",
            }
            if role_fingerprint is not None:
                parameters["ship_role_fingerprint"] = role_fingerprint

            def precondition(target):
                ranking_diagnostics.info(
                    "calculation_stage trace=%s stage=transaction_acquired seconds=%.3f",
                    trace,
                    time.monotonic() - started,
                )
                if (
                    self.stop_event.is_set()
                    or self._job_conn is not origin.writer
                    or (role_stamp is not None and self.role_snapshot() is None)
                ):
                    raise RoleContextChanged("Ranking context stopped or changed before commit")
                self._admit_worker_roles(target, (roles, legacy, role_stamp, current_version))
                if role_stamp is None:
                    fresh_roles, fresh_legacy = self._unused_ranking_roles()
                else:
                    fresh_roles, fresh_legacy, _ = self._read_role_inputs(target)
                fresh_settings = self._role_worker_settings(fresh_roles, fresh_legacy)
                fresh_rules, fresh_source = self._plain_ranking_rules()
                fresh_projection = rank_prose.RankProseContext(i18n.interface(), terms.current())
                _arg, fresh_used, _methods = self._ranking_evaluation_inputs(
                    target, fresh_roles, fresh_legacy, fresh_settings, fresh_rules, snapshot_time
                )
                fresh = self._ranking_context(
                    target,
                    fresh_roles,
                    fresh_legacy,
                    fresh_used,
                    fresh_settings,
                    fresh_rules,
                    fresh_source,
                    self.reference_system,
                    fresh_projection,
                    candidate_engine.ranking_market_selection(target, selection.stamp),
                )
                if fresh != current_context or frozenset(self.activities) != frozenset(fresh["activities"]):
                    raise ranking_admission.RankingAdmissionError("Ranking context changed before commit")
                self._ranking_require_calculation_versions(owner_versions, before_commit=True)

            try:
                self._ranking_dated_barrier = object()
                ranking_diagnostics.capture_writes(trace, origin, conn, capture.current.timeline)
                ranking_diagnostics.info(
                    "calculation_stage trace=%s stage=storage_started seconds=%.3f", trace, time.monotonic() - started
                )
                with candidate_engine.capture_store_report() as reports:
                    spool_scope.callback(ranking_diagnostics.store_timeline, trace, reports, len(encoded))
                    run_id, publication = candidate_engine.store_received(
                        conn,
                        worker_settings,
                        encoded,
                        parameters,
                        reference,
                        receipt=receipt,
                        current_context=current_context,
                        expected_selection_stamp=selection.stamp,
                        expected_role_fingerprint=role_fingerprint,
                        prose=projection,
                        precondition=precondition,
                        prune_keep=CANDIDATE_RUNS_KEPT,
                    )
            except RoleContextChanged:
                ranking_diagnostics.info("calculation_retry trace=%s reason=ships_changed_before_commit", trace)
                self._request_safely("candidates", N_("vaisseaux modifiés"), ROLE_CONTEXT_DELAY)
                return tr(N_("Configurations modifiées pendant le calcul : classement local à reprendre."))
            finally:
                if not candidate_engine.restore_ranking_writer_cache(conn):
                    self._close_job_writer()
            self._ranking_publication = publication if origin.active else None
            if refresh.next is not None and len(refresh.next.rows) == len(encoded) and origin.active:
                refresh.next.run = run_id
                refresh.next.catalogue = (
                    incremental._fleet_catalogue if incremental._fleet_catalogue.parameter else None
                )
                self._ranking_baseline = refresh.next
                spool_scope.callback(ranking_checkpoint.save, worker_settings.db_path, refresh.next, publication.proof)
            else:
                self._ranking_baseline = None
            self._last_ranking_publication_at = self.clock()
            self.scheduler.space_pending_ranking(self._last_ranking_publication_at, CANDIDATES_SPACING)
            # These input and database revisions belong to the table that just committed.
            scope["stored_role_revisions"] = (role_revisions[1], role_revisions[0])
            freshness = publication.proof.freshness
            freshness = freshness if freshness in ("current_at_commit", "dated") else "unknown"
            ranking_diagnostics.info(
                "calculation_admission trace=%s freshness=%s current=%s",
                trace,
                freshness,
                origin.active and publication.current,
            )
            active = self._candidate_active_attempt
            self._ranking_publication_attempt = (
                attempt
                if attempt is not None and active is not None and active[0] is attempt[0] and active[1:] == attempt[1:]
                else None
            )
            self._advance_ranking_inputs()
            counts = (
                {key: sum(1 for candidate in result if candidate.status == key) for key in streamed_counts}
                if result
                else streamed_counts
            )
            total = len(encoded)
            ranking_diagnostics.info(
                "calculation_stored trace=%s run=%d rows=%d seconds=%.3f",
                trace,
                run_id,
                total,
                time.monotonic() - started,
            )
            self.last_candidates = {
                "run_id": run_id,
                "generated_at": iso_utc(snapshot_time),
                "counts": counts,
                "total": total,
                "market_selection_stamp": selection.stamp,
            }
            event = {**self.last_candidates, "ranking_epoch": self._ranking_epoch}
        with self._fresh_lock:
            self._strategy_at = None
            self._strategy_view = None
        self._emit("candidates", event)
        return _candidates_success_summary(total, counts, lang=projection.lang)

    @contextmanager
    def _community_database(self, settings: Settings) -> Iterator[sqlite3.Connection]:
        with closing(db.connect(settings.db_path)) as conn:
            conn.execute("PRAGMA busy_timeout=60000")
            yield conn

    @contextmanager
    def _scheduled_collection(self, settings: Settings, name: str, worker, *, request_ids=None, local_when_paced=False):
        dispatch = self.scheduler.dispatch_input_for(name, worker)
        trigger = dispatch[1].trigger if dispatch else "window"
        started_at = dispatch[0].last_started_at if dispatch else None
        with self._community_database(settings) as conn:
            attempt = None
            try:
                with ExitStack() as active:
                    reserve = collection_pass.reserve(
                        settings.db_path,
                        conn,
                        name,
                        NETWORK_FLOORS[name],
                        self.clock,
                        lambda: repo.collection_result(conn, name).finished,
                        trigger=trigger,
                        started_at=started_at,
                        write_lock=self._job_lock,
                    )
                    try:
                        attempt = active.enter_context(reserve)
                    except collection_pass.CollectionPaced as exc:
                        if self.settings.db_path != settings.db_path:
                            raise JobDeferred(timedelta(0)) from exc
                        if dispatch:
                            self._restore_community_job(
                                dispatch[0], repo.collection_result(conn, name), self.clock() + exc.wait
                            )
                        if not local_when_paced:
                            raise JobDeferred(exc.wait) from exc
                        yield conn, None, exc
                    else:

                        def before_request():
                            if self.settings.db_path != settings.db_path:
                                raise Cancelled(tr(N_("La collecte s’est arrêtée au changement de profil.")))
                            attempt.dispatch()

                        client = self._client(
                            conn,
                            request_scope=lambda: db.write_transaction(conn, self._job_lock),
                            before_request=before_request,
                            request_ids=request_ids,
                        )
                        yield conn, client, attempt
            except Exception:
                if not dispatch or self.settings.db_path == settings.db_path:
                    raise
                log.info("collection stopped on its original profile job=%s", name, exc_info=True)
            finally:
                if dispatch and attempt is not None and attempt.recorded:
                    dispatch[1].recorded = True

        if dispatch and self.settings.db_path != settings.db_path:
            self._defer_changed_collection_profile(dispatch[0], name)

    def _defer_changed_collection_profile(self, job, name):
        previous = repo.CollectionResult(None, None, None)
        try:
            with closing(db.connect_readonly(self.settings.db_path)) as reader:
                previous = repo.collection_result(reader, name)
        except (OSError, sqlite3.Error, usage.UsageError):
            log.info("collection profile is not ready job=%s", name)
        self._restore_community_job(job, previous, None, new_profile=True)
        raise JobDeferred(timedelta(0), reset_started=True)

    def _restore_community_job(self, job, previous, deadline, *, new_profile=False):
        with self.scheduler._lock:
            if new_profile or (job.last_status, job.last_finished_at) != (previous.status, previous.finished):
                job.last_summary = job.last_outcome = None
            job.last_finished_at, job.last_status, job.last_ok_at = (
                previous.finished,
                previous.status,
                previous.succeeded,
            )
            job.not_before = deadline
            if new_profile:
                job.due_at = job.local_checked_at = None

    def _job_markets(self) -> str:
        from emerit.sources.ardent import market_commodities, refresh_markets, resolve_system

        settings = self.settings
        reference = self.reference_system
        goods = market_commodities(self.mining_methods)
        with self._scheduled_collection(settings, "markets", self._job_markets) as (conn, client, attempt):
            if resolve_system(conn, client, reference, write_lock=self._job_lock) is None:
                raise collection_pass.CollectionUnavailable(
                    tr(N_("Ardent ne reconnaît pas le système de départ {0}.")).format(reference)
                )
            counts = refresh_markets(
                conn,
                client,
                settings,
                goods,
                reference=reference,
                radius=min(settings.market_radius_ly, 500.0),
                max_days=7.0,
                min_volume=1,  # toute station qui cote la marchandise l'achète en entier (demand_limits_sale)
                write_lock=self._job_lock,
            )
            lang = i18n.interface()
            total = sum(counts.values())
            orders = lang.ntr("{0} ordre", "{0} ordres", total).format(lang.num(total))
            goods_count = lang.ntr("{0} marchandise", "{0} marchandises", len(counts)).format(lang.num(len(counts)))
            attempt.summary = lang.tr("{0} pour {1}").format(orders, goods_count)
        if not self.stop_event.is_set() and self.settings.db_path == settings.db_path:
            self.scheduler.request(
                "candidates", trigger=CANDIDATE_MARKETS_TRIGGER, delay=timedelta(seconds=5), inputs_changed=True
            )
        return attempt.summary

    def _job_powerplay(self) -> str:
        dispatch = self.scheduler.dispatch_input_for("powerplay", self._job_powerplay)
        settings = self.settings
        if not self._powerplay_enabled():
            if dispatch:
                raise JobDeferred(NETWORK_FLOORS["powerplay"])
            return self._powerplay_summary(0, 0)
        attempt = None
        try:
            with self._scheduled_collection(settings, "powerplay", self._job_powerplay) as (conn, client, attempt):
                done, count, delay = self._read_powerplay_pass(conn, client, settings, attempt)
                attempt.summary = self._powerplay_summary(done, count)
                if dispatch and not attempt.requests and self.settings.db_path == settings.db_path:
                    self._restore_community_job(dispatch[0], repo.collection_result(conn, "powerplay"), None)
        except JobDeferred:
            raise
        except Exception as exc:
            if not dispatch or (attempt is not None and attempt.started is not None):
                raise
            log.warning("local Powerplay preparation failed before any request", exc_info=True)
            raise JobDeferred(ERROR_RETRY) from exc
        if done and not self.stop_event.is_set() and self.settings.db_path == settings.db_path:
            self.scheduler.request("candidates", trigger="powerplay", delay=timedelta(seconds=5), inputs_changed=True)
            self._request_safely("discord", "powerplay", DISCORD_AFTER)
        if dispatch and not attempt.requests:
            raise JobDeferred(delay, fallback_trigger=tr(POWERPLAY_ACTIVE_TRIGGER))
        return attempt.summary

    def _read_powerplay_pass(self, conn, client, settings, attempt):
        from emerit.sources.spansh import refresh_powerplay

        now = self.clock()
        floor = NETWORK_FLOORS["powerplay"]

        def active_due(address, moment):
            row = conn.execute("SELECT pp_observed_at FROM systems WHERE system_address=?", (address,)).fetchone()
            return row is None or row[0] is None or moment - parse_timestamp(row[0]) >= floor

        def stale_at(stamp, moment, hours):
            return stamp is None or (candidate_engine.age_hours(moment, stamp) or 0.0) > hours

        active = [address for address in self._powerplay_active_addresses(now) if active_due(address, now)]
        last_general = self._powerplay_general_finished(conn)
        interval = self._powerplay_general_interval(conn)
        general = last_general is None or now - last_general >= interval or last_general < tick_boundary(now)
        attempt.general_powerplay = general
        pinned = []
        sites = []
        if general:
            pinned = [
                int(row[0])
                for row in conn.execute(
                    "SELECT t.system_address,s.pp_observed_at FROM strategy_targets t LEFT JOIN systems s"
                    " ON s.system_address=t.system_address WHERE t.kind IN ('squad','perso')"
                    " AND t.system_address IS NOT NULL"
                )
                if stale_at(row[1], now, TARGET_REFRESH_HOURS)
            ]
            sites = [int(row[0]) for row in repo.powerplay_site_rows(conn) if stale_at(row[1], now, 48)]
        selected = dict.fromkeys((*active, *pinned, *sites))
        active_ids, pinned_ids, site_ids = set(active), set(pinned), set(sites)
        admitted = set()

        def qualifies(address):
            if self.settings.db_path != settings.db_path:
                raise Cancelled(tr(N_("La collecte s’est arrêtée au changement de profil.")))
            if not self._powerplay_enabled():
                raise Cancelled()
            moment = self.clock()
            if (
                address in active_ids
                and address in self._powerplay_active_addresses(moment)
                and active_due(address, moment)
            ):
                return True
            if address in pinned_ids:
                row = conn.execute(
                    "SELECT s.pp_observed_at FROM strategy_targets t LEFT JOIN systems s"
                    " ON s.system_address=t.system_address"
                    " WHERE t.system_address=? AND t.kind IN ('squad','perso') LIMIT 1",
                    (address,),
                ).fetchone()
                if row and stale_at(row[0], moment, TARGET_REFRESH_HOURS):
                    return True
            return address in site_ids and any(
                stale_at(row[1], moment, 48) for row in repo.powerplay_site_rows(conn, address)
            )

        def request_if(address):
            if not qualifies(address):
                return False
            admitted.add(address)
            return True

        done = refresh_powerplay(
            conn, client, settings, selected, max_requests=100, write_lock=self._job_lock, request_if=request_if
        )
        if general and not attempt.requests and self.settings.db_path == settings.db_path and self._powerplay_enabled():
            # A local sweep can finish with every system already up to date.
            with db.write_transaction(conn, self._job_lock):
                repo.record_general_powerplay_check(conn, iso_utc(self.clock()), "local")
        delay = interval
        if not attempt.requests:
            moment = self.clock()
            delay = self._powerplay_general_delay(
                self._powerplay_general_finished(conn), self._powerplay_general_interval(conn), moment
            )
            for address in self._powerplay_active_addresses(moment):
                row = conn.execute("SELECT pp_observed_at FROM systems WHERE system_address=?", (address,)).fetchone()
                until = parse_timestamp(row[0]) + floor - moment if row and row[0] else timedelta(seconds=2)
                delay = min(delay, max(timedelta(seconds=2), until))
        return done, len(admitted), delay

    @staticmethod
    def _powerplay_summary(done: int, systems: int) -> str:
        lang = i18n.interface()
        reports = lang.ntr("{0} fiche Spansh appliquée", "{0} fiches Spansh appliquées", done).format(lang.num(done))
        checked = lang.ntr("{0} système vérifié", "{0} systèmes vérifiés", systems).format(lang.num(systems))
        return lang.tr("{0} ({1})").format(reports, checked)

    def _powerplay_enabled(self) -> bool:
        if self.settings.offline_mode or not self.settings.jobs_enabled or self.stop_event.is_set():
            return False
        try:
            return self.scheduler.get("powerplay").enabled
        except KeyError:
            return True  # Direct synthetic/CLI callers retain the existing first general pass.

    def _powerplay_live_address(self, now: datetime) -> int | None:
        live = self.live.snapshot(now)
        stamp, address = live.get("last_journal_at"), live.get("system_address")
        if not live.get("in_game") or stamp is None or address is None:
            return None
        try:
            recent = abs(now - parse_timestamp(str(stamp))) <= SESSION_RECENT
        except ValueError:
            return None
        return int(address) if recent else None

    def _powerplay_active_addresses(self, now: datetime) -> list[int]:
        current = self._powerplay_live_address(now)
        with self._powerplay_lock:
            consulted = self._powerplay_interest
        return list(dict.fromkeys(address for address in (current, consulted) if address is not None))

    def set_powerplay_interest(self, address: int | None) -> None:
        """Track the single visible system sheet; changing it schedules a bounded existing job.

        This event-only entry point neither reads SQLite nor waits for the network job's write lock.
        """
        with self._powerplay_lock:
            if address == self._powerplay_interest:
                return
            self._powerplay_interest = address
        if address is not None:
            self._request_powerplay_interest()

    def _request_powerplay_interest(self) -> None:
        if self._powerplay_enabled() and self._powerplay_active_addresses(self.clock()):
            self._request_safely("powerplay", tr(POWERPLAY_ACTIVE_TRIGGER), timedelta(seconds=2))

    @staticmethod
    def _discord_run_state(conn: sqlite3.Connection, finished: datetime | None) -> tuple[str | None, datetime | None]:
        """Restore the last pass separately from the last successful Discord pass."""
        status = repo.get_meta(conn, "job:discord:last_pass_status")
        successful = repo.get_meta(conn, "job:discord:last_success_at")
        if status in ("ok", "erreur"):
            return status, parse_timestamp(successful) if successful else None
        latest = conn.execute(
            "SELECT status, finished_at FROM job_runs WHERE job = 'discord'"
            " ORDER BY finished_at DESC, run_id DESC LIMIT 1"
        ).fetchone()
        if finished is not None and (latest is None or finished > parse_timestamp(latest[1])):
            return "ok", finished
        if latest is None:
            return None, None
        successful = conn.execute(
            "SELECT MAX(finished_at) FROM job_runs WHERE job = 'discord' AND status = 'ok'"
        ).fetchone()[0]
        return str(latest[0]), parse_timestamp(successful) if successful else None

    @staticmethod
    def _powerplay_general_finished(conn: sqlite3.Connection) -> datetime | None:
        value = repo.get_meta(conn, POWERPLAY_GENERAL_META_KEY)
        if value is None:
            value = repo.get_meta(conn, "job:powerplay:finished_at")
        try:
            return parse_timestamp(value) if value else None
        except ValueError:
            return None

    def _powerplay_general_interval(self, conn: sqlite3.Connection) -> timedelta:
        interval = timedelta(hours=self.settings.powerplay_interval_hours)
        if repo.get_meta(conn, POWERPLAY_GENERAL_STATUS_META_KEY) == "erreur":
            interval = min(interval, ERROR_RETRY)
        return max(NETWORK_FLOORS["powerplay"], interval)

    @staticmethod
    def _powerplay_general_delay(last_general, interval, now):
        if last_general is None:
            return timedelta(seconds=15)
        if last_general < tick_boundary(now):
            return timedelta(0)
        return max(timedelta(0), last_general + interval - now)

    def _schedule_powerplay(self) -> None:
        """Rearm active readings and the independent general deadline through the shared floor."""
        if not self._powerplay_enabled():
            return
        now = self.clock()
        with self._job_lock:
            conn = self._connection()
            last_general = self._powerplay_general_finished(conn)
            interval = self._powerplay_general_interval(conn)
            last_finished = self._last_finished(conn, "powerplay")
        delay = self._powerplay_general_delay(last_general, interval, now)
        if self._powerplay_active_addresses(now):
            active_delay = (
                NETWORK_FLOORS["powerplay"]
                if last_finished is None
                else max(timedelta(0), last_finished + NETWORK_FLOORS["powerplay"] - now)
            )
            delay = min(delay, active_delay)
        self._request_safely("powerplay", tr(POWERPLAY_ACTIVE_TRIGGER), delay)

    def _job_sites(self) -> str:
        from emerit.sources.community import import_sites

        settings = self.settings
        with self._scheduled_collection(settings, "sites", self._job_sites) as (conn, client, attempt):
            counts = import_sites(conn, client, settings, self.rules, resolve=True, write_lock=self._job_lock)
            with db.write_transaction(conn, self._job_lock):
                repo.set_meta(conn, SITES_META_KEY, sources_signature())
            lang = i18n.interface()
            attempt.summary = ", ".join(f"{source} {lang.num(count)}" for source, count in counts.items()) or lang.tr(
                "rien"
            )
        if not self.stop_event.is_set() and self.settings.db_path == settings.db_path:
            self.scheduler.request("candidates", trigger="listes", delay=timedelta(seconds=5), inputs_changed=True)
        return attempt.summary

    @contextmanager
    def _enrichment_writer(self, trace: str, stage: str):
        waiting = time.monotonic()
        with self._job_lock:
            acquired = time.monotonic()
            try:
                yield
            finally:
                ranking_diagnostics.info(
                    "enrichment_lock trace=%s stage=%s wait_ms=%.3f held_ms=%.3f",
                    trace,
                    stage,
                    (acquired - waiting) * 1000,
                    (time.monotonic() - acquired) * 1000,
                )

    def _job_enrich(self) -> str:
        with self._enrich_pass_lock:
            return self._run_enrichment()

    def _run_enrichment(self) -> str:
        from emerit.sources.spansh import RETIRED_RETRY

        settings = self.settings
        limit = min(max(0, settings.enrich_per_run), ENRICH_MAX_PER_RUN)
        dispatch = self.scheduler.dispatch_input_for("enrich", self._job_enrich)
        interval = (dispatch[0].interval if dispatch else None) or timedelta(hours=1)
        if limit == 0:
            if dispatch:
                raise JobDeferred(interval, fallback_trigger="intervalle")
            return tr(N_("désactivé"))
        trace = uuid4().hex[:12]
        done: dict[int, str] = {}
        received_operations = 0
        remaining = limit
        prospects = None
        last_prospect = self._last_automatic_enrichment_was_prospect
        attempt = None
        try:
            request_ids: list[int] = []
            with self._scheduled_collection(settings, "enrich", self._job_enrich, request_ids=request_ids) as (
                transfer,
                client,
                attempt,
            ):
                with self._enrichment_writer(trace, "plan"):
                    conn = self._connection()
                    self._ensure_derived(conn)
                    with self._enrich_lock:
                        self._sync_enrichment_profile()
                        needs_automatic = len(self._enrich_first) < limit
                ranked = []
                if needs_automatic:
                    started = time.monotonic()
                    ranked = self._enrichment_targets(conn, limit=limit, checked_at=self.clock(), locked=False)
                    ranking_diagnostics.info(
                        "enrichment_rank_plan trace=%s selected=%d seconds=%.3f",
                        trace,
                        len(ranked),
                        time.monotonic() - started,
                    )
                while remaining:
                    with self._enrichment_writer(trace, "dispatch"):
                        if not self._enrichment_owner_current(conn, settings):
                            break
                        target = self._next_enrichment_target(ranked, prospects, remaining, last_prospect, done)
                        if target is not None:
                            stage, address, name = target
                            remaining -= 1
                            if stage != "opened":
                                last_prospect = stage == "prospect"
                            with self._enrich_lock:
                                if stage == "opened":
                                    self._enrich_first.remove((address, name))
                                self._enrich_running.add(address)
                        elif prospects is not None:
                            break
                    if target is not None:
                        request_ids.clear()
                        operations = self._fetch_enrichment(
                            conn, transfer, client, settings, trace, target, request_ids, attempt
                        )
                        if operations is not None:
                            received_operations += operations
                            done[address] = f"{name} ({i18n.interface().num(operations)})"
                        continue
                    ranked = [row for row in ranked if row[0] not in done]
                    if remaining == 1 and ranked and last_prospect:
                        prospects = []
                    else:
                        prospects = self._discover_enrichment_markets(conn, settings, ranked, done, remaining, trace)
                if not attempt.success:
                    raise collection_pass.CollectionUnavailable(tr(RETIRED_RETRY))
                attempt.summary = (
                    tr(N_("enrichis : {0}")).format(", ".join(done.values()))
                    if done
                    else tr(N_("aucune destination à enrichir"))
                )
        except JobDeferred:
            raise
        except Exception as exc:
            if not dispatch or (attempt is not None and attempt.started is not None):
                raise
            log.warning("local enrichment preparation failed before any request", exc_info=True)
            raise JobDeferred(min(interval, ERROR_RETRY)) from exc
        finally:
            can_continue = not self.stop_event.is_set() and self.settings.db_path == settings.db_path
            if received_operations and can_continue:
                self.scheduler.request(
                    "candidates", trigger="enrichissement", delay=timedelta(seconds=5), inputs_changed=True
                )
            with self._enrich_lock:
                if can_continue and self._enrich_profile == settings.db_path:
                    self._enrich_first[:] = [item for item in self._enrich_first if item[0] not in done]
                waiting = bool(self._enrich_first)
            if waiting and can_continue:
                self.scheduler.request("enrich", trigger="fiche")
        if attempt.started is None and dispatch:
            # A local inspection does not consume the network deadline. A sheet opened in the
            # meantime keeps its own request; otherwise inspect the ranking on the next interval.
            raise JobDeferred(interval, fallback_trigger="intervalle")
        return attempt.summary

    def _fetch_enrichment(self, owner, transfer, client, settings, trace, target, request_ids, attempt) -> int | None:
        """Recheck the target at dispatch, then receive and store it on the pass's connection."""
        from emerit.sources.spansh import enrich_system

        stage, address, name = target
        dispatched = None
        received_operations = None
        missing_dump = False
        retry_opened = False
        previous_requests = attempt.requests

        def before_send() -> None:
            nonlocal dispatched
            if stage == "opened":
                with self._enrichment_writer(trace, "admission"):
                    if not self._enrichment_owner_current(owner, settings):
                        raise _EnrichmentRetired()
            else:
                started = time.monotonic()
                eligible = self._automatic_enrichment_current(owner, transfer, settings, trace, target, request_ids)
                ranking_diagnostics.info(
                    "enrichment_check trace=%s source=%s eligible=%d seconds=%.3f",
                    trace,
                    stage,
                    eligible,
                    time.monotonic() - started,
                )
                if not eligible:
                    raise _EnrichmentRetired()
            if dispatched is None:
                dispatched = time.monotonic()

        try:
            counts = enrich_system(
                transfer, client, settings, address, before_send=before_send, write_lock=self._job_lock
            )
            received_operations = sum(counts.values())
            return received_operations
        except _EnrichmentRetired:
            retry_opened = True
            if attempt.requests > previous_requests:
                attempt.success = False
            ranking_diagnostics.info("enrichment_retired trace=%s source=%s", trace, stage)
            return None
        except HttpError as exc:
            missing_dump = exc.status == 404
            retry_opened = not isinstance(exc, Cancelled) and (exc.status == 0 or exc.status in RETRY_STATUSES)
            raise
        except Exception:
            retry_opened = attempt.requests == previous_requests
            raise
        finally:
            with self._enrich_lock:
                if self._enrich_profile == settings.db_path:
                    self._enrich_running.discard(address)
                    if self.settings.db_path == settings.db_path:
                        if stage != "opened" and (received_operations is not None or missing_dump):
                            self._last_automatic_enrichment_was_prospect = stage == "prospect"
                        if received_operations is not None:
                            self._enrich_done.add(address)
                        elif retry_opened and stage == "opened" and not self.stop_event.is_set():
                            # An unsent sheet retains its slot; a failed transfer lets other waiting sheets go first.
                            if attempt.requests == previous_requests:
                                self._enrich_first.insert(0, (address, name))
                            else:
                                self._enrich_first.append((address, name))
            if dispatched is not None:
                ranking_diagnostics.info(
                    "enrichment_fetch_store trace=%s source=%s operations=%s seconds=%.3f",
                    trace,
                    stage,
                    received_operations if received_operations is not None else "unavailable",
                    time.monotonic() - dispatched,
                )

    def _enrichment_owner_current(self, conn: sqlite3.Connection, settings: Settings) -> bool:
        return (
            not self.stop_event.is_set()
            and self.settings is settings
            and self._job_conn is conn
            and self._job_conn_path == str(settings.db_path)
        )

    def _next_enrichment_target(self, ranked, prospects, remaining, last_prospect, done):
        """Reserve an open sheet or the highest eligible automatic slot under the writer lock."""
        with self._enrich_lock:
            while self._enrich_first and self._enrich_first[0][0] in done:
                self._enrich_first.pop(0)
            if self._enrich_first:
                return "opened", *self._enrich_first[0]
        if prospects is None:
            return None
        for targets in (ranked, prospects):
            while targets and targets[0][0] in done:
                targets.pop(0)
        if ranked and (remaining > 1 or not prospects or last_prospect):
            return "ranked", *ranked.pop(0)
        if prospects:
            return "prospect", *prospects.pop(0)
        return None

    def _discover_enrichment_markets(self, conn, settings, ranked, done, remaining, trace):
        """Nominate markets on a private snapshot while navigation can use the shared writer."""
        started = time.monotonic()
        try:
            if not self._enrichment_owner_current(conn, settings):
                return []
            found = self._market_enrichment_targets(conn)
            excluded = set(done).union(address for address, _ in ranked)
            return [row for row in found if row[0] not in excluded][:remaining]
        finally:
            ranking_diagnostics.info("enrichment_discovery trace=%s seconds=%.3f", trace, time.monotonic() - started)

    def _enrichment_inputs(self, conn):
        return (
            self.role_context_stamp(),
            self.ranking_epoch(),
            self._ranking_publication,
            self.live.departure_revision(),
            self.reference_system,
            self.activities,
            id(self.rules),
            conn.execute("PRAGMA data_version").fetchone()[0],
        )

    def _automatic_enrichment_current(self, owner, transfer, settings, trace, target, request_ids) -> bool:
        """Recheck every dispatch, including retries whose only changed input is the time."""
        from emerit.sources.spansh import ENRICH_VALID_DAYS

        stage, address, name = target
        for _ in range(2):
            with self._enrichment_writer(trace, "admission"):
                if not self._enrichment_owner_current(owner, settings) or owner.in_transaction:
                    return False
                before = owner.total_changes, self._enrichment_inputs(transfer)
            quote_dates = {}
            started_at = self.clock()
            current = (
                self._market_enrichment_targets(
                    owner, address=address, excluded_requests=request_ids, quote_dates=quote_dates
                )
                if stage == "prospect"
                else self._enrichment_targets(owner, address=address, locked=False)
            )
            with self._enrichment_writer(trace, "admission"):
                if not self._enrichment_owner_current(owner, settings) or owner.in_transaction:
                    return False
                now = self.clock()
                eligible = (
                    (address, name) in current
                    and not repo.enriched_recently(transfer, address, now, ENRICH_VALID_DAYS)
                    and not repo.empty_dump_recently(transfer, address, now, ENRICH_VALID_DAYS)
                )
                if eligible and stage == "prospect":
                    now = self.clock()
                    seen = quote_dates.get(address)
                    eligible = (
                        now >= started_at
                        and seen is not None
                        and iso_utc(now - timedelta(hours=settings.market_max_age_hours)) <= seen <= iso_utc(now)
                    )
                # Recheck the transfer connection after all eligibility reads, including the last dump lookup.
                if before == (owner.total_changes, self._enrichment_inputs(transfer)):
                    return eligible and self._enrichment_owner_current(owner, settings)
        return False

    def _market_enrichment_targets(
        self, owner, *, address=None, excluded_requests=(), quote_dates=None
    ) -> list[tuple[int, str]]:
        """Read the selected ships and market evidence on a private snapshot for this profile."""
        settings = self.settings
        if not self._enrichment_owner_current(owner, settings):
            return []
        with closing(db.connect_readonly(settings.db_path)) as reader:
            reader.execute("PRAGMA query_only=ON")
            reader.set_progress_handler(self.stop_event.is_set, 4000)
            try:
                with repo.fleet_read_snapshot(reader):
                    targets = self._read_market_enrichment_targets(
                        reader, address=address, excluded_requests=excluded_requests, quote_dates=quote_dates
                    )
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT and self.stop_event.is_set():
                    return []
                raise
        return targets if self._enrichment_owner_current(owner, settings) else []

    def _read_market_enrichment_targets(
        self, conn, *, address=None, excluded_requests=(), quote_dates=None
    ) -> list[tuple[int, str]]:
        """Find prospects in the given local snapshot under the current fleet and market selections."""
        from emerit.sources.spansh import ENRICH_VALID_DAYS

        settings, rules, now = self.settings, self.rules, self.clock()
        reference = self.reference_system
        if self.stop_event.is_set():
            return []
        center = candidate_engine._reference_position(conn, reference)
        if center is None or self.role_snapshot() is None:
            return []
        activities = self.activities
        if candidate_engine.MINING_ACTIVITY not in activities or activities != repo.chosen_activities(
            conn, candidate_engine.DEFAULT_ACTIVITIES
        ):
            return []
        selection = market_selection.initial_stamp_strict(conn)
        if selection[1] is None:
            return []
        stamp = self.role_context_stamp()
        try:
            roles, legacy, _ = self._read_role_inputs(conn)
            if not self._roles_match_received(roles, legacy):
                return []
            configured = self._role_worker_settings(roles, legacy)
            _, used, methods = self._ranking_evaluation_inputs(conn, roles, legacy, configured, rules, now)
        except (ship_role_reader.RoleReadFailure, Refusal):
            return []
        pads = candidate_engine._laser_market_requirements(conn, used, rules, configured, methods)
        targets = candidate_engine.laser_market_prospects(
            conn,
            configured,
            rules,
            self.clock(),
            pads,
            center,
            valid_days=ENRICH_VALID_DAYS,
            address=address,
            excluded_requests=excluded_requests,
            quote_dates=quote_dates,
        )
        if (
            self.stop_event.is_set()
            or settings is not self.settings
            or rules is not self.rules
            or reference != self.reference_system
            or stamp != self.role_context_stamp()
            or self.activities != activities
            or activities != repo.chosen_activities(conn, candidate_engine.DEFAULT_ACTIVITIES)
            or market_selection.initial_stamp_strict(conn) != selection
        ):
            return []
        return targets

    def _enrichment_targets(
        self,
        conn: sqlite3.Connection,
        *,
        limit: int | None = None,
        checked_at: datetime | None = None,
        address: int | None = None,
        locked: bool = True,
    ) -> list[tuple[int, str]]:
        """Select a ranked prefix or recheck one destination within its native admission."""
        from emerit.sources.spansh import ENRICH_VALID_DAYS

        if limit is not None and limit <= 0:
            return []
        acquired = self._ranking_acquire("automatic", locked=locked)
        if acquired is None:
            return []
        stack, current, decision, epoch, publication = acquired
        try:
            if decision.state != "current" or conn is not current.origin.writer:
                return []
            index = " INDEXED BY ix_candidates_system" if address is not None else ""
            query = (
                "SELECT system_address, system_name, json_extract(evidence, '$.needs_enrichment')"
                f" FROM candidates{index} WHERE run_id = ?"
            )
            params = (current.head.run_id,)
            if address is not None:
                query += " AND system_address = ?"
                params += (address,)
            source = current.reader.connection
            selected = []
            for target, name, needed in source.execute(query + " ORDER BY rank", params):
                if target is None or not needed:
                    continue
                if checked_at is not None and (
                    repo.enriched_recently(source, target, checked_at, ENRICH_VALID_DAYS)
                    or repo.empty_dump_recently(source, target, checked_at, ENRICH_VALID_DAYS)
                ):
                    continue
                selected.append((int(target), str(name)))
                if limit is not None and len(selected) >= limit:
                    break
            if self._ranking_finish(current, epoch, publication, "automatic", locked=locked).state != "current":
                return []
            return selected
        finally:
            stack.close()

    def _job_factions(self) -> str:
        """Faction de chaque station et états de chaque faction, relus du dump Spansh local, une fois."""
        from emerit.sources.spansh import import_dump_factions

        path = self._galaxy_dump()
        if not path.is_file():
            return tr(N_("fichier galactique Spansh absent : les factions viennent de tes sauts, d’EDDN et de Spansh"))
        with self._job_lock:
            conn = self._connection()
            if repo.get_meta(conn, FACTIONS_IMPORT_META_KEY):
                return tr(N_("déjà fait"))
            report = import_dump_factions(conn, path, should_stop=self.stop_event.is_set)
        self._forget_factions()  # des factions relues du dump, même en partie
        if not report.finished_at:
            lang = i18n.interface()
            return lang.ntr(
                "Relecture interrompue après {0} système. Lecture depuis le début au prochain lancement.",
                "Relecture interrompue après {0} systèmes. Lecture depuis le début au prochain lancement.",
                report.seen,
            ).format(lang.num(report.seen))
        self.scheduler.request("candidates", trigger="factions", delay=timedelta(seconds=5), inputs_changed=True)
        lang = i18n.interface()
        return lang.ntr(
            "Factions des stations et états relus pour {0} système dans {1}.",
            "Factions des stations et états relus pour {0} systèmes dans {1}.",
            report.kept,
        ).format(lang.num(report.kept), path.name)

    @staticmethod
    def _restore_update_job(
        job: Job, state: update_checks.CheckState, *, reported: tuple[datetime, str] | None = None
    ) -> None:
        if (reported or (job.last_finished_at, job.last_status)) != (state.finished, state.status):
            job.last_summary = job.last_outcome = None
        job.last_finished_at, job.last_status, job.last_ok_at = state.finished, state.status, state.succeeded

    def request_update_check(self) -> bool:
        """Check the manifest on a click, independently of automatic jobs. Repeated clicks share one worker."""
        with self._manual_update_lock:
            if self.stop_event.is_set() or self.settings.offline_mode or not self.settings.update_url:
                return False
            if self._manual_update_thread is not None and self._manual_update_thread.is_alive():
                return False
            self._manual_update_thread = threading.Thread(
                target=self._manual_update_check, name="emerit-check-update", daemon=True
            )
            self._manual_update_thread.start()
        return True

    def _sync_update_schedule(
        self, state: update_checks.CheckState, *, reported: tuple[datetime, str] | None = None
    ) -> None:
        with self.scheduler._lock:
            job = next((entry for entry in self.scheduler.jobs if entry.name == "update"), None)
            if job is None or job.running:
                return
            self._restore_update_job(job, state, reported=reported)
            if job.due_at is None or job.interval is None:
                return
            if state.finished is not None:
                if job.requested == "démarrage" and reported is None:
                    job.requested = None
                if job.requested is None:
                    job.due_at = state.finished + job.retry_interval(failed=state.status == "erreur")
            job.due_at = max(job.due_at, state.next_allowed(NETWORK_FLOORS["update"]) or job.due_at)

    def _manual_update_check(self) -> None:
        try:
            self._job_update(manual=True)
        except Exception as exc:  # noqa: BLE001 - report the failure without exposing the configured URL
            log.warning("Manual update check failed (%s)", type(exc).__name__)
            result = {"status": "failed"}
        else:
            result = {"status": "ok"}
        if not self.stop_event.is_set():
            self._emit("manual_update_check", result)

    def _job_update(self, *, manual: bool = False) -> str:
        """Lit le manifeste de mise à jour et propose la version disponible. Une
        tentative courte (`UPDATE_TIMEOUT`), hors du verrou des tâches, la requête journalisée après coup : une page
        qui ne répond pas ne retient ni les autres tâches ni la fermeture d'Emerit (D218)."""
        if not manual:
            self._update_completed = None
        with closing(db.connect(self.settings.db_path)) as conn:
            with self._update_admission_lock:
                check = self._manifest_in_flight
                owner = check is None
                if check is None:
                    state, wait = update_checks.admit(conn, self.clock, NETWORK_FLOORS["update"], on_demand=manual)
                    if not manual:
                        with self.scheduler._lock:
                            job = next((entry for entry in self.scheduler.jobs if entry.name == "update"), None)
                            if job is not None:
                                self._restore_update_job(job, state)
                    if wait is not None:
                        raise JobDeferred(wait)
                    check = self._manifest_in_flight = _ManifestCheck(Future())
            try:
                if owner:
                    try:
                        check.result.set_result(self._read_update_manifest(conn, check, manual=manual))
                    except BaseException as exc:
                        check.result.set_exception(exc)
                return check.result.result()
            finally:
                if not manual:
                    self._update_completed = check.completed
                if owner:
                    with self._update_admission_lock:
                        self._manifest_in_flight = None

    def _read_update_manifest(self, conn: sqlite3.Connection, check: _ManifestCheck, *, manual: bool) -> str:
        def log_transaction():
            conn.execute("BEGIN IMMEDIATE")
            return conn

        client = self._client(conn, request_scope=log_transaction)
        client.timeout = UPDATE_TIMEOUT
        success = False
        try:
            release = update.check(self.settings, client)
            success = True
        finally:
            finished = self.clock()
            update_checks.finish(conn, finished, success=success)
            self.update_history = update_checks.load(conn)
            if not self.stop_event.is_set():
                self._emit("update_history", {})
            check.completed = (finished, "ok" if success else "erreur")
            if manual:
                self._sync_update_schedule(self.update_history)
        if self.stop_event.is_set():
            return ""
        self.available_update = release
        self._offer_installer(conn, release)
        self._emit(
            "update",
            {
                "current": __version__,
                "version": release.version if release else None,
                "notes": release.notes_url if release else None,
                "published": release.published if release else None,
            },
        )
        if release:
            return tr(N_("version {0} disponible")).format(release.version)
        return tr(N_("à jour ({0})")).format(__version__)

    def _auto_install_enabled(self) -> bool:
        if not automatic_update.enabled(self.settings):
            return False
        saved = self.startup_options()
        return (
            all(saved[key] for key in ("update_install", "jobs_enabled", "update_check")) and not saved["offline_mode"]
        )

    def _offer_installer(self, conn: sqlite3.Connection, release: update.Release | None) -> None:
        if self.settings.update_url != DEFAULT_UPDATE_URL:
            return
        allowed = automatic_update.offered(conn, release)
        with self._prepare_lock:
            if self.stop_event.is_set():
                return
            if not release or not self._auto_install_enabled() or not allowed:
                self._prepare_release = None
                self.update_preparation = "manual" if release and not allowed and self._auto_install_enabled() else ""
                return
            if self._prepare_release == release and self.update_preparation in ("downloading", "ready"):
                return
            self._prepare_release = release
            self.update_preparation = "downloading"
            if self._prepare_thread is None:
                self._prepare_thread = threading.Thread(
                    target=self._prepare_installer, name="emerit-setup", daemon=True
                )
                self._prepare_thread.start()

    def _prepare_installer(self) -> None:
        """Follow the newest offer without holding the scheduler or competing with a manual download."""
        while True:
            with self._prepare_lock:
                release = self._prepare_release
                if release is None or self.stop_event.is_set():
                    self._prepare_thread = None
                    return

            def current(release: update.Release = release) -> bool:
                return (
                    not self.stop_event.is_set() and self._prepare_release == release and self._auto_install_enabled()
                )

            def progress(_done: int, _total: int | None) -> None:
                if not current():
                    raise update.UpdateError(N_("téléchargement annulé"))

            status = ""
            try:
                with self._setup_lock:
                    if current():
                        self._download_setup(release, progress)
                        if current():
                            status = "ready" if automatic_update.prepare(self.settings, release) else "manual"
            except Exception:  # noqa: BLE001 - a failed transfer leaves the current session usable
                if current():
                    log.warning("Could not prepare the update", exc_info=True)
                    status = "failed"
            with self._prepare_lock:
                if self._prepare_release != release:
                    continue
                self.update_preparation = status
                self._prepare_thread = None
            if not self.stop_event.is_set():
                self._emit("update_preparation", {})
            return

    def download_update(self, progress: Callable[[int, int | None], None] | None = None) -> Path:
        """Télécharge l'installeur de la version annoncée (empreinte vérifiée) ; les requêtes sont journalisées
        après coup, pour ne pas tenir le verrou des tâches pendant le téléchargement."""
        release = self.available_update
        if release is None:
            raise update.UpdateError(N_("aucune mise à jour annoncée"))
        with self._setup_lock:
            return self._download_setup(release, progress)

    def _download_setup(self, release: update.Release, progress: Callable[[int, int | None], None] | None) -> Path:
        requests: list[dict[str, Any]] = []
        client = HttpClient(self.settings, request_log=requests.append, cancel=self.stop_event)
        try:
            return update.download(self.settings, release, client=client, progress=progress)
        finally:
            self._record_requests(requests)

    def _job_history(self) -> str:
        settings = self.settings
        dispatch = self.scheduler.dispatch_input_for("history", self._job_history)
        try:
            return self._read_history_job(settings, dispatch)
        except archive_zones.ZoneChanged:
            if dispatch and self.settings.db_path != settings.db_path:
                self._defer_changed_collection_profile(dispatch[0], "history")
            if dispatch:
                self._schedule_archive_zone(archive_zones.FOLLOWED_FACTION)
            raise JobDeferred(timedelta(seconds=5), resume_interval=True) from None
        except JobDeferred as exc:
            if dispatch and self.settings.db_path != settings.db_path and not exc.reset_started:
                self._defer_changed_collection_profile(dispatch[0], "history")
            raise
        except Exception as exc:
            if not dispatch or dispatch[1].recorded:
                raise
            log.warning("local archive preparation failed before a recorded transfer", exc_info=True)
            raise JobDeferred(ERROR_RETRY) from exc

    def _read_history_job(self, settings, dispatch) -> str:
        """Ta puissance suivie d'office, zones recalculées (le territoire bouge chaque jeudi), puis les journées
        d'archive EDDN qui manquent. Hors ligne, seule la zone est recalculée : le direct en a besoin pour ranger.

        La zone de ta puissance comprend aussi les systèmes de la faction suivie (écran Stratégie), ceux de la faction
        des messages Discord quand elle diffère (carte BGS des Réglages, décision 8 : ses approches se jugent sur ces
        données) et tes cibles système ; un système qui y entre est rattrapé sur les journées déjà rejouées, depuis le
        cache local."""
        from emerit import history

        now = self.clock()
        trace = uuid4().hex[:12]
        with self._job_lock:
            if self.settings.db_path != settings.db_path:
                raise JobDeferred(timedelta(0))
            owner = self._connection()
            history.ensure_selected(owner, settings, now)
            zone_request = repo.get_meta(owner, archive_zones.REQUEST_KEY)

        def stopped():
            return (
                self.stop_event.is_set()
                or self.settings.db_path != settings.db_path
                or self.settings.offline_mode
                or bool(dispatch and not dispatch[0].enabled)
            )

        @contextmanager
        def writer(stage: str):
            waiting = time.monotonic()
            acquired = None
            try:
                with self._job_lock:
                    if (
                        owner is not self._job_conn
                        or self._job_conn_path != str(settings.db_path)
                        or self.settings.db_path != settings.db_path
                    ):
                        raise JobDeferred(timedelta(0))
                    acquired = time.monotonic()
                    try:
                        yield owner
                    finally:
                        held = time.monotonic() - acquired
            finally:
                if acquired is not None:
                    ranking_diagnostics.info(
                        "history_lock trace=%s stage=%s wait_ms=%.3f held_ms=%.3f",
                        trace,
                        stage,
                        (acquired - waiting) * 1000,
                        held * 1000,
                    )

        with closing(db.connect_readonly(settings.db_path)) as reader:

            def extras():
                _typed, faction = self._followed_faction(reader)
                _named, discord = alerts.discord_faction(reader, resolve=self._resolve_faction)
                return strategy_engine.zone_extras(reader, faction, discord)

            for row in repo.tracked_powers(reader):
                power = str(row["power"])
                history.update_zone(
                    reader,
                    power,
                    self.rules,
                    now,
                    extra=extras if power == settings.power else (),
                    writer=writer,
                    archive_days=settings.archive_days,
                )
            size = reader.execute(
                "SELECT COUNT(DISTINCT system_address) FROM tracked_zone JOIN tracked_powers USING(power)"
                " WHERE active=1"
            ).fetchone()[0]
            language = i18n.interface()
            zone_label = language.ntr("{0} système suivi", "{0} systèmes suivis", size).format(language.quantity(size))
            delay = None
            deadline = None
            if settings.offline_mode:
                summary = (
                    zone_label
                    + " · "
                    + language.tr(N_("Hors ligne. Reprise des archives au prochain passage en ligne."))
                )
                delay = timedelta(hours=12)
            else:
                with (
                    self._scheduled_collection(settings, "history", self._job_history, local_when_paced=True) as (
                        _transfer,
                        client,
                        attempt,
                    ),
                    history.monitor_batches(trace, self._archive_batch_writing, ranking_diagnostics.info),
                ):
                    if isinstance(attempt, collection_pass.CollectionPaced):
                        deadline = self.clock() + attempt.wait
                    report = history.catch_up(
                        reader, client, settings, today=now.astimezone(UTC).date(), should_stop=stopped, writer=writer
                    )
                    summary = zone_label + " · " + report.summary(language)
                    if isinstance(attempt, collection_pass.CollectionPass) and attempt.requests:
                        attempt.summary = summary
                        if report.interrupted:
                            raise collection_pass.CollectionUnavailable(summary)
                    elif deadline is not None and report.pending_days:
                        delay = max(timedelta(0), deadline - self.clock())
                    elif report.interrupted or report.pending_days:
                        delay = ERROR_RETRY
                    else:
                        delay = timedelta(hours=12)
                if report.days or report.local_kept or delay is None:
                    self._request_safely("discord", "historique", DISCORD_AFTER)
            self._forget_factions()
            checked = self.clock()
            previous = repo.collection_result(reader, "history") if dispatch and delay is not None else None
            if deadline is not None and previous is not None and previous.finished is not None:
                deadline = max(deadline, previous.finished + NETWORK_FLOORS["history"])
                delay = max(delay, deadline - checked)
            if not settings.offline_mode and (zone_request or (dispatch and delay is not None)):
                with writer("local_schedule") as target, db.write_transaction(target):
                    target.execute(
                        "DELETE FROM meta WHERE key=? AND value=?", (archive_zones.REQUEST_KEY, zone_request)
                    )
                    if dispatch and delay is not None:
                        repo.set_meta(
                            target,
                            "job:history:local_schedule",
                            f"{checked.isoformat()} {(checked + delay).isoformat()}",
                        )
            if dispatch and not settings.offline_mode:
                pending_zone = archive_zones.requested_check(repo.get_meta(reader, archive_zones.REQUEST_KEY))
                if pending_zone:
                    self._resume_archive_zone(pending_zone)
            if dispatch and delay is not None:
                self._restore_community_job(dispatch[0], previous, deadline)
                with self.scheduler._lock:
                    dispatch[0].local_checked_at = checked
                    dispatch[0].last_summary = summary
                raise JobDeferred(delay, resume_interval=True)
        return summary

    def _job_discord(self, *, paced: bool = False) -> str:
        """Alertes et rapport de la semaine sur Discord (D154), s'ils sont activés dans l'onglet Réglages : rien ne part
        sinon. Une erreur d'envoi fait échouer la tâche (elle retente dans la demi-heure) sans perdre ce qui est
        parti."""
        now = self.clock()
        with self._force_lock:
            requested = dict(self._force_reports)
        force: set[str] = set()
        with self._job_lock:
            conn = self._connection()
            config = self._auto_settings(conn)
            hooks = self._webhook_urls(conn)
            # le périmètre des réglages Discord, jamais les filtres de l'écran Stratégie (décision 8)
            scope = self._discord_scope(conn, config)
            reservation = uuid4().hex

            def admit_pass() -> bool:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    last = self._last_finished(conn, "discord")
                    unfinished = repo.get_meta(conn, "job:discord:unfinished")
                    if unfinished != self._discord_orphan_marker:
                        self._discord_orphan_marker = unfinished or None
                        self._discord_orphan_not_before = (
                            self.clock() + NETWORK_FLOORS["discord"] if unfinished else None
                        )
                    moment = self.clock()
                    deadlines = [moment]
                    if unfinished and self._discord_orphan_not_before is not None:
                        deadlines.append(self._discord_orphan_not_before)
                    if last is not None:
                        deadlines.append(last + NETWORK_FLOORS["discord"])
                    delay = max(deadlines) - moment
                    if delay <= timedelta(0):
                        repo.set_meta(conn, "job:discord:unfinished", reservation)
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                if delay > timedelta(0):
                    raise JobDeferred(delay)
                return True

            def finish_pass(status: str) -> None:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if repo.get_meta(conn, "job:discord:unfinished") != reservation:
                        raise RuntimeError("Discord pass reservation changed")
                    if status != "ok" and not repo.get_meta(conn, "job:discord:last_success_at"):
                        _, previous_ok = self._discord_run_state(conn, self._last_finished(conn, "discord"))
                        if previous_ok is not None:
                            repo.set_meta(conn, "job:discord:last_success_at", iso_utc(previous_ok))
                    finished_at = iso_utc(self.clock())
                    repo.set_meta(conn, "job:discord:finished_at", finished_at)
                    repo.set_meta(conn, "job:discord:last_pass_status", status)
                    if status == "ok":
                        repo.set_meta(conn, "job:discord:last_success_at", finished_at)
                    repo.delete_meta(conn, "job:discord:unfinished")
                    conn.execute("COMMIT")
                    self._discord_orphan_not_before = None
                    self._discord_orphan_marker = None
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise

            def refresh_automatic_route():
                # Wait for earlier settings commits while holding the automatic-send guard.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    current_config = self._auto_settings(conn)
                    current_hooks = self._webhook_urls(conn)
                    current_scope = self._discord_scope(conn, current_config)
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                with self._force_lock:
                    for kind, request in requested.items():
                        if self._force_reports.get(kind) != request:
                            continue
                        del self._force_reports[kind]
                        same_route = (
                            share.webhook_identity(current_hooks.get(kind) or "") == request[0]
                            and _webhook_revision(repo.get_meta(conn, WEBHOOK_META_KEYS[kind])) == request[1]
                        )
                        if same_route:
                            force.add(kind)
                        else:
                            self._report_request_outcomes[kind] = "route_changed"
                return current_scope, current_config, current_hooks

            pacing = {"admit": admit_pass, "finish": finish_pass} if paced else {}
            outcome = alerts.run(
                conn,
                self._client(conn),
                self.rules,
                scope,
                config,
                hooks,
                now,
                force=force,
                refresh=refresh_automatic_route,
                history=self._strategy_history,
                **pacing,
            )
        self._auto_errors = dict(outcome.errors)
        if outcome.errors:
            raise share.ShareError(outcome.summary())
        return outcome.summary()

    def _webhook_urls(self, conn: sqlite3.Connection) -> dict[str, str | None]:
        """Adresses des webhooks reliés, déchiffrées pour ce passage ; None pour un webhook absent ou illisible."""
        out: dict[str, str | None] = {}
        for kind, key in WEBHOOK_META_KEYS.items():
            stored = repo.get_meta(conn, key)
            try:
                out[kind] = vault.unprotect(stored) if stored else None
            except ValueError:
                log.warning("webhook %s illisible : à saisir de nouveau", kind)
                out[kind] = None
        return out

    def _job_prune(self) -> str:
        with self._job_lock:
            conn = self._connection()
            with repo.candidate_write_transaction(conn):
                removed = repo.prune_market_observations(conn, self.settings.market_history_days)
                runs = repo.prune_candidate_runs(conn, CANDIDATE_RUNS_KEPT)
                history_rows = repo.prune_history(conn, self.settings.history_retention_days)
        lang = i18n.interface()
        return lang.tr(
            "Nettoyage terminé. Observations de marché supprimées : {0}. "
            "Anciens classements : {1}. Lignes d’historique des factions : {2}."
        ).format(lang.num(removed), lang.num(runs), lang.num(history_rows))

    # --- vues -------------------------------------------------------------------------------------------------

    def _read(self) -> sqlite3.Connection:
        return db.connect_readonly(self.settings.db_path)

    def squadron_faction_preview(
        self, typed: str, *, expected_settings: Settings, cancelled: Callable[[], bool]
    ) -> faction_preview.Snapshot:
        """Read local presences for the field's exact input, never the followed faction."""
        if not typed.strip():
            return faction_preview.Snapshot(typed, "empty")
        path = expected_settings.db_path

        def stopped() -> bool:
            return (
                cancelled()
                or self.stop_event.is_set()
                or self.settings is not expected_settings
                or self.settings.db_path != path
            )

        conn = None
        try:
            if stopped():
                return faction_preview.Snapshot(typed, "unavailable")
            conn = self._read()
            if stopped():
                return faction_preview.Snapshot(typed, "unavailable")
            result = faction_preview.read(
                conn, typed, resolve=self._resolve_faction, clock=self.clock, cancelled=stopped
            )
            return faction_preview.Snapshot(typed, "unavailable") if stopped() else result
        except Exception:
            # No private path or exception reaches the generic view-worker logger.
            return faction_preview.Snapshot(typed, "unavailable")
        finally:
            if conn is not None:
                conn.close()

    def bgs_goal_context(
        self,
        address: int,
        faction: str | None = None,
        context: bgs_goals.RequestContext | None = None,
    ) -> bgs_goals.GoalContext:
        """Read a private goal and public facts together, with one local retry."""
        now = self.clock()
        conn = self._read()
        try:
            for _attempt in range(2):
                before = conn.execute("PRAGMA data_version").fetchone()[0]
                document = repo.read_bgs_goal_document(conn, address)
                facts = strategy_engine.bgs_facts(conn, self.rules, address, now)
                raw_states = (
                    tuple(
                        key
                        for item in facts.factions
                        for key in (item.state, *item.active, *item.pending, *item.recovering)
                        if key
                    )
                    if facts is not None
                    else ()
                )
                catalogue = bgs_goals.catalogue(self.rules.bgs_goals, terms.keys("bgs_state"), raw_states)
                selected = faction if faction is not None else document.selected_faction
                entry = document.entry(selected) if selected is not None else None
                advice = (
                    bgs_goals.advise(facts, entry, self.rules.bgs_goals, now=now)
                    if facts is not None and entry is not None and entry.goal is not None
                    else None
                )
                if conn.execute("PRAGMA data_version").fetchone()[0] == before:
                    return bgs_goals.GoalContext(address, document, facts, catalogue, advice, context)
            raise BgsFactsChanged("BGS facts changed during the local read")
        finally:
            conn.close()

    def set_bgs_goal(self, goal: bgs_goals.Goal, *, expected_pair_revision: int, request_id: str) -> _WriteHandle:
        """Queue a private faction goal; publish its receipt only after commit."""
        bgs_goals.validate_goal_structure(goal)
        chosen_at = iso_utc(self.clock())
        committed_candidate: bgs_goals.GoalWriteReceipt | None = None

        def write(conn: sqlite3.Connection) -> bgs_goals.GoalWriteReceipt:
            nonlocal committed_candidate
            facts = strategy_engine.bgs_facts(conn, self.rules, goal.system_address, self.clock())
            if facts is None:
                raise bgs_goals.GoalDataError("system_missing", faction=goal.faction)
            committed_candidate = repo.write_bgs_goal(
                conn,
                goal,
                expected_pair_revision=expected_pair_revision,
                chosen_at=chosen_at,
                request_id=request_id,
            )
            return committed_candidate

        def after() -> None:
            if committed_candidate is not None and committed_candidate.changed:
                self._emit(
                    "bgs_goal", {"address": goal.system_address, "faction": goal.faction, "request_id": request_id}
                )

        return self._write("objectif BGS", write, after)

    def remove_bgs_goal(
        self, address: int, faction: str, *, expected_pair_revision: int, request_id: str
    ) -> _WriteHandle:
        """Queue a private removal, retaining the pair's monotone revision."""
        chosen_at = iso_utc(self.clock())
        committed_candidate: bgs_goals.GoalWriteReceipt | None = None

        def write(conn: sqlite3.Connection) -> bgs_goals.GoalWriteReceipt:
            nonlocal committed_candidate
            committed_candidate = repo.remove_bgs_goal(
                conn,
                address,
                faction,
                expected_pair_revision=expected_pair_revision,
                chosen_at=chosen_at,
                request_id=request_id,
            )
            return committed_candidate

        def after() -> None:
            if committed_candidate is not None and committed_candidate.changed:
                self._emit("bgs_goal", {"address": address, "faction": faction, "request_id": request_id})

        return self._write("suppression objectif BGS", write, after)

    def dashboard(self) -> dict[str, Any]:
        now = self.clock()
        data: dict[str, Any] = {
            "version": __version__,
            "at": iso_utc(now),
            "started_at": iso_utc(self.started_at) if self.started_at else None,
            "collecting": self.collecting,
            "journal_enabled": self.enable_journal,
            "eddn_enabled": self.enable_eddn,
            "other_collector": self.other_collector,
            "warnings": list(self.warnings),
            "retention_ok": self._retention_ok,
            "jobs": self.scheduler.describe(),
            "jobs_enabled": self.settings.jobs_enabled,
            "mining_methods": sorted(self.mining_methods),
            "power": self.settings.power,
            "live": self.live.snapshot(now),
            "last_candidates": self.last_candidates,
        }
        data.update(self._counters())
        try:
            conn = self._read()
        except FileNotFoundError:
            data["status"] = {}
            return data
        try:
            data["status"] = self._status_cached(conn, now)
            data["uncertain_discord_alerts"] = len(repo.discord_alert_intents(conn))
        finally:
            conn.close()
        return data

    def _counters(self) -> dict[str, Any]:
        """Compteurs de la collecte, tenus en mémoire par le lecteur des journaux, l'écoute EDDN et l'écrivain."""
        data: dict[str, Any] = {}
        if self.tailer is not None:
            data["journal"] = {
                "lines": self.tailer.lines_total,
                "events": self.tailer.events_total,
                "batches": self.journal_batches,
            }
        if self.listener is not None:
            data["eddn"] = {
                "received": self.listener.received,
                "kept": self.listener.kept,
                "reconnects": self.listener.reconnects,
                "dropped_backpressure": self.listener.dropped_backpressure,
            }
        if self.writer is not None:
            data["writer"] = {
                "applied": self.writer.applied,
                "failures": self.writer.failures,
                "backlog": self.writer.backlog,
            }
        return data

    def health(self) -> dict[str, Any]:
        """La santé de la collecte telle que le moteur la sait déjà, sans lire la base ni rien calculer : ce qui est
        écouté, les compteurs des journaux et d'EDDN, chaque tâche avec sa dernière réussite et son prochain passage
        (`Scheduler.describe`), les avertissements et les erreurs durables (écriture de la fenêtre ratée, écrivain
        arrêté, tâche en erreur), la mise à jour annoncée. La fenêtre la relit à l'horloge (`frame_view.health_view`,
        `frame_view.banners`) : c'est ici que se lit quand arrivera la prochaine donnée fraîche, puisqu'aucun bouton ne
        la demande (D168)."""
        now = self.clock()
        writer = self.writer
        release = self.available_update
        settings = self.settings
        with self._derivation_state_lock:
            derivation_pending = self._derivation_pending
        return {
            "at": iso_utc(now),
            "started": self.started_at is not None,
            # depuis quand le moteur tourne : une source jamais collectée n'est en retard qu'au-delà de son seuil
            "started_at": iso_utc(self.started_at) if self.started_at else None,
            "collecting": self.collecting,
            "journal_enabled": self.enable_journal,
            "eddn_enabled": self.enable_eddn,
            "offline": settings.offline_mode,
            "starter_data_configured": bool(settings.seed_url),
            "starter_data": self._starter_data_health(str(settings.db_path)),
            "jobs_enabled": self.settings.jobs_enabled,
            "derivation_pending": derivation_pending,
            "journal": self.journal_status(),
            "journal_missing": self.journal_missing,
            "journal_choice": self.journal_choice,
            "other_collector": self.other_collector,
            "warnings": list(self.warnings),
            "last_journal_at": self.live.last_journal_at,
            "retention_ok": self._retention_ok,
            "initial_import_active": self._initial_import_active,
            "counters": self._counters(),
            "jobs": self.scheduler.describe(),
            "tick_settle_hours": TICK_SETTLE.total_seconds() / 3600.0,
            "write_failure": dict(self.write_failure) if self.write_failure else None,
            # l'écrivain de la collecte s'est arrêté sur une erreur SQLite alors que rien ne l'a demandé
            "writer_stopped": writer is not None and not writer.is_alive() and not self.stop_event.is_set(),
            "update": {"version": release.version, "notes": release.notes_url} if release is not None else None,
        }

    def context(self) -> dict[str, Any]:
        """Ce que le bandeau de contexte montre et qui se lit en base : le système où tu es (son état Powerplay et sa
        puissance tels que l'écran Ici les lit, dans la table des systèmes ; la sorte de cible ; la cible Powerplay de
        ta puissance relevée aujourd'hui) et tes mérites du cycle, doublons écartés (`contribution.cycle_merits` : le
        total de l'écran Bilan sur « depuis le tick »). Deux lectures indexées et quelques lignes : la fenêtre la
        demande hors de son fil quand un lot de journaux ou une tâche le justifie, jamais à l'horloge (le tick, lui, se
        lit sur l'horloge seule)."""
        now = self.clock()
        live = self.live.snapshot(now)
        address, name = live.get("system_address"), live.get("star_system")
        data: dict[str, Any] = {
            "at": iso_utc(now),
            "cycle": cycle_id(now),
            "merits_revision": self.merits_revision,
            "merits_at": iso_utc(now),
            "focus_day": self.rules.focus.day(now),
            "power": self.power,
            "journal": self.journal_status(),
            "system": None,
            "merits": None,
            # le lot de journaux qui a signalé le changement est enfilé, pas encore forcément validé : on l'attend,
            # brièvement (le fil des vues sert aussi la fiche de l'écran Ici, et l'écrivain peut attendre le verrou
            # qu'une tâche tient deux minutes) ; hors délai, le bandeau est relu à la fin de la tâche de dérivation
            # que ce lot a demandée (`CONTEXT_JOBS` de la fenêtre)
            "settled": self.writer is None or not self.writer.is_alive() or self.writer.barrier(CONTEXT_SETTLE_SECONDS),
        }
        if name or address is not None:
            data["system"] = {
                "address": int(address) if address is not None else None,
                "name": str(name or address),
                "state": live.get("powerplay_state"),
                "owner": canonical_power(live.get("controlling_power")),
                "target": None,
                "focused": False,
            }
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return data
        try:
            conn.execute("SAVEPOINT context_snapshot")
            data["outing_revision"] = self.outing_revision
            data["tracking_owner"] = outings.owner(conn)
            plan = outings.current(conn, identity=data["tracking_owner"]) if data["tracking_owner"] else None
            data["active_outing"] = plan
            system = data["system"]
            if system is not None and system["address"] is not None:
                row = conn.execute(
                    "SELECT name, controlling_power, powerplay_state FROM systems WHERE system_address = ?",
                    (system["address"],),
                ).fetchone()
                if row is not None:
                    if not name and row[0]:
                        system["name"] = str(row[0])
                    if row[2]:  # l'état connu de la base : celui que l'écran Ici évalue
                        system["state"], system["owner"] = str(row[2]), canonical_power(row[1])
                system["target"] = repo.target_systems(conn).get(system["address"])
                data["outing"] = (
                    plan if plan and system["address"] in {plan["address"], plan["extraction_address"]} else None
                )
                focus = repo.system_focus(conn, system["address"], data["focus_day"])
                system["focused"] = bool(
                    focus is not None
                    and focus["focused"]
                    and repo.focus_owner(conn, focus, self.rules.focus) in (None, canonical_power(self.power))
                )
            data["merits"] = contribution.cycle_merits(conn, now)
            conn.execute("RELEASE context_snapshot")
        except sqlite3.Error:
            log.warning("bandeau de contexte : lecture impossible", exc_info=True)
        finally:
            conn.close()
        return data

    @property
    def merits_revision(self) -> int:
        """Identify the latest received COMMIT that can change cycle merits."""
        with self._merits_lock:
            return self._merits_revision

    def committed_merits(self) -> dict[str, Any] | None:
        """Read canonical cycle merits without a global writer barrier."""
        revision = self.merits_revision
        now = self.clock()
        conn = self._read()
        try:
            conn.execute("SAVEPOINT committed_merits_snapshot")
            merits = contribution.cycle_merits(conn, now)
            conn.execute("RELEASE committed_merits_snapshot")
        finally:
            conn.close()
        if revision != self.merits_revision:
            return None
        return {"revision": revision, "cycle": cycle_id(now), "at": iso_utc(now), "merits": merits}

    def system_names(self) -> list[tuple[str, int, str | None, str | None, str]]:
        """Les systèmes connus localement (systèmes vus, sites importés), pour la complétion de la recherche du
        bandeau : (nom, adresse, état Powerplay, puissance, dernière visite), de quoi distinguer deux systèmes du même
        nom et ouvrir celui qu'on a choisi par son adresse (`frame_view.SystemIndex`). Lue hors du fil de l'interface,
        au lancement et après les tâches qui apportent des systèmes."""
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return []
        try:
            cursor = conn.cursor()
            cursor.row_factory = None  # de simples tuples : 180 000 lignes, lues en une fois
            rows = cursor.execute(
                "SELECT name, system_address, powerplay_state, controlling_power, last_seen_at FROM systems"
                " WHERE name IS NOT NULL AND name != ''"
            ).fetchall()
            rows += [
                (str(row[0]), int(row[1]), None, None, "")
                for row in cursor.execute(
                    "SELECT DISTINCT system_name, system_address FROM site_catalog WHERE system_address IS NOT NULL"
                    " AND system_name IS NOT NULL AND system_name != ''"
                )
            ]
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        return rows

    def set_journal_dir(self, folder: str | Path) -> Path:
        """Mémorise le dossier des journaux choisi dans la fenêtre (écran Réglages, `ui:journal_dir`) ; il est lu au
        prochain lancement de la fenêtre, comme la langue. `ValueError` avec la raison de `profile.journal_dir_refusal`
        quand il ne convient pas (introuvable, ou il contiendrait le dossier des données d'Emerit)."""
        chosen = Path(folder).expanduser()
        refusal = profile.journal_dir_refusal(chosen, self.settings.data_dir)
        if refusal is not None:
            raise ValueError(refusal)
        self._write("dossier des journaux", lambda conn: repo.set_meta(conn, profile.JOURNAL_DIR_META_KEY, str(chosen)))
        self.journal_choice = str(chosen) if chosen != self.settings.journal_dir else None
        self._emit("health", {"journal_choice": self.journal_choice})
        return chosen

    def _status_cached(self, conn: sqlite3.Connection, now: datetime) -> dict[str, Any]:
        """Résumé de la base, coûteux à l'échelle de la Bulle : recalculé au plus toutes les 30 secondes."""
        cached = self._status_cache
        if cached is not None and (now - cached[0]).total_seconds() < STATUS_CACHE_SECONDS:
            return cached[1]
        status = views.status_view(conn)
        self._status_cache = (now, status)
        return status

    def candidates(self) -> dict[str, Any]:
        conn = self._read()
        try:
            return views.candidates_view(conn)
        finally:
            conn.close()

    def resolve(self, name: str) -> tuple[int, str] | None:
        conn = self._read()
        try:
            return views.resolve_local(conn, name)
        finally:
            conn.close()

    def journal_status(self) -> dict[str, Any]:
        """Les journaux du jeu sont-ils lus ? `reading`, et sinon `why` : « other » (un autre Emerit collecte déjà),
        « missing » (dossier des journaux introuvable, `path`) ou « off » (lecture coupée au lancement). L'écran Ici le
        dit quand il n'a aucune position à suivre."""
        path = str(self.settings.journal_dir)
        if self.enable_journal:
            return {"reading": True, "why": None, "path": path}
        if self.other_collector is not None:
            why = "other"
        elif not self.settings.journal_dir.is_dir():
            why = "missing"
        else:
            why = "off"
        return {"reading": False, "why": why, "path": path}

    def guide(
        self,
        address: int | None = None,
        name: str | None = None,
        *,
        allow_enrichment: bool = True,
        prose: rank_prose.RankProseContext | None = None,
        include_rare_plan: bool = True,
        include_activity_history: bool = True,
        document_lang: Lang | None = None,
        document_terms_code: str | None = None,
        remote_purchase_guard: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Fiche du système demandé, ou du système courant du joueur ; None si aucun n'est connu.

        La fiche suit ce que tu évalues (puissance, activités, méthodes de minage, soute, pad de ton vaisseau) ; aucun
        filtre de l'écran Destinations n'y entre : le filtre « pad » masque des lignes de la table, il ne retire plus
        d'acheteurs de la fiche (un filtre d'affichage ne change jamais un calcul).

        ``allow_enrichment=False`` only reads local evidence; existing collection jobs are left untouched.
        Explicit document context translates its bounded system fact; prose alone keeps canonical documents.
        """
        context = prose or self.ranking_prose()
        need_selected_ship = include_activity_history or remote_purchase_guard is not None
        settled = need_selected_ship and (self.writer is None or self.writer.barrier(5.0))
        moment = self.clock()
        if address is None:
            state = self.live.snapshot(moment)
            address = state.get("system_address")
            name = state.get("star_system")
            if address is None:
                return None
        live = self.with_rig_recovery(self.live.snapshot(moment))
        selection_stamp = self.estimate_ship_stamp
        live["estimate_ship_stamp"] = selection_stamp
        here = live.get("system_address") == int(address)
        visit = navigation_trace.guide_visit(int(address))
        navigation_trace.check_guide(visit)
        self._roles_for_worker()
        role_settings = self.settings
        role_source = self._role_retry_context()
        with self._guide_readers.open(
            self.settings.db_path, self._read, preview=document_lang is not None and not include_activity_history
        ) as conn:
            effort_before = _effort_read_token(conn)
            with _guide_read_scope(conn, visit), self._fleet_history.using(conn), repo.fleet_read_snapshot(conn):
                roles, legacy, role_stamp, _version = self._worker_role_inputs(conn)
                worker_settings = self._role_worker_settings(roles, legacy)
                selection = market_selection.load(conn)
                # Mining estimates use the admitted activity roles above. The
                # separate personal effort reference needs committed journals.
                ships = (
                    fleet.load(conn, self.rules, now=moment, selection=selection_stamp[0]) if need_selected_ship else {}
                )
            selected = ships.get("selected") or {}
            if selected and not settled:
                selected.update(
                    status="unknown",
                    reasons=["journal_commit_pending"],
                    payload=None,
                    capacity=None,
                    admissible_loadout_ids=(),
                    is_current=False,
                )
            observed = self.activity_snapshot() if settled else None
            capacity = selected.get("capacity")
            if (
                observed is not None
                and selected.get("is_current") is True
                and observed.cargo_current
                and observed.context.ship_id == (selected.get("payload") or {}).get("ShipID")
                and observed.context.configuration_at is not None
                and selected.get("at") is not None
                and observed.context.configuration_at == parse_timestamp(selected["at"])
                and type(capacity) is int
                and type(observed.cargo.count) is int
                and 0 <= observed.cargo.count <= capacity
            ):
                selected.update(
                    cargo_qualified=True,
                    cargo_count=observed.cargo.count,
                    free_capacity=capacity - observed.cargo.count,
                    required_pad=self.settings.required_pad,
                )
            with (
                _guide_read_scope(conn, visit),
                self._fleet_history.using(conn),
                self._mining_history.using(conn),
                self._journey_history.using(conn),
                self._combat_profiles.using(),
            ):
                data = views.guide_view(
                    conn,
                    worker_settings,
                    self.rules,
                    int(address),
                    name,
                    moment,
                    methods=None if roles.document.status != "absent" else legacy[0],
                    hold=live.get("hold") if here else None,
                    mined_here=live.get("mined_here") if here else None,
                    reference=self.reference_system,
                    selection=selection,
                    prose=context,
                    rules_source=self._rules_source,
                    role_snapshot=roles,
                    local_context={"power": self.power, "current": live, "fleet": ships},
                    **({"include_rare_plan": False} if not include_rare_plan else {}),
                    **({"include_activity_history": False} if not include_activity_history else {}),
                    **({"remote_purchase_guard": remote_purchase_guard} if remote_purchase_guard is not None else {}),
                    **(
                        {"document_lang": document_lang, "document_terms_code": document_terms_code}
                        if document_lang is not None
                        else {}
                    ),
                )
            # guide_view has returned through its finally/RELEASE. A token read
            # inside that snapshot could still hide an intervening WAL commit.
            effort_after = _effort_read_token(conn)
            effort_reasons = []
            if effort_before is None or effort_after is None:
                effort_reasons.append("effort_capture_unknown")
            elif effort_before != effort_after:
                effort_reasons.append("effort_source_changed")
            if remote_purchase_guard is not None and effort_reasons:
                for guard in (data.get("remote_purchase_guard") or {}).values():
                    guard["status"] = "unknown"
            data["local_activities"], data["local_activity_evaluations"] = ship_activity_estimates.with_selected_effort(
                data.get("local_activities") or [],
                data.get("local_activity_evaluations") or [],
                ships,
                system_address=int(address),
                power=self.power,
                capture={
                    "complete": not effort_reasons,
                    "reason_codes": effort_reasons,
                    "before": effort_before,
                    "after": effort_after,
                },
            )
            data["fleet"] = ships
            data["ship_role_context_stamp"] = role_stamp
            with navigation_trace.phase("fleet_validation"):
                self._admit_sheet_roles(role_settings, role_source, role_stamp, visit=visit)
            if selection_stamp != self.estimate_ship_stamp:
                raise candidate_engine.CandidateSelectionChanged("Ship selection changed during local evaluation")
            # la sorte de cible du système (★ d'escadron, ☆ perso), pour « Cible ▾ » de l'écran Ici
            data["target"] = repo.target_systems(conn).get(int(address))
            if market_selection.load(conn).stamp != selection.stamp:
                raise candidate_engine.CandidateSelectionChanged(
                    "Market selection changed during the system calculation"
                )
        navigation_trace.check_guide(visit)
        data["live"] = live if here else None
        candidate = data.get("candidate") or {}
        evidence = candidate.get("evidence") or {}
        # la fiche ouverte demande sa collecte quand un point qu'Emerit comble seul la tient (stations, prix, classe
        # d'anneau, corps posables, état Powerplay) : l'écran Ici ne la promet que si elle est vraiment demandée
        if allow_enrichment and (
            sheet.surface_bodies_missing(evidence.get("stations") or [])
            or evidence.get("needs_enrichment")
            or present.automatic_points(candidate)
        ):
            self.request_enrichment(int(address), name)
        return data

    @property
    def rare_plan_source(self) -> str:
        """Return the window's requested source without reading persisted choices."""
        with self._rare_source_lock:
            return self._rare_plan_source

    def select_rare_plan_source(self, mode: str) -> None:
        """Select an optional future configuration in RAM; never change the ship."""
        if mode not in ("session", "role"):
            raise ValueError("Invalid rare-plan source")
        with self._rare_source_lock:
            if mode == self._rare_plan_source:
                return
            self._rare_plan_source = mode
            self._rare_plan_source_revision += 1
        self._emit("rare_plan_source", {"source_mode": mode})

    def _rare_context_capture(self) -> tuple[tuple[Any, ...], tuple[Any, ...] | None, str]:
        """Keep admission epochs separate from equivalent reusable content."""
        with self._rare_source_lock:
            mode, epoch, source_generation = (
                self._rare_plan_source,
                self._rare_plan_source_revision,
                self._rare_source_revision,
            )
            eddn_guard = (self._rare_eddn_epoch, self._rare_eddn_pending, self._rare_eddn_failed)
            eddn_unavailable = self._rare_eddn_pending != 0 or self._rare_eddn_failed
            personal_unavailable = (
                self._rare_personal_pending != 0
                or self._rare_personal_needs_derive
                or self._rare_personal_failed
                or bool(self._rare_personal_failed_batches)
            )
        with self._role_lock:
            database_generation = self._role_database_revision
            if mode == "role":
                pending = self._role_received_revision != self._role_input_revision or self._role_snapshot is None
                role_key = None if pending else rare_role_context.from_snapshot(self._role_snapshot).semantic_key
                semantic = (
                    ("role", role_key, self.power, id(self.rules), database_generation, source_generation)
                    if role_key is not None and not eddn_unavailable
                    else None
                )
                stamp = (
                    None,
                    self.power,
                    None,
                    id(self.rules),
                    database_generation,
                    None,
                    source_generation,
                    (mode, epoch),
                    (self._role_input_revision, self._role_received_revision),
                    semantic,
                    eddn_guard,
                )
                return stamp, semantic, mode
        observed = self.activity_snapshot()
        configuration = observed.context.configuration
        native = (
            observed.context.ship,
            observed.context.ship_id,
            (configuration.scope, configuration.identity, configuration.order) if configuration is not None else None,
            iso_utc(observed.context.configuration_at) if observed.context.configuration_at is not None else None,
            observed.context.active,
            observed.cargo_current,
            observed.cargo.count,
            observed.cargo.contents,
            iso_utc(observed.cargo.at) if observed.cargo.at is not None else None,
        )
        values = (
            self.estimate_ship_stamp,
            self.power,
            self.settings.required_pad,
            id(self.rules),
            database_generation,
            native,
            source_generation,
        )
        semantic = None if eddn_unavailable or personal_unavailable else (mode, *values)
        return (*values, (mode, epoch), eddn_guard), semantic, mode

    @property
    def rare_circuit_context_stamp(self) -> tuple[Any, ...]:
        """Capture opaque admission inputs in RAM, without a clock or I/O."""
        return self._rare_context_capture()[0]

    @property
    def rare_circuit_semantic_key(self) -> tuple[Any, ...] | None:
        """Return reusable content identity, or no key while the role is pending."""
        return self._rare_context_capture()[1]

    def rare_circuit_plan(
        self,
        address: int | None,
        *,
        request: tuple[Any, ...],
        context_stamp: tuple[Any, ...],
        history_seed: Any = None,
        history_revision: int | None = None,
        expected_database_identity: tuple[int, int] | None = None,
        cancelled: Callable[[], bool] | None = None,
        nearby: NearbyReference | None = None,
        include_remote: bool = False,
        chosen_departure: str | None = None,
    ) -> dict[str, Any]:
        """Read either source through one coherent local market/circuit owner."""
        from emerit import rare_circuits, rare_ship_plan
        from emerit.powerplay import activity_for, stored_powers

        if type(request) is not tuple:
            raise ValueError("Invalid rare-loop request")
        if type(include_remote) is not bool:
            raise ValueError("Invalid remote rare-loop option")
        if chosen_departure is None:
            if type(address) is not int or address <= 0:
                raise ValueError("Invalid rare-loop request")
        elif (
            type(chosen_departure) is not str
            or not chosen_departure.strip()
            or len(chosen_departure.strip()) > 256
            or address is not None
            or not include_remote
            or nearby is not None
            or history_seed is not None
        ):
            raise ValueError("Invalid chosen departure")
        if nearby is not None and (not isinstance(nearby, NearbyReference) or history_seed is not None):
            raise ValueError("Invalid nearby reference for rare-loop request")
        if history_seed is not None and (
            not isinstance(history_seed, rare_circuits.HistoryRouteSeed | rare_circuits.HistoryTwoOriginRouteSeed)
            or type(history_revision) is not int
            or history_revision <= 0
        ):
            raise ValueError("Invalid historical route request")
        if context_stamp != self.rare_circuit_context_stamp:
            raise candidate_engine.CandidateSelectionChanged("Rare-loop session inputs changed before reading")
        captured_stamp, semantic_key, source_mode = self._rare_context_capture()
        if captured_stamp != context_stamp or semantic_key is None:
            raise candidate_engine.CandidateSelectionChanged("Rare-loop inputs are pending or changed")

        def checkpoint() -> None:
            if self.stop_event.is_set() or (cancelled is not None and cancelled()):
                raise RareReadCancelled("Rare-loop read cancelled")
            if context_stamp != self.rare_circuit_context_stamp:
                raise candidate_engine.CandidateSelectionChanged("Rare-loop inputs changed during reading")

        checkpoint()
        if self.writer is not None and not self.writer.barrier(5.0):
            raise candidate_engine.CandidateSelectionChanged("Rare-loop journal commit is pending")
        checkpoint()
        rules, moment = self.rules, self.clock()
        observed = self.activity_snapshot()
        source = self.settings.db_path.stat()
        identity = source.st_dev, source.st_ino
        if expected_database_identity is not None and identity != expected_database_identity:
            raise candidate_engine.CandidateSelectionChanged("Rare-loop source changed before reading")
        nearby_admission = None
        nearby_hint = None
        if nearby is not None:
            path = os.path.normcase(os.path.abspath(self.settings.db_path))
            source_key = (hashlib.sha256(path.encode("utf-8")).hexdigest(), *identity, context_stamp[4])
            if nearby.center_address != address:
                nearby_admission = "center_mismatch"
            elif nearby.source != source_key:
                nearby_admission = "source_mismatch"
            elif nearby.hint is None:
                nearby_admission = "empty"
            elif not isinstance(nearby.hint, NearbyHint):
                nearby_admission = "invalid_hint"
            elif nearby.hint.center_address != address:
                nearby_admission = "center_mismatch"
            elif nearby.hint.source != source_key:
                nearby_admission = "source_mismatch"
            else:
                nearby_admission = "compatible"
                nearby_hint = nearby.hint
        shared_witnesses = rare_identity.Witnesses() if include_remote and history_seed is None else None
        dependencies = rare_eddn_watch.DependencyRecorder()
        if address is not None:
            dependencies.target_system(address)
        if nearby_hint is not None:
            if type(nearby_hint.candidates) is not tuple or len(nearby_hint.candidates) > 256:
                dependencies.incomplete()
            else:
                for hint_item in nearby_hint.candidates:
                    if type(hint_item) is not OriginHint:
                        dependencies.incomplete()
                    else:
                        dependencies.market(hint_item.market_id)
                        dependencies.system(hint_item.expected_system_address)
        if history_seed is not None:
            if isinstance(history_seed, rare_circuits.HistoryTwoOriginRouteSeed):
                history_ports = (*history_seed.origin_keys, history_seed.sale_key)
            else:
                history_ports = (history_seed.origin_key, history_seed.sale_key)
            for system_id, market_id in history_ports:
                dependencies.system(system_id)
                dependencies.market(market_id)
        checkpoint()
        conn = self._read()
        try:
            checkpoint()
            version = conn.execute("PRAGMA data_version").fetchone()[0]
            conn.execute("SAVEPOINT rare_circuit_inputs")
            try:
                chosen_name = None
                chosen_coordinates = None
                buyer_name_unique = None
                if chosen_departure is not None:
                    center, chosen_coordinates = rare_nearby._resolve_center(
                        conn, chosen_departure, checkpoint=checkpoint
                    )
                    address, chosen_name = center["system_address"], center["name"]
                    dependencies.target_system(address)
                selection = market_selection.load(conn)
                checkpoint()
                role_context = None
                if source_mode == "role":
                    roles = ship_role_reader.load(
                        conn, self._role_initial_settings, rules, moment, rare_goods_only=True
                    )
                    checkpoint()
                    role_context = rare_role_context.from_snapshot(roles)
                    if role_context.semantic_key != semantic_key[1]:
                        checkpoint()
                        self._role_inputs_changed(N_("source du calcul modifiée"))
                        raise candidate_engine.CandidateSelectionChanged("Committed rare role differs from receipt")
                    ships, selected = None, {}
                else:
                    ships = fleet.load(conn, rules, now=moment, selection=context_stamp[0][0])
                    selected = ships.get("selected") or {}
                checkpoint()
                capacity = selected.get("capacity")
                if (
                    selected.get("status") == "received"
                    and selected.get("is_current") is True
                    and observed.cargo_current
                    and observed.context.ship_id == (selected.get("payload") or {}).get("ShipID")
                    and observed.context.configuration_at is not None
                    and selected.get("at") is not None
                    and observed.context.configuration_at == parse_timestamp(selected["at"])
                    and type(capacity) is int
                    and type(observed.cargo.count) is int
                    and 0 <= observed.cargo.count <= capacity
                ):
                    selected.update(
                        cargo_qualified=True,
                        cargo_count=observed.cargo.count,
                        cargo_at=iso_utc(observed.cargo.at) if observed.cargo.at is not None else None,
                        free_capacity=capacity - observed.cargo.count,
                        required_pad=self.settings.required_pad,
                    )
                system = conn.execute("SELECT * FROM systems WHERE system_address=?", (address,)).fetchone()
                system = dict(system) if system is not None else {}
                candidate = {
                    "controlling_power": system.get("controlling_power"),
                    "powerplay_state": system.get("powerplay_state"),
                    "rare_acquisition_power_present": rare_eligibility.acquisition_presence(
                        system.get("powerplay_state"),
                        self.power,
                        system.get("powers"),
                        system.get("conflict_progress"),
                    ),
                    "pp_activity": activity_for(
                        system.get("controlling_power"),
                        system.get("powerplay_state"),
                        self.power,
                        rules.hostile_states,
                        stored_powers(system.get("powers"), system.get("conflict_progress")),
                    ),
                }
                if role_context is not None and role_context.status != "received":
                    if history_seed is not None:
                        plan = rare_ship_plan.unavailable_history_draft(
                            history_seed,
                            reasons=role_context.reasons,
                            source_kind="role",
                            source_dataset_id=role_context.source_dataset_id,
                        )
                        plan["source_context"] = role_context.packet()
                    else:
                        plan = {
                            "status": "unavailable",
                            "reasons": list(role_context.reasons),
                            "proposals": [],
                            "at": iso_utc(moment),
                            "source_context": role_context.packet(),
                            "merits": None,
                            "merits_per_hour": None,
                        }
                    # A refused automatic role reads no market quotes. A
                    # historical draft remains unsealed until its own reader
                    # can attest the whole set of historical dependencies.
                    if history_seed is None:
                        dependencies.complete()
                else:
                    role_arguments = (
                        {"planning_context": role_context.planning, "source_dataset_id": role_context.source_dataset_id}
                        if role_context is not None
                        else {}
                    )
                    if history_seed is not None:
                        plan = rare_ship_plan.load_history_draft(
                            conn,
                            rules,
                            now=moment,
                            seed=history_seed,
                            selected=selected if source_mode == "session" else None,
                            selection=selection,
                            checkpoint=checkpoint,
                            dependency_recorder=dependencies,
                            **({"strict_sql_errors": True} if cancelled is not None else {}),
                            **role_arguments,
                        )
                    else:
                        plan = rare_ship_plan.load(
                            conn,
                            rules,
                            now=moment,
                            system_address=address,
                            selected=selected if source_mode == "session" else None,
                            candidate=candidate,
                            selection=selection,
                            checkpoint=checkpoint,
                            dependency_recorder=dependencies,
                            **({"strict_sql_errors": True} if cancelled is not None else {}),
                            **({"nearby_hint": nearby_hint} if nearby_hint is not None else {}),
                            **({"shared_witnesses": shared_witnesses} if shared_witnesses is not None else {}),
                            **role_arguments,
                        )
                    if role_context is not None:
                        plan["source_context"] = role_context.packet()
                remote_plan = None
                remote_dependencies = None
                if include_remote and history_seed is None:
                    remote_plan = {
                        "status": "unavailable",
                        "reasons": ["remote_ship_unavailable"],
                        "coverage": {"complete": False},
                        "at": iso_utc(moment),
                        "dated_snapshot": True,
                        "actions_current": False,
                    }
                    remote_selected = selected
                    if (
                        role_context is not None
                        and role_context.status == "received"
                        and (role_context.planning.future_budget is not None)
                    ):
                        remote_selected = {
                            "status": "received",
                            "source_kind": "role",
                            "capacity": role_context.planning.nominal_capacity,
                            "required_pad": role_context.planning.required_pad,
                            "role_identity": role_context.semantic_key,
                            "selection_key": None,
                            "maximum_jump_range": None,
                        }
                    if remote_selected.get("status") == "received":
                        from emerit import rare_remote_search

                        deadline = time.monotonic() + 3.0
                        interrupted = False
                        personal_deadline = None
                        personal_interrupted = False
                        personal_receipt = None

                        class PersonalDeadline(Exception):
                            """A bounded optional personal pass expired before the remote deadline."""

                        class PersonalCleanupError(RuntimeError):
                            """A failed savepoint cleanup cannot safely fall back to a model."""

                        def remote_checkpoint() -> None:
                            checkpoint()
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Remote rare-loop time budget exceeded")

                        def progress() -> int:
                            nonlocal interrupted, personal_interrupted
                            if interrupted or personal_interrupted:
                                return 0
                            if (
                                self.stop_event.is_set()
                                or (cancelled is not None and cancelled())
                                or time.monotonic() >= deadline
                            ):
                                interrupted = True
                                return 1
                            if personal_deadline is not None and time.monotonic() >= personal_deadline:
                                personal_interrupted = True
                                return 1
                            return 0

                        def personal_facts(addresses: tuple[int, ...], rarity_budget: Any) -> dict[str, Any]:
                            nonlocal personal_deadline, personal_interrupted, personal_receipt
                            from emerit import rare_local

                            selected_key = remote_selected.get("selection_key")
                            if (
                                not isinstance(selected_key, tuple | list)
                                or len(selected_key) != 4
                                or not isinstance(selected_key[1], str)
                                or len(selected_key[1]) != 64
                            ):
                                return {
                                    "facts_by_system": {},
                                    "coverage": {
                                        "complete": False,
                                        "requested": len(addresses),
                                        "examined": 0,
                                        "reasons": ["personal_identity_unavailable"],
                                    },
                                }
                            personal_deadline = min(time.monotonic() + 1.0, deadline - 0.5)
                            personal_interrupted = False

                            def personal_checkpoint() -> None:
                                remote_checkpoint()
                                if personal_deadline is not None and time.monotonic() >= personal_deadline:
                                    raise PersonalDeadline()

                            def personal_cleanup(release: Callable[[], None]) -> None:
                                try:
                                    conn.set_progress_handler(None, 0)
                                    try:
                                        release()
                                    finally:
                                        conn.set_progress_handler(progress, 1000)
                                except Exception as exc:
                                    raise PersonalCleanupError("Personal read cleanup failed") from exc

                            try:
                                personal_checkpoint()
                                with self._rare_source_lock:
                                    personal_revision = self._rare_personal_revision
                                fingerprint = trials.fingerprint(conn, self.settings, rules)
                                if repo.get_meta(conn, trials.META_KEY) != fingerprint:
                                    personal_checkpoint()
                                    return {
                                        "facts_by_system": {},
                                        "coverage": {
                                            "complete": False,
                                            "requested": len(addresses),
                                            "examined": 0,
                                            "reasons": ["personal_derivation_pending"],
                                        },
                                    }
                                personal_checkpoint()
                                received = rare_local.load_many(
                                    conn,
                                    rules,
                                    now=moment,
                                    power=self.power,
                                    system_addresses=addresses,
                                    checkpoint=personal_checkpoint,
                                    rarity_budget=rarity_budget,
                                    cleanup=personal_cleanup,
                                )
                                personal_checkpoint()
                                with self._rare_source_lock:
                                    stable_personal = (
                                        personal_revision == self._rare_personal_revision
                                        and not self._rare_personal_pending
                                        and not self._rare_personal_needs_derive
                                        and not self._rare_personal_failed
                                        and not self._rare_personal_failed_batches
                                    )
                                if not stable_personal:
                                    raise candidate_engine.CandidateSelectionChanged("Personal journal source changed")
                                personal_receipt = {
                                    "version": "rare_personal_1",
                                    "database_identity": identity,
                                    "database_generation": context_stamp[4],
                                    "source_revision": context_stamp[6],
                                    "personal_revision": personal_revision,
                                    "fingerprint": fingerprint,
                                    "power": self.power,
                                    "ship_key": tuple(selected_key),
                                    "observed_at": iso_utc(moment),
                                }
                                return received
                            except (PersonalDeadline, sqlite3.Error):
                                remote_checkpoint()
                                return {
                                    "facts_by_system": {},
                                    "coverage": {
                                        "complete": False,
                                        "requested": len(addresses),
                                        "examined": 0,
                                        "reasons": [
                                            "personal_deadline"
                                            if personal_interrupted or time.monotonic() >= personal_deadline
                                            else "personal_read_failed"
                                        ],
                                    },
                                }
                            finally:
                                personal_deadline = None
                                personal_interrupted = False

                        conn.set_progress_handler(progress, 1000)
                        try:
                            try:
                                remote_received = rare_remote_search.read(
                                    conn,
                                    rules,
                                    now=moment,
                                    power=self.power,
                                    departure_address=address,
                                    selected=remote_selected,
                                    selection=selection,
                                    checkpoint=remote_checkpoint,
                                    **(
                                        {"shared_witnesses": shared_witnesses}
                                        if shared_witnesses is not None and shared_witnesses.scan_limits is not None
                                        else {}
                                    ),
                                    **({"role_context": role_context} if role_context is not None else {}),
                                    **({"facts_for_bs": personal_facts} if role_context is None else {}),
                                    **({"hypothetical_departure": True} if chosen_departure is not None else {}),
                                )
                                remote_checkpoint()
                                if not isinstance(remote_received, dict):
                                    raise TypeError("Invalid remote rare-loop result")
                                if role_context is not None and (
                                    remote_received.get("source_kind") != "role"
                                    or remote_received.get("role_identity") != semantic_key[1]
                                    or remote_received.get("ship_key") is not None
                                ):
                                    raise candidate_engine.CandidateSelectionChanged("Remote role identity changed")
                                remote_dependencies = _remote_display_dependencies(remote_received, address)
                                if personal_receipt is not None and (
                                    (remote_received.get("best") or {}).get("personal_sale_proof") is not None
                                ):
                                    remote_received["personal_receipt"] = personal_receipt
                                remote_plan = remote_received
                                remote_plan.update(at=iso_utc(moment), dated_snapshot=True, actions_current=False)
                            except candidate_engine.CandidateSelectionChanged:
                                raise
                            except Exception as exc:  # noqa: BLE001 - preserve the independent native plan
                                checkpoint()
                                timed_out = isinstance(exc, TimeoutError) or (
                                    interrupted and time.monotonic() >= deadline
                                )
                                remote_plan["reasons"] = ["remote_deadline" if timed_out else "remote_read_failed"]
                        finally:
                            conn.set_progress_handler(None, 0)
                if chosen_departure is not None and isinstance(remote_plan, Mapping):
                    best = remote_plan.get("best")
                    circuit = best.get("circuit") if isinstance(best, Mapping) else None
                    base = circuit.get("base") if isinstance(circuit, Mapping) else None
                    name = base.get("system_name") if isinstance(base, Mapping) else None
                    buyer_address = base.get("system_address") if isinstance(base, Mapping) else None
                    if (
                        type(name) is str
                        and name.strip()
                        and len(name.strip()) <= 256
                        and type(buyer_address) is int
                        and buyer_address > 0
                    ):
                        try:
                            buyer, _buyer_coordinates = rare_nearby._resolve_center(conn, name, checkpoint=checkpoint)
                        except rare_nearby.SearchFailure:
                            buyer_name_unique = False
                        else:
                            buyer_name_unique = buyer["system_address"] == buyer_address and buyer["name"] == name
                if nearby is not None and isinstance(nearby.hint, NearbyHint) and "nearby_extension" not in plan:
                    hint = nearby.hint
                    plan["nearby_extension"] = {
                        "status": "skipped",
                        "reason": nearby_admission if nearby_admission != "compatible" else "plan_unavailable",
                        "center_address": hint.center_address,
                        "center_name": hint.center_name,
                        "radius": hint.radius,
                        "searched_at": hint.searched_at,
                        "search_reasons": hint.reasons,
                        "markets_seen": hint.markets_seen,
                        "markets_inspected": hint.markets_inspected,
                        "candidate_pairs": hint.candidate_pairs,
                        "candidate": None,
                        "rarity_usage": {},
                    }
                checkpoint()
                self._rare_register_dependencies(dependencies, address)
                if remote_dependencies is not None:
                    self._rare_register_dependencies(remote_dependencies, address)
            finally:
                conn.execute("RELEASE rare_circuit_inputs")
            checkpoint()
            version_changed = conn.execute("PRAGMA data_version").fetchone()[0] != version
        finally:
            conn.close()
        after = self.settings.db_path.stat()
        if (
            (after.st_dev, after.st_ino) != identity
            or (expected_database_identity is not None and (after.st_dev, after.st_ino) != expected_database_identity)
            or self.stop_event.is_set()
            or context_stamp != self.rare_circuit_context_stamp
        ):
            raise candidate_engine.CandidateSelectionChanged("Rare-loop source changed before admission")
        if version_changed:
            checkpoint()
            raise RareReadVersionChanged(identity)
        checkpoint()
        result = {
            "address": address,
            "request": request,
            "context_stamp": context_stamp,
            "computed_at": iso_utc(moment),
            "plan": plan,
            "fleet": ships,
            "market_selection_stamp": selection.stamp,
            "database_identity": identity,
            "database_generation": context_stamp[4],
            "semantic_key": semantic_key,
            "source_mode": source_mode,
        }
        if include_remote and history_seed is None:
            result["remote_plan"] = remote_plan
        if chosen_departure is not None:
            result["chosen_departure"] = chosen_name
            result["chosen_departure_coordinates"] = chosen_coordinates
            result["buyer_name_unique"] = buyer_name_unique
        if history_seed is not None:
            result.pop("plan")
            result.update(history_draft=plan, history_revision=history_revision)
        if nearby is not None:
            result.update(
                nearby_epoch=nearby.epoch,
                nearby_content_key=nearby.content_key,
                nearby_admission=nearby_admission,
            )
        return result

    @property
    def advice_fleet_context_stamp(self) -> tuple[Any, ...]:
        """Capture the native advice inventory independently of all activity roles."""
        with self._role_lock:
            database_generation = self._role_database_revision
        return self.estimate_ship_stamp, database_generation, id(self.rules)

    def advice_fleet(
        self,
        *,
        request: tuple[Any, ...],
        context_stamp: tuple[Any, ...],
    ) -> dict[str, Any]:
        """Receive one canonical native inventory without guide or market inputs."""
        if type(request) is not tuple:
            raise ValueError("Invalid advice-fleet request")
        if context_stamp != self.advice_fleet_context_stamp:
            raise candidate_engine.CandidateSelectionChanged("Advice fleet changed before reading")
        if self.writer is not None and not self.writer.barrier(5.0):
            raise AdviceFleetReadInvalidated("Advice-fleet journal commit is pending")
        if context_stamp != self.advice_fleet_context_stamp:
            raise candidate_engine.CandidateSelectionChanged("Advice fleet changed while waiting for journals")
        rules, moment = self.rules, self.clock()
        source = self.settings.db_path.stat()
        identity = source.st_dev, source.st_ino
        cache_key = context_stamp, identity
        with self._estimate_ship_lock:
            cached = self._advice_fleet_cache
            if (
                cached is not None
                and cached[0] == cache_key
                and (self._estimate_ship, self._estimate_ship_revision, self._fleet_revision) == context_stamp[0]
            ):
                return {**copy.deepcopy(cached[1]), "request": request}
        try:
            conn = self._read()
        except sqlite3.OperationalError as exc:
            raise AdviceFleetReadInvalidated("Advice-fleet database is temporarily unavailable") from exc
        try:
            conn.execute("SAVEPOINT advice_fleet_inputs")
            try:
                ships = fleet.load(conn, rules, now=moment, selection=context_stamp[0][0], reference_history=False)
            finally:
                conn.execute("RELEASE advice_fleet_inputs")
        except sqlite3.OperationalError as exc:
            raise AdviceFleetReadInvalidated("Advice-fleet database is temporarily unavailable") from exc
        finally:
            conn.close()
        after = self.settings.db_path.stat()
        if (after.st_dev, after.st_ino) != identity or context_stamp != self.advice_fleet_context_stamp:
            raise candidate_engine.CandidateSelectionChanged("Advice-fleet source changed before admission")
        result = {
            "request": request,
            "context_stamp": context_stamp,
            "computed_at": iso_utc(moment),
            "fleet": ships,
            "database_identity": identity,
            "database_generation": context_stamp[1],
        }
        # This is a dated inventory for a selector, not an activity admission.
        # Its coherent SQLite snapshot survives unrelated market/UI commits.
        # Each activity still rereads and admits its own ship evidence.
        with self._estimate_ship_lock:
            if (self._estimate_ship, self._estimate_ship_revision, self._fleet_revision) != context_stamp[0]:
                raise candidate_engine.CandidateSelectionChanged("Advice fleet changed before caching")
            if ships.get("status") == "received":
                self._advice_fleet_cache = cache_key, copy.deepcopy(result)
        return result

    @property
    def estimate_ship_stamp(self) -> tuple[Any, ...]:
        """Capture the session choice and committed fleet revision without I/O."""
        with self._estimate_ship_lock:
            return self._estimate_ship, self._estimate_ship_revision, self._fleet_revision

    def select_estimate_ship(self, key: tuple[Any, ...] | None) -> None:
        """Choose advice equipment for every sheet; never change the physical ship."""
        if key is not None and (
            type(key) is not tuple
            or len(key) != 4
            or not all(type(key[index]) is str and key[index] for index in (0, 1, 3))
            or type(key[2]) is not int
            or key[2] < 0
        ):
            raise ValueError("Invalid advice ship identity")
        with self._estimate_ship_lock:
            if key == self._estimate_ship:
                return
            self._estimate_ship = key
            self._estimate_ship_revision += 1
        self._emit("estimate_ship", {})

    @staticmethod
    def _membership_receipt(conn: sqlite3.Connection) -> tuple[str, str]:
        keys = (repo.SQUADRON_MEMBERSHIP_AT_META_KEY, repo.SQUADRON_META_KEYS["joined_at"])
        stored = dict(conn.execute("SELECT key,value FROM meta WHERE key IN (?,?)", keys))
        return stored.get(keys[0], ""), stored.get(keys[1], "")

    def _notify_committed_membership(self, rows: Sequence[EventRow]) -> None:
        """Schedule work only for a journal fact which became the current membership."""
        moments = set()
        for row in rows:
            if row.event == "JoinedSquadron" or row.event in SQUADRON_LEFT_EVENTS:
                try:
                    moments.add(datetime.fromisoformat(row.timestamp))
                except (TypeError, ValueError):
                    continue
        with self._squadron_notice_lock, closing(self._read()) as reader:
            receipt = self._membership_receipt(reader)
            if receipt == self._published_membership or not receipt[0]:
                return
            try:
                latest = parse_timestamp(receipt[0])
            except ValueError:
                return
            if latest not in moments or repo.get_meta(reader, repo.SQUADRON_ABSENT_META_KEY):
                return
            self._published_membership = receipt
            self._local_inputs_revision = uuid4().hex
            self._advance_ranking_inputs()
        self._request_safely("candidates", "escadron", timedelta(seconds=2))
        self._emit("squadron", {"membership": True})

    def _on_fleet_committed(self, rows: Sequence[EventRow]) -> None:
        """Invalidate advice only after the writer has received a durable fleet lot."""
        self._cache_rows_committed(rows)
        events = {row.event for row in rows}
        if "JoinedSquadron" in events or events & SQUADRON_LEFT_EVENTS:
            self._notify_committed_membership(rows)
        commander_changed = bool(events & {"LoadGame", "NewCommander", "ClearSavedGame"})
        bgs = commander_changed or bool(events & _RECAP_BGS_EVENTS)
        merits = commander_changed or bool(events & _RECAP_MERIT_EVENTS)
        if bgs or merits:
            self.forget_recap(commander_changed=commander_changed)
            self._emit(
                "recap_committed",
                {
                    "generation": self.recap_generation(),
                    "missions": "MissionCompleted" in events,
                    "bgs": bgs,
                    "merits": merits,
                },
            )
        if any(row.event in {"Powerplay", "PowerplayMerits"} for row in rows):
            with self._merits_lock:
                self._merits_revision += 1
                revision = self._merits_revision
            self._emit("merits_committed", {"revision": revision})
        if any(
            row.event in fleet.FLEET_EVENTS or row.event in {"LaunchSRV", "DockSRV", "SRVDestroyed"} for row in rows
        ):
            self._role_inputs_changed("journaux", journal=True)
        if not any(row.event in fleet.FLEET_EVENTS for row in rows):
            return
        with self._estimate_ship_lock:
            self._fleet_revision += 1
        self._emit("estimate_ship", {})

    def collection_state(self, address: int | None) -> dict[str, Any]:
        """Ce que la collecte fera pour ce système, pour l'écran Ici (`present.collect_way`) : `enrich` vaut « off »
        (hors ligne, enrichissement coupé ou tâches arrêtées), « queued » (relecture Spansh demandée ou en cours :
        ce qui manque viendra seul), « done » (relu pendant la session : ce qui manque encore n'y est pas) ou « none »
        (rien de demandé)."""
        if (
            self.settings.offline_mode
            or self.settings.enrich_per_run <= 0
            or not self.settings.jobs_enabled
            or address is None
        ):
            return {"enrich": "off"}
        with self._enrich_lock:
            self._sync_enrichment_profile()
            waiting = {queued for queued, _name in self._enrich_first}
            if int(address) in waiting or int(address) in self._enrich_running:
                return {"enrich": "queued"}
            if int(address) in self._enrich_done:
                return {"enrich": "done"}
        return {"enrich": "none"}

    def table_row(
        self, address: int | None, *, prose: rank_prose.RankProseContext | None = None
    ) -> dict[str, Any] | None:
        """Ce que la dernière table des Destinations dit de ce système : statut, rendement, confiance, et l'heure de la
        table ; None s'il n'y figure pas. L'écran Ici le compare à son évaluation d'à l'instant."""
        if address is None:
            return None
        acquired = self._ranking_acquire("current_comparison", prose=prose)
        if acquired is None:
            return None
        stack, current, decision, epoch, publication = acquired
        try:
            if decision.state != "current":
                return None
            conn = current.reader.connection
            row = conn.execute(
                "SELECT c.status, json_extract(c.evidence, '$.merits_per_hour_est'),"
                " json_extract(c.evidence, '$.score_confidence'), r.generated_at, r.parameters FROM candidates c"
                " JOIN candidate_runs r ON r.run_id = c.run_id"
                " WHERE c.run_id = (SELECT MAX(run_id) FROM candidate_runs) AND c.system_address = ? LIMIT 1",
                (int(address),),
            ).fetchone()
            stamp = market_selection.load(conn).stamp
            if self._ranking_finish(current, epoch, publication, "current_comparison").state != "current":
                return None
        finally:
            stack.close()
        if row is None:
            return None
        try:
            parameters = json.loads(row[4]) if isinstance(row[4], str) else row[4]
        except (ValueError, TypeError):
            parameters = None
        return {
            "status": row[0],
            "merits_per_hour_est": row[1],
            "score_confidence": row[2],
            "generated_at": row[3],
            "market_selection_pending": self._selection_pending({"parameters": row[4]}, stamp),
            "ranking_compatibility": rank_prose.run_compatibility(
                parameters, prose or self.ranking_prose(), selection_stamp=stamp, checks_signature=checks.SIGNATURE
            ),
        }

    def fresh_candidate(
        self, address: int, name: str | None = None, *, prose: rank_prose.RankProseContext | None = None
    ) -> dict[str, Any]:
        """Read or reuse a local evaluation only with its own admitted source snapshot."""
        projection = prose or self.ranking_prose()
        stack = ExitStack()
        with self._ranking_read_lock():
            if self.stop_event.is_set():
                raise candidate_engine.CandidateSelectionChanged("Local evaluation source is stopped")
            writer = self._connection()
            if self._ranking_origin is not None and self._ranking_origin.writer is not writer:
                self._ranking_origin.invalidate()
                self._ranking_origin = None
                self._ranking_publication = None
                self._advance_ranking_inputs()
            if self._ranking_origin is None:
                self._ranking_origin = open_origin(writer)
                self._advance_ranking_inputs()
            origin = self._ranking_origin
            try:
                reader = stack.enter_context(origin.open_reader())
            except BaseException:
                stack.close()
                raise
        try:
            conn = reader.connection
            roles, legacy, role_stamp, _version = self._ranking_worker_inputs(conn)
            owner_versions = self._ranking_job_versions()
            roles, legacy = copy.deepcopy((roles, legacy))
            settings = copy.deepcopy(self._role_worker_settings(roles, legacy))
            rules, source_info = self._plain_ranking_rules()
            selection = market_selection.load(conn)
            moment = self.clock()
            method_argument, used_roles, _methods = self._ranking_evaluation_inputs(
                conn, roles, legacy, settings, rules, moment
            )
            reference = self.reference_system
            own_context = self._ranking_context(
                conn, roles, legacy, used_roles, settings, rules, source_info, reference, projection, selection
            )
            marker = conn.execute(
                "SELECT CASE WHEN length(CAST(value AS BLOB)) <= ? THEN value END FROM meta WHERE key=?",
                (candidate_engine.RANKING_MAX_PARAMETERS_BYTES, trials.META_KEY),
            ).fetchone()
            fingerprint = trials.fingerprint(conn, settings, rules)
            if (
                trials.DERIVE_VERSION != ranking_admission.DERIVE_VERSION
                or marker is None
                or marker[0] != fingerprint
                or projection.key != self.ranking_prose().key
            ):
                raise candidate_engine.CandidateSelectionChanged("Local evaluation source is not ready")
            key = (
                origin,
                reader.baseline.source_key,
                fingerprint,
                ranking_admission.input_digest(own_context),
                int(address),
                name,
            )
            now = time.monotonic()
            with self._fresh_lock:
                cached = self._fresh.get(key)
            if cached is not None and now - cached[0] <= FRESH_SECONDS:
                row = cached[1]
            else:
                candidate = candidate_engine.evaluate_one_messages(
                    conn,
                    int(address),
                    name,
                    settings,
                    rules,
                    now=moment,
                    methods=method_argument,
                    role_snapshot=used_roles,
                    reference_system=reference,
                    selection=selection,
                    rules_source=source_info,
                )
                row = candidate_engine.candidate_row(candidate, projection)
                row["evaluation_snapshot_at"] = iso_utc(moment)
            with self._ranking_read_lock():
                # The cache lock can wait while another connection commits. Qualify only after that wait.
                with self._fresh_lock:
                    if (
                        self.stop_event.is_set()
                        or self._job_conn is not writer
                        or self._ranking_origin is not origin
                        or (
                            role_stamp is not None
                            and (self.role_snapshot() is None or role_stamp != self.role_context_stamp())
                        )
                        or not origin.check_writer(writer).same_sources(reader.baseline)
                    ):
                        raise candidate_engine.CandidateSelectionChanged(
                            "Local evaluation source changed during reading"
                        )
                    if role_stamp is None:
                        fresh_roles, fresh_legacy = self._unused_ranking_roles()
                    else:
                        fresh_roles, fresh_legacy, _ = self._read_role_inputs(writer)
                    fresh_settings = self._role_worker_settings(fresh_roles, fresh_legacy)
                    fresh_rules, fresh_source = self._plain_ranking_rules()
                    fresh_projection = self.ranking_prose()
                    _arg, fresh_used, _methods = self._ranking_evaluation_inputs(
                        writer, fresh_roles, fresh_legacy, fresh_settings, fresh_rules, moment
                    )
                    fresh_context = self._ranking_context(
                        writer,
                        fresh_roles,
                        fresh_legacy,
                        fresh_used,
                        fresh_settings,
                        fresh_rules,
                        fresh_source,
                        self.reference_system,
                        fresh_projection,
                        market_selection.load(writer),
                    )
                    if (
                        fresh_context != own_context
                        or frozenset(self.activities) != frozenset(fresh_context["activities"])
                        or self._ranking_job_versions() != owner_versions
                        or not origin.check_writer(writer).same_sources(reader.baseline)
                        or self.stop_event.is_set()
                    ):
                        raise candidate_engine.CandidateSelectionChanged(
                            "Local evaluation context changed during reading"
                        )
                    self._fresh = {k: v for k, v in self._fresh.items() if now - v[0] <= FRESH_SECONDS}
                    self._fresh[key] = (now, row)
            return row
        finally:
            stack.close()

    def _sync_enrichment_profile(self) -> None:
        """Keep the visible sheet queue and its results within the active database, under _enrich_lock."""
        if self._enrich_profile != self.settings.db_path:
            self._enrich_profile = self.settings.db_path
            self._enrich_first.clear()
            self._enrich_asked.clear()
            self._enrich_done.clear()
            self._enrich_running.clear()
            self._last_automatic_enrichment_was_prospect = False

    def request_enrichment(self, address: int, name: str | None = None) -> bool:
        """Enrichit ce système au plus tôt (un dump Spansh), une fois par session : la fiche ouverte y trouve ce qui
        lui manque, comme le corps de ses stations au sol (18/09/2026). Rien hors ligne, ni si l'enrichissement est
        coupé (`enrich_per_run = 0`)."""
        if self.settings.offline_mode or self.settings.enrich_per_run <= 0:
            return False
        with self._enrich_lock:
            self._sync_enrichment_profile()
            if address in self._enrich_asked:
                return False
            self._enrich_asked.add(address)
            self._enrich_first.append((address, name or str(address)))
        try:
            self.scheduler.request("enrich", trigger="fiche", delay=timedelta(seconds=2))
        except KeyError:
            pass  # tâches pas encore déclarées (moteur non démarré) : la file attend le premier enrichissement
        return True

    def trials(
        self,
        address: int | None = None,
        *,
        since: str | None = None,
        limit: int = 30,
        commodity: str | None = None,
        prose: rank_prose.RankProseContext | None = None,
    ) -> dict[str, Any]:
        """Tes sessions de minage, ventes, boucles et prédictions (`views.trials_view`), et de quoi remplir les filtres
        de l'onglet Sessions de minage du Bilan : les systèmes où tu as miné ou vendu, les marchandises vendues."""
        conn = self._read()
        try:
            view = (
                views.trials_view(conn, address, rules=self.rules, since=since, limit=limit, commodity=commodity)
                if prose is None
                else views.trials_view(
                    conn, address, rules=self.rules, since=since, limit=limit, commodity=commodity, prose=prose
                )
            )
            view["systems"] = trials.mined_systems(conn)
            view["commodities"] = trials.sold_commodities(conn)
            return view
        finally:
            conn.close()

    def combat(self, address: int | None = None) -> dict[str, Any]:
        """Read a private, bounded combat snapshot with the engine's injected clock."""
        moment = self.clock()
        conn = self._read()
        try:
            with self._combat_profiles.using():
                return combat.load(conn, self.rules, now=moment, power=self.power, system_address=address)
        finally:
            conn.close()

    def settings_view(self, *, expected_settings: Settings | None = None) -> dict[str, str]:
        """Project one captured Settings object; explicit UI admissions reject drift."""
        settings = self.settings
        if expected_settings is not None and (expected_settings is not settings or self.stop_event.is_set()):
            raise ValueError("Session configuration owner changed or stopped")
        return views.settings_view(settings)

    def database_file_size(self) -> dict[str, Any]:
        """Read only the owned main file's metadata, without opening the database."""
        path = self.settings.db_path
        unavailable = {"path": str(path), "status": "unavailable", "size_bytes": None}
        try:
            source = path.stat()
        except FileNotFoundError:
            return {**unavailable, "status": "missing"}
        except Exception:
            return unavailable
        try:
            mode, size = source.st_mode, source.st_size
            if type(mode) is not int or not stat.S_ISREG(mode) or type(size) is not int or size < 0:
                return unavailable
        except Exception:
            return unavailable
        return {"path": str(path), "status": "received", "size_bytes": size}

    def journal_file_count(self, *, expected_path: str, cancelled: Callable[[], bool]) -> dict[str, Any]:
        """Observe direct regular journal names once, without reading their contents.

        The entry budget is cooperative, not a time limit on filesystem calls.
        Only a closed, completed scan can return a count, and it is not atomic.
        """
        path = self.settings.journal_dir
        actual_path = str(path)
        status = "unavailable"
        count = examined = 0
        scan = None
        interrupted = False

        def should_stop() -> bool:
            nonlocal interrupted
            interrupted = interrupted or (
                type(expected_path) is not str
                or expected_path != actual_path
                or self.stop_event.is_set()
                or cancelled()
                or str(self.settings.journal_dir) != actual_path
            )
            return interrupted

        try:
            if not should_stop():
                try:
                    scan = os.scandir(path)
                except FileNotFoundError:
                    # Only a failure to open the root means that it is missing.
                    status = "missing"
                else:
                    while not should_stop():
                        try:
                            entry = next(scan)
                        except StopIteration:
                            status = "received"
                            break
                        if should_stop():
                            break
                        examined += 1
                        if examined > JOURNAL_FILE_COUNT_ENTRY_LIMIT:
                            # The extra entry proves overflow; never stat it.
                            interrupted = True
                            break
                        if not Path(entry.name).match(JOURNAL_GLOB):
                            continue
                        if should_stop():
                            break
                        source = entry.stat(follow_symlinks=False)
                        if should_stop():
                            break
                        mode = source.st_mode
                        attributes = getattr(source, "st_file_attributes", 0)
                        if type(mode) is not int or mode < 0 or type(attributes) is not int or attributes < 0:
                            break
                        if attributes:
                            reparse_point = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", None)
                            if type(reparse_point) is not int or reparse_point <= 0:
                                break
                            if attributes & reparse_point:
                                continue
                        if stat.S_ISREG(mode):
                            count += 1
        except Exception:
            # Keep private filesystem failures out of the generic view logger.
            status = "unavailable"
        finally:
            try:
                if should_stop():
                    status = "interrupted"
            except Exception:
                status = "unavailable"
            if scan is not None:
                try:
                    scan.close()
                except Exception:
                    status = "unavailable"
            try:
                if should_stop():
                    status = "interrupted"
            except Exception:
                status = "unavailable"
        return {"path": actual_path, "status": status, "count": count if status == "received" else None}

    # --- marchés du système (D234, décision 24 de la refonte) -------------------------------------------------------

    # A ranged price board belongs to one database, set of filters and committed market inputs.
    MARKETS_AROUND_SECONDS = 600.0
    MARKETS_AROUND_KEPT = 24
    _markets_around: dict[tuple[Any, ...], tuple[float, markets_engine.RangeRevision, markets_engine.Around]] | None = (
        None
    )
    _markets_lock = threading.Lock()

    def markets_here(self, address: int, name: str | None = None) -> dict[str, Any]:
        """Read local market facts and the current hold without network access."""
        conn = self._read()
        try:
            facts = self._markets_here_read(conn, address, name)
        finally:
            conn.close()
        return self._markets_here_finish(address, name, facts)

    def _markets_here_read(self, conn: sqlite3.Connection, address: int, name: str | None) -> tuple[Any, ...]:
        """Read local facts in a short snapshot on the caller-owned connection."""
        try:
            conn.execute("SAVEPOINT markets_here_read")
            found, listings, silent = markets_engine.system_markets(conn, int(address), name)
            center = markets_engine.position(conn, int(address))
            means = repo.commodity_means(conn)
            selection = market_selection.load(conn)
            excluded = selection.excluded(int(address))
            selection_facts = selection.facts(conn, int(address))
            now = self.clock()
            estimates = markets_engine.sale_estimates(
                conn,
                int(address),
                listings,
                excluded,
                self.rules,
                means,
                now,
                self.settings.market_max_age_hours,
            )
            local_mining = mining_presence.read(conn, int(address), self.rules, system_name=name)
        except BaseException:
            try:
                try:
                    conn.execute("ROLLBACK TO markets_here_read")
                finally:
                    conn.execute("RELEASE markets_here_read")
            except sqlite3.Error:
                log.warning("Failed to close the local-market read snapshot", exc_info=True)
            raise
        else:
            conn.execute("RELEASE markets_here_read")
        return found, listings, silent, center, means, excluded, selection_facts, local_mining, estimates, now

    def _markets_here_finish(
        self,
        address: int,
        name: str | None,
        facts: tuple[Any, ...],
        *,
        prepared_hold: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        """Attach the hold sampled after the independent local SQL snapshot."""
        found, listings, silent, center, means, excluded, selection_facts, local_mining, estimates, now = facts
        hold = (self.live.snapshot(now).get("hold") or {}) if prepared_hold is None else prepared_hold
        return {
            "address": int(address),
            "name": name,
            "markets": found,
            "listings": listings,
            "sale_estimates": estimates,
            "sale_estimate_exclusions": frozenset(excluded),
            "silent": silent,
            "position": center,
            "means": means,
            "hold": {str(key): int(tons) for key, tons in hold.items() if isinstance(tons, int) and tons > 0},
            "now": iso_utc(now),
            "required_pad": self.settings.required_pad,
            "max_age_hours": self.settings.market_max_age_hours,
            "excluded": excluded,
            "market_selection": selection_facts,
            "local_mining": local_mining,
        }

    @staticmethod
    def _markets_excluded(conn: sqlite3.Connection, address: int) -> frozenset[int]:
        """Les marchés d'un système que tu as écartés de sa facette « Marchés » (D243)."""
        stored = repo.get_meta(conn, f"ui:{markets_engine.EXCLUDED_KEY}")
        return markets_engine.read_excluded(stored).get(int(address), frozenset())

    @staticmethod
    def _market_selection_followup(*steps: tuple[str, Callable[[], None]]) -> None:
        """Attempt every local follow-up, then report the first failure."""
        primary: Exception | None = None
        for name, action in steps:
            try:
                action()
            except Exception as exc:  # noqa: BLE001 - committed state still needs its other notifications
                if primary is None:
                    primary = exc
                else:
                    log.error("Additional market selection follow-up failed: %s", name)
        if primary is not None:
            raise primary

    def set_markets_excluded(self, address: int, market_ids: Iterable[int]) -> _WriteHandle:
        """Commit a scoped market choice and acknowledge its selection revision before local recalculation."""
        chosen = frozenset(int(market_id) for market_id in market_ids)
        key = market_selection.META_KEY
        receipt: dict[str, Any] = {"system_address": int(address), "changed": False, "selection": None}

        def write(conn: sqlite3.Connection) -> None:
            status, _stamp = market_selection.initial_stamp_strict(conn)
            if status not in {"initial", "legacy", "received"}:
                raise ValueError(tr("Choix de marché indisponible."))
            before = market_selection.load(conn)
            stored = markets_engine.read_excluded(repo.get_meta(conn, key))
            if before.excluded(address) != chosen:
                stored[int(address)] = chosen
                repo.set_meta(conn, key, markets_engine.dump_excluded(stored))
                repo.set_meta(conn, market_selection.REVISION_KEY, str(before.revision + 1))
                receipt["changed"] = True
            receipt["selection"] = market_selection.load(conn).facts(conn, int(address))

        def after() -> None:
            steps: list[tuple[str, Callable[[], None]]] = []
            if receipt["changed"]:
                self._local_inputs_revision = uuid4().hex
                self._advance_ranking_inputs()
                with self._fresh_lock:
                    self._fresh.clear()
                    self._strategy_at = None
                    self._strategy_view = None
                self._choices_cache = None
                steps.append(
                    ("schedule", lambda: self._request_safely("candidates", "market selection", timedelta(seconds=2)))
                )
                steps.append(
                    (
                        "ground",
                        lambda: self._emit("ground", {"system_address": int(address), "market_context_only": True}),
                    )
                )
            steps.append(("market selection", lambda: self._emit("market_selection", dict(receipt))))
            self._market_selection_followup(*steps)

        handle = self._write("marchés écartés", write, after)
        handle.selection_receipt = receipt
        return handle

    def request_market_selection_refresh(self, address: int | None = None) -> None:
        """Repair local projections after a committed choice without repeating its write or a network request."""
        conn = self._read()
        try:
            selection = market_selection.load(conn)
            facts = selection.facts(conn, address)
        finally:
            conn.close()
        self._local_inputs_revision = uuid4().hex
        self._advance_ranking_inputs()
        with self._fresh_lock:
            self._fresh.clear()
            self._strategy_at = None
            self._strategy_view = None
        self._choices_cache = None
        self._market_selection_followup(
            (
                "schedule",
                lambda: self._request_safely("candidates", "market selection local repair", timedelta(seconds=2)),
            ),
            (
                "market selection",
                lambda: self._emit(
                    "market_selection", {"system_address": address, "changed": False, "selection": facts}
                ),
            ),
        )

    def markets_around(
        self,
        address: int,
        radius: int,
        *,
        cached: bool = False,
        force: bool = False,
        required_pad_override: str | None | object = _MARKETS_PAD_DEFAULT,
    ) -> markets_engine.Around | None:
        """Return fresh offers for these filters, or only a matching retained result when cached."""
        required_pad = (
            self.settings.required_pad if required_pad_override is _MARKETS_PAD_DEFAULT else required_pad_override
        )
        if required_pad is not None and (not isinstance(required_pad, str) or required_pad not in {"S", "M", "L"}):
            raise ValueError("Invalid market pad")
        max_age_hours = self.settings.market_max_age_hours
        path = self.settings.db_path
        conn = db.connect_readonly(path)
        try:
            # The reader holds the database replacement lease while we identify this file.
            info = path.stat()
            owner = (info.st_dev, info.st_ino) if info.st_ino else object()
            key = (path, owner, int(address), int(radius), required_pad, max_age_hours)
            for attempt in range(2):
                conn.execute("SAVEPOINT ranged_quotes")
                revision = markets_engine.range_revision(conn, int(address), int(radius))
                if revision is None:
                    return None
                started = time.monotonic()
                with self._markets_lock:
                    entry = (self._markets_around or {}).get(key)
                    if (
                        entry
                        and not force
                        and entry[1] == revision
                        and started - entry[0] < self.MARKETS_AROUND_SECONDS
                    ):
                        return entry[2]
                if cached:
                    return None
                found = markets_engine.around(
                    conn,
                    int(address),
                    revision.center,
                    int(radius),
                    now=self.clock(),
                    max_age_hours=max_age_hours,
                    required_pad=required_pad,
                )
                conn.execute("RELEASE ranged_quotes")
                with self._markets_lock:
                    conn.execute("SAVEPOINT recheck_range")
                    current = markets_engine.range_revision(conn, int(address), int(radius))
                    conn.execute("RELEASE recheck_range")
                    if self._markets_around is None:
                        self._markets_around = {}
                    kept = self._markets_around
                    entry = kept.get(key)
                    if (
                        entry
                        and entry[1] == current
                        and time.monotonic() - entry[0] < self.MARKETS_AROUND_SECONDS
                        and (entry[0] > started or current != revision)
                    ):
                        return entry[2]
                    if current == revision:
                        kept[key] = (started, revision, found)
                        if len(kept) > self.MARKETS_AROUND_KEPT:
                            kept.pop(min(kept, key=lambda k: kept[k][0]))
                        break
                if attempt:
                    # A busy source must still leave the player with a dated, coherent board.
                    found = replace(found, prices_changed=True)
        finally:
            conn.close()
        log.info(
            "marchés autour de %s à %s AL : %s systèmes, %s marchés, %s relevés en %.2f s",
            address,
            radius,
            found.systems,
            found.markets,
            found.listings,
            found.seconds,
        )
        return found

    # --- stratégie (décision D150) ----------------------------------------------------------------------------

    def _resolve_faction(self, conn: sqlite3.Connection, typed: str) -> str | None:
        """Resolve against current faction presences. Only failed lookups have a retry delay."""
        missed_at = self._faction_misses.get(typed)
        if missed_at is not None and time.monotonic() - missed_at < FACTION_MISS_SECONDS:
            return None
        resolved = strategy_engine.resolve_faction(conn, typed)
        if resolved is None:
            self._faction_misses[typed] = time.monotonic()
        else:
            self._faction_misses.pop(typed, None)
        return resolved

    def _forget_factions(self) -> None:
        """De nouvelles factions en base (historique, dump) : les noms saisis se résolvent de nouveau."""
        self._faction_misses.clear()

    def _followed_faction(self, conn: sqlite3.Connection) -> tuple[str, str | None]:
        """(nom saisi, nom résolu) de la faction suivie par l'écran Stratégie : la sienne, sinon celle de ton
        escadron."""
        typed = (repo.get_meta(conn, strategy_engine.FACTION_META_KEY) or "").strip()
        if not typed:
            typed = (repo.get_meta(conn, repo.SQUADRON_META_KEYS["faction"]) or "").strip()
        return typed, self._resolve_faction(conn, typed)

    def _auto_settings(self, conn: sqlite3.Connection) -> alerts.Settings:
        """Les réglages des envois Discord, lus avec les fenêtres des règles : une fenêtre gardée hors d'elles (une
        migration, des règles changées) se lit comme celle par défaut, celle qui s'applique ; la carte la montre donc
        telle quelle, et ne la réécrit pas en silence au premier réglage changé."""
        return alerts.read_settings(conn, windows=self.rules.strategy.windows_hours)

    def _discord_scope(self, conn: sqlite3.Connection, config: Mapping[str, Any] | None = None) -> alerts.Scope:
        """Le périmètre des envois Discord (décision 8) : les réglages Discord (`share:auto`) et ton profil, ta
        puissance et ton point de départ ; aucun filtre de l'écran Stratégie."""
        chosen = config if config is not None else self._auto_settings(conn)
        return alerts.discord_scope(
            conn, self.rules, self.settings.power, chosen, departure=self.departure(), resolve=self._resolve_faction
        )

    def discord_scope_info(self) -> dict[str, Any]:
        """Ce que dit la phrase du périmètre Discord (écran Réglages, aperçus, tuile Cycle) : le rayon, le centre et
        son origine, ses coordonnées connues ou non, la fenêtre, les puissances visées, la faction saisie et son nom
        résolu ; avec les réglages BGS que la phrase de sa carte cite et la faction de ton escadron (le texte d'invite
        du champ). Une base absente : ce que vaudraient les réglages par défaut."""
        try:
            conn = self._read()
        except FileNotFoundError:
            return {
                "power": self.settings.power,
                "radius_ly": None,
                "center": self.departure()[0],
                "origin": self.departure()[1],
                "known": False,
                "window_hours": self.rules.strategy.default_window_hours,
                "powers": [],
                "faction_typed": "",
                "faction_name": "",
                "faction": None,
                "pp_controlled_only": alerts.PowerplayAuto().controlled_only,
                "bgs_controlled_only": alerts.BgsAuto().controlled_only,
                "where": alerts.BgsAuto().where,
                "trend_days": alerts.BgsAuto().trend_days,
                "squadron_faction": "",
            }
        try:
            config = self._auto_settings(conn)
            return self._scope_info(conn, config, self._discord_scope(conn, config))
        finally:
            conn.close()

    @staticmethod
    def _scope_info(conn: sqlite3.Connection, config: Mapping[str, Any], scope: alerts.Scope) -> dict[str, Any]:
        bgs = config["bgs"]
        assert isinstance(bgs, alerts.BgsAuto)
        squadron = (repo.get_meta(conn, repo.SQUADRON_META_KEYS["faction"]) or "").strip()
        return {**scope.info(), "where": bgs.where, "trend_days": bgs.trend_days, "squadron_faction": squadron}

    def strategy_prefs(self) -> strategy_engine.Prefs:
        """Ce que regarde l'onglet Stratégie : ta puissance, la faction suivie, tes cibles, ton rayon, ta fenêtre."""
        conn = self._read()
        try:
            return self._strategy_prefs_from(conn)
        finally:
            conn.close()

    def _strategy_prefs_from(self, conn: sqlite3.Connection) -> strategy_engine.Prefs:
        """Receive strategy inputs on the caller's already acquired reader."""
        _typed, faction = self._followed_faction(conn)
        filters = strategy_engine.read_filters(conn, self.rules)
        targets = repo.strategy_targets(conn)
        systems = repo.target_systems(conn)
        reference = candidate_engine._reference_position(conn, self.reference_system)
        return strategy_engine.Prefs(
            power=self.settings.power,
            faction=faction,
            target_powers=frozenset(str(row["target_key"]) for row in targets if row["kind"] == "power"),
            target_systems=frozenset(systems),
            squad_systems=frozenset(address for address, kind in systems.items() if kind == "squad"),
            radius_ly=filters["radius_ly"],
            window_hours=filters["window_hours"],
            reference=reference,
            reference_name=self.reference_system,
        )

    def strategy(self) -> dict[str, Any]:
        """Build the public board and optionally include efforts admitted for this same reader."""
        navigation_trace.check_board()
        with navigation_trace.phase("ranking_admission"):
            acquired = self._ranking_acquire("automatic") if self.ranking_comparison_possible() else None
        if acquired is not None and acquired[2].state == "current":
            stack, current, _decision, epoch, publication = acquired
            conn = current.reader.connection
        else:
            if acquired is not None:
                acquired[0].close()
            stack, current, epoch, publication = None, None, self.ranking_epoch(), None
            conn = self._read()
        try:
            with nullcontext() if current is not None else repo.fleet_read_snapshot(conn):
                prefs = self._strategy_prefs_from(conn)
                typed, _faction = self._followed_faction(conn)
                selection = market_selection.load(conn)
                run = repo.latest_candidate_run(conn)
                physical_id = int(run["run_id"]) if run is not None else None
                admitted_id = current.head.run_id if current is not None else None
                moment = self.clock()
                with navigation_trace.dashboard_work(conn), ExitStack() as observations:
                    with navigation_trace.phase("strategy_observations"):
                        observations.enter_context(
                            strategy_engine.shared_observations(conn, self.rules, prefs, moment, self._strategy_history)
                        )
                        navigation_trace.check_board()
                    with navigation_trace.phase("strategy_independent"):
                        independent = strategy_engine.build(conn, self.rules, prefs, moment, selection=selection)
                        navigation_trace.check_board()
                    view = independent
                    if admitted_id is not None:
                        with navigation_trace.phase("strategy_ranked"):
                            view = strategy_engine.build(
                                conn, self.rules, prefs, moment, selection=selection, admitted_ranking_run=admitted_id
                            )
            if (
                current is not None
                and self._ranking_finish(current, epoch, publication, "automatic").state != "current"
            ):
                view, admitted_id = independent, None
            for result in (independent, view):
                result["candidate_run_id"] = physical_id
                result["ranking_state"] = "current" if result is view and admitted_id is not None else "unavailable"
                result["ranking_epoch"] = epoch
                result["ranking_snapshot_at"] = (
                    current.head_proof.snapshot_at
                    if result is view and admitted_id is not None and current is not None
                    else None
                )
                result["market_selection_pending"] = self._selection_pending(
                    dict(run) if run is not None else None, selection.stamp
                )
                result["faction_typed"] = typed
                result["tracked_powers"] = [str(row["power"]) for row in repo.tracked_powers(conn)]
                result["discord_scope"] = self._discord_scope(conn).info()
            with self._fresh_lock:
                latest = repo.latest_candidate_run(conn)
                latest_id = int(latest["run_id"]) if latest is not None else None
                if market_selection.load(conn).stamp != selection.stamp or latest_id != physical_id:
                    raise candidate_engine.CandidateSelectionChanged("Strategy inputs changed during calculation")
                # Cross-screen reuse keeps the independent facts; a separate
                # caller must receive its own ranking admission for estimates.
                if self.ranking_epoch_matches(epoch):
                    self._strategy_view = independent
                    self._strategy_at = (time.monotonic(), cycle_id(self.clock()))
        finally:
            if stack is not None:
                stack.close()
            else:
                conn.close()
        # The GUI can keep independently computed BGS facts if the ranking
        # projection is later refused; it must not reconstruct that split itself.
        return {**view, "independent": copy.deepcopy(independent)}

    def independent_strategy_view(self, selection_stamp: str | None) -> dict[str, Any] | None:
        """Read the independent strategy projection in RAM, with its captured market selection."""
        if not isinstance(selection_stamp, str) or not self._fresh_lock.acquire(blocking=False):
            return None
        try:
            view = self._strategy_view
            if (
                self.stop_event.is_set()
                or view is None
                or view.get("ranking_state") != "unavailable"
                or view.get("market_selection_stamp") != selection_stamp
                or not self.ranking_epoch_matches(view.get("ranking_epoch"))
            ):
                return None
            return copy.deepcopy(view)
        finally:
            self._fresh_lock.release()

    def _current_strategy_view(self, conn: sqlite3.Connection) -> dict[str, Any] | None:
        """Reuse personal estimates only for the current selection and candidate run."""
        with self._fresh_lock:
            view = self._strategy_view
            run = repo.latest_candidate_run(conn)
            run_id = int(run["run_id"]) if run is not None else None
            if (
                view is None
                or view.get("ranking_state") != "unavailable"
                or view.get("market_selection_stamp") != market_selection.load(conn).stamp
                or view.get("candidate_run_id") != run_id
            ):
                return None
            return view

    def strategy_detail(
        self,
        address: int,
        *,
        lang: Lang | None = None,
        terms_code: str | None = None,
        include_dashboard: bool = False,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any] | None:
        """Read a system's current Powerplay detail, retaining the dashboard's other cards."""
        prefs = self.strategy_prefs()
        conn = self._read()
        try:
            if cancelled is not None:
                if cancelled():
                    return None
                conn.set_progress_handler(cancelled, 10000)
            with repo.fleet_read_snapshot(conn):
                selection = market_selection.load(conn)
                stamp = selection.stamp
                moment = self.clock()
                with ExitStack() as stack:
                    if include_dashboard:
                        with navigation_trace.phase("strategy_observations"):
                            stack.enter_context(
                                strategy_engine.shared_observations(conn, self.rules, prefs, moment, address=address)
                            )
                        with navigation_trace.phase("local_faction_card"):
                            view = strategy_engine.local_card_view(conn, self.rules, prefs, address, moment)
                    else:
                        view = self._current_strategy_view(conn)
                    with navigation_trace.phase("system_strategy"):
                        data = strategy_engine.detail(
                            conn, self.rules, prefs, int(address), moment, view=view, lang=lang, terms_code=terms_code
                        )
            if market_selection.load(conn).stamp != stamp:
                raise candidate_engine.CandidateSelectionChanged("Market selection changed during strategy detail")
            if data is not None:
                data["market_selection_stamp"] = stamp
            return data
        finally:
            conn.close()

    def remote_mining_inputs(self, address: int, cancelled: Callable[[], bool]) -> str | None:
        """Check the viewed mining estimate on a private, cancellable read snapshot."""
        try:
            with closing(self._read()) as conn:
                conn.set_progress_handler(cancelled, 4000)
                with repo.fleet_read_snapshot(conn), navigation_trace.phase("mining_inputs"):
                    return views.remote_mining_inputs(conn, address, self.rules, self.clock(), self.settings)
        except sqlite3.Error:
            return None

    def powerplay_local_snapshot(
        self, address: int, *, lang: Lang, terms_code: str, cancelled: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        """Compose a dated private detail without changing the public strategy readers."""
        ui_lang = units.control_units(lang)
        receipt: dict[str, Any] = {
            "independent": None,
            "independent_state": "error",
            "personal": None,
            "personal_state": "unavailable",
        }
        if cancelled is not None and cancelled():
            return {**receipt, "independent_state": "cancelled"}
        captured_roles: list[Any] = []
        acquired = None
        if self.ranking_comparison_possible():
            try:
                with optional_ranking_read(), navigation_trace.phase("ranking_admission"):
                    acquired = self._ranking_acquire(
                        "automatic", prose=rank_prose.RankProseContext(lang, terms_code), _captured_roles=captured_roles
                    )
            except Exception:  # noqa: BLE001 - keep the independent local facts available
                pass
        if acquired is None:
            try:
                receipt["independent"] = self.strategy_detail(
                    address, lang=ui_lang, terms_code=terms_code, include_dashboard=True, cancelled=cancelled
                )
                receipt["independent_state"] = "ready"
            except Exception:  # noqa: BLE001 - only a bounded status crosses the UI bridge
                receipt["personal_state"] = "error"
            if cancelled is not None and cancelled():
                receipt.update(independent=None, independent_state="cancelled", personal_state="unavailable")
            return receipt
        stack, current, decision, epoch, publication = acquired
        try:
            conn = current.reader.connection
            if cancelled is not None:
                if cancelled():
                    return receipt
                conn.set_progress_handler(cancelled, 10000)
                stack.callback(conn.set_progress_handler, None, 0)
            prefs = self._strategy_prefs_from(conn)
            selection = market_selection.load(conn)
            moment = self.clock()
            if not isinstance(moment, DateTimeValue) or moment.tzinfo is None or moment.utcoffset() is None:
                return receipt
            moment = moment.astimezone(UTC)
            with navigation_trace.phase("strategy_observations"):
                stack.enter_context(
                    strategy_engine.shared_observations(conn, self.rules, prefs, moment, address=address)
                )
            with navigation_trace.phase("local_faction_card"):
                view = strategy_engine.local_card_view(conn, self.rules, prefs, address, moment)
            with navigation_trace.phase("system_strategy"):
                receipt["independent"] = strategy_engine.detail(
                    conn, self.rules, prefs, address, moment, view, lang=ui_lang, terms_code=terms_code
                )
            receipt["independent_state"] = "ready"
            if receipt["independent"] is not None:
                receipt["independent"]["market_selection_stamp"] = selection.stamp
            if (
                decision.state != "current"
                or not captured_roles
                or not isinstance(current.head_proof, ranking_admission.StoredProof)
            ):
                return receipt
            proof = current.head_proof
            try:
                source_at = datetime.fromisoformat(proof.snapshot_at.replace("Z", "+00:00"))
                if source_at.tzinfo is None or source_at.utcoffset() is None:
                    return receipt
                source_at = source_at.astimezone(UTC)
            except (TypeError, ValueError, OverflowError):
                return receipt
            if source_at > moment or decision.snapshot_at != proof.snapshot_at or proof.run_id != current.head.run_id:
                return receipt
            rates: list[Any] = []
            private = strategy_engine._local_detail_with_rates(
                conn,
                self.rules,
                prefs,
                address,
                moment,
                view,
                lang=ui_lang,
                terms_code=terms_code,
                admitted_ranking_run=proof.run_id,
                private_rate_receipts=rates,
            )
            if private is None or len(rates) != 1:
                return receipt
            bindings = []
            card_key, method, best, clean = rates[0]
            for rate in (best, clean):
                if rate is None:
                    continue
                metadata = rate.role_context
                if not isinstance(metadata, dict) or not isinstance(metadata.get("assignment"), str):
                    return receipt
                if rate.key == "sell_mined_resources":
                    expected = (
                        "planetary_mining"
                        if method == "planetary"
                        else "ring_mining"
                        if method in candidate_engine.ASTEROID_METHODS
                        else None
                    )
                elif rate.key == candidate_engine.power_loops.TRANSPORT:
                    expected = "power_transport"
                elif rate.key == candidate_engine.power_loops.FLOOD:
                    expected = "flood"
                else:
                    expected = None
                if expected is None or metadata["assignment"] != expected:
                    return receipt
                context = captured_roles[0].context(metadata["assignment"])
                if context is None or context.role.reasons:
                    return receipt
                actual = json.loads(json.dumps(candidate_engine._role_metadata(context), sort_keys=True))
                if metadata != actual:
                    return receipt
                if context.role.mode in ("follow_latest", "pinned") and (
                    context.role.ship_key is None or not context.role.field("model").value
                ):
                    return receipt
                bindings.append({"activity": rate.key, "role_context": copy.deepcopy(actual)})
            if cancelled is not None and cancelled():
                return receipt
            with optional_ranking_read():
                final = self._ranking_finish(current, epoch, publication, "automatic")
            finished = self.clock()
            if (
                final.state != "current"
                or final.snapshot_at != proof.snapshot_at
                or not isinstance(finished, DateTimeValue)
                or finished.tzinfo is None
                or finished.utcoffset() is None
                or finished.astimezone(UTC) < moment
            ):
                return receipt
            private["market_selection_stamp"] = selection.stamp
            receipt["personal"] = {
                "detail": private,
                "calculated_at": moment.isoformat(),
                "ranking_captured_at": source_at.isoformat(),
                "bindings": bindings,
                "card_key": card_key,
                "ranking_epoch": epoch,
            }
            receipt["personal_state"] = "ready"
        except Exception:  # noqa: BLE001 - never transport or log private exception values
            receipt["personal"] = None
            receipt["personal_state"] = "error"
        finally:
            stack.close()
            if cancelled is not None and cancelled():
                receipt.update(
                    independent=None, independent_state="cancelled", personal=None, personal_state="unavailable"
                )
        return receipt

    def has_strategy_sheet(self, address: int | None) -> bool:
        """Le système a-t-il une fiche Stratégie (`strategy.has_detail`) ? Sans elle, la facette « Powerplay et BGS »
        de sa fiche ne garde que les faits Powerplay de la fiche du système."""
        if address is None:
            return False
        try:
            conn = self._read()
        except FileNotFoundError:
            return False
        try:
            return strategy_engine.has_detail(conn, int(address))
        finally:
            conn.close()

    def here_gauge(self, address: int) -> dict[str, Any] | None:
        """Où en est un système pour le bandeau de l'écran Ici (29 septembre 2026) : la lecture de l'écran Stratégie
        de ce seul système, sa jauge, sa projection au tick et ses compteurs estimés en direct (`strategy.system_gauge`,
        quelques requêtes et tes gains du cycle) ; None hors de la table des systèmes."""
        prefs = self.strategy_prefs()
        conn = self._read()
        try:
            return strategy_engine.system_gauge(conn, self.rules, prefs, int(address), self.clock())
        finally:
            conn.close()

    def system_cards(self, address: int) -> dict[str, Any] | None:
        """La fiche Stratégie d'un système avec ses cartes, pour « Partager ▾ » de l'écran Ici : les cartes viennent du
        dernier tableau de bord, recalculé ici (une à deux secondes, au clic seulement) s'il ne l'a pas encore été dans
        la session, s'il a plus d'une minute (le rythme de l'écran Stratégie) ou s'il est d'un autre cycle : jamais les
        cartes du cycle précédent envoyées sur Discord après un tick."""
        stamp = self._strategy_at
        stale = (
            self._strategy_view is None
            or stamp is None
            or time.monotonic() - stamp[0] > STRATEGY_FRESH_SECONDS
            or stamp[1] != cycle_id(self.clock())
        )
        if stale:
            self.strategy()
        return self.strategy_detail(int(address))

    # --- partage Discord (décision D153) ---------------------------------------------------------------------

    def webhooks(self, *, include_saved: bool = False) -> dict[str, dict[str, Any]]:
        """État des webhooks Discord (Powerplay, BGS, Bilan) : relié ou non, leur numéro — jamais leur jeton — et la
        langue de leurs messages (la sienne si tu l'as choisie, sinon celle de ton jeu, D226, sinon celle de
        l'interface ; `language_set` dit si tu l'as choisie, `game_language` la langue de ton jeu, None inconnue)."""
        blank = {
            "configured": False,
            "hint": "",
            "error": None,
            "language": i18n.current(),
            "language_set": False,
            "game_language": None,
        }
        if include_saved:
            blank["saved"] = False
            blank["revision"] = ""
        try:
            conn = self._read()
        except FileNotFoundError:
            return {kind: dict(blank) for kind in share.WEBHOOK_KINDS}
        try:
            conn.execute("SAVEPOINT settings_channels")
            stored = {kind: repo.get_meta(conn, key) for kind, key in WEBHOOK_META_KEYS.items()}
            languages = {kind: alerts.stored_language(conn, kind) for kind in share.WEBHOOK_KINDS}
            game = alerts.game_language(conn)
            fallback = alerts.default_channel_language(conn, game)
        finally:
            conn.close()
        out: dict[str, dict[str, Any]] = {}
        for kind, value in stored.items():
            state: dict[str, Any] = dict(blank)
            state.update(
                language=languages[kind] or fallback,
                language_set=languages[kind] is not None,
                game_language=game,
            )
            state.update(_received_webhook_state(value))
            if include_saved:
                state["saved"] = value is not None and value != ""
                state["revision"] = _webhook_revision(value)
            out[kind] = state
        return out

    def set_webhook(self, kind: str, url: str | None) -> str:
        """Enregistre l'adresse d'un webhook (vide : l'efface, sa langue avec), chiffrée pour ta session Windows ;
        renvoie ce qu'on peut en montrer (son numéro). Relier un salon ne fixe plus sa langue (D226) : sans choix, il
        parle celle de ton jeu. ValueError pour une adresse qui n'est pas un webhook Discord."""
        return self._set_webhook(kind, url)

    def _webhook_write_state(self, conn: sqlite3.Connection, kind: str) -> dict[str, Any] | None:
        """Capture only safe display fields in the transaction that changes this link."""
        stored = repo.get_meta(conn, WEBHOOK_META_KEYS[kind])
        state = _received_webhook_state(stored)
        if state["error"] is not None:
            return None
        language = alerts.stored_language(conn, kind)
        game = alerts.game_language(conn)
        return {
            **state,
            "language": language or alerts.default_channel_language(conn, game),
            "language_set": language is not None,
            "game_language": game,
            "saved": stored is not None and stored != "",
            "revision": _webhook_revision(stored),
        }

    def _webhook_after_failed_write(self, kind: str) -> dict[str, Any] | None:
        """Read the current safe channel state after a rejected transaction."""
        try:
            conn = self._read()
            try:
                return self._webhook_write_state(conn, kind)
            finally:
                conn.close()
        except Exception:  # noqa: BLE001 - failure must not expose storage or address details
            return None

    def set_webhook_received(
        self, kind: str, url: str | None, *, request_id: int, expected_revision: str | None = None
    ) -> dict[str, Any] | None:
        """Publish one safe settled outcome; the window owns its pending operation."""
        if type(request_id) is not int or request_id <= 0:
            raise ValueError("Invalid webhook request identity")
        if not isinstance(kind, str) or kind not in share.WEBHOOK_KINDS:
            raise ValueError("Unknown webhook kind")
        operation = "clear" if not (url or "").strip() else "save"
        outcome: dict[str, Any] | None = None

        def publish(handle: _WriteHandle | None = None) -> None:
            nonlocal outcome
            committed = handle is not None and handle.committed
            outcome = {
                "owner": id(self),
                "kind": kind,
                "request_id": request_id,
                "operation": operation,
                "status": "committed" if committed else "failed",
                "state": copy.deepcopy(handle.receipt) if committed else self._webhook_after_failed_write(kind),
            }
            self._emit("webhook_write", copy.deepcopy(outcome))

        try:
            self._set_webhook(kind, url, receive_state=True, on_settled=publish, expected_revision=expected_revision)
        except TimeoutError:
            # A timed-out wait cannot deny a transaction that may still commit.
            return copy.deepcopy(outcome)
        except Exception:  # noqa: BLE001 - only the opt-in UI outcome suppresses raw worker/preparation errors
            if outcome is None:
                publish()
        return None if self.background_writes else copy.deepcopy(outcome)

    def _set_webhook(
        self,
        kind: str,
        url: str | None,
        *,
        receive_state: bool = False,
        on_settled: Callable[[_WriteHandle], None] | None = None,
        expected_revision: str | None = None,
    ) -> str:
        """Share the historical write and scheduling behavior with the received UI path."""
        if kind not in share.WEBHOOK_KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        key, language_key = WEBHOOK_META_KEYS[kind], share.LANGUAGE_META_KEYS[kind]
        settled = {"on_settled": on_settled} if on_settled is not None else {}

        def observed(write: Callable[[sqlite3.Connection], None]) -> Callable[[sqlite3.Connection], Any]:
            def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
                try:
                    guard = alerts._alert_guard(conn) if kind in share.KINDS else nullcontext()
                    with guard:
                        write(conn)
                except Exception:
                    if receive_state:
                        raise RuntimeError("Webhook change could not be stored") from None
                    raise
                if receive_state:
                    try:
                        return self._webhook_write_state(conn, kind)
                    except Exception:  # noqa: BLE001 - a committed link may have an unavailable display snapshot
                        return None
                return None

            return run

        if not (url or "").strip():

            def clear(conn: sqlite3.Connection) -> None:
                if expected_revision is not None and _webhook_revision(repo.get_meta(conn, key)) != expected_revision:
                    raise ValueError("Webhook changed before unlink")
                alerts.remember_bot_scope(conn, kind)
                repo.delete_meta(conn, key)
                repo.delete_meta(conn, language_key)

            self._write(
                "webhook effacé",
                observed(clear),
                lambda: (
                    self.forget_recap()
                    if kind == "activity" or kind in share.PERSONAL_KINDS.values()
                    else self._retire_report_request(kind, "")
                ),
                **settled,
            )
            return ""
        address = share.normalize_webhook(str(url))
        stored = vault.protect(address)

        def write(conn: sqlite3.Connection) -> None:
            if expected_revision is not None and _webhook_revision(repo.get_meta(conn, key)) != expected_revision:
                raise ValueError("Webhook changed before replacement")
            alerts.remember_bot_scope(conn, kind)
            repo.set_meta(conn, key, stored)

        def after() -> None:
            if kind == "activity" or kind in share.PERSONAL_KINDS.values():
                self.forget_recap()
            elif kind in share.KINDS:
                self._retire_report_request(kind, _webhook_revision(stored))

        self._write("webhook enregistré", observed(write), after, **settled)
        return share.webhook_hint(address)

    def webhook_language(self, kind: str) -> str:
        """La langue des messages d'un salon : celle que tu lui as choisie (C3), sinon celle de ton jeu (D226), sinon
        celle de l'interface (sans journal lu : ses aperçus et « Copier pour Discord » parlent celle de la fenêtre)."""
        if kind not in share.WEBHOOK_KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        try:
            conn = self._read()
        except FileNotFoundError:
            return i18n.current()
        try:
            return alerts.stored_language(conn, kind) or alerts.game_language(conn) or i18n.current()
        finally:
            conn.close()

    def channel_lang(self, kind: str) -> Lang:
        """La `Lang` des messages d'un salon (`webhook_language`) : celle des aperçus et des copies de la fenêtre."""
        return share.channel_lang(kind, self.webhook_language(kind))

    def set_webhook_language(self, kind: str, language: str, *, expected_revision: str | None = None) -> bool:
        """Change la langue des messages d'un salon relié (C3) : tout ce qui y part ensuite est dans cette langue, et le
        rapport épinglé, s'il est actif, se réécrit au prochain passage (le même message). Vide : le salon
        reprend la langue de ton jeu (D226). Renvoie s'il va être réécrit. ValueError pour un salon non relié ou une
        langue inconnue."""
        return self._set_webhook_language(kind, language, expected_revision=expected_revision)

    def set_webhook_language_received(
        self, kind: str, language: str, *, request_id: int, expected_revision: str
    ) -> dict[str, Any] | None:
        """Report the settled language write without exposing the webhook address."""
        if type(request_id) is not int or request_id <= 0:
            raise ValueError("Invalid webhook request identity")
        outcome: dict[str, Any] | None = None

        def publish(handle: _WriteHandle | None = None) -> None:
            nonlocal outcome
            committed = handle is not None and handle.committed
            state = copy.deepcopy(handle.receipt) if committed else self._webhook_after_failed_write(kind)
            if committed and isinstance(state, dict) and handle.callback_error is not None:
                state["rewrite"] = False
            outcome = {
                "owner": id(self),
                "kind": kind,
                "request_id": request_id,
                "operation": "language",
                "status": "committed" if committed else "failed",
                "state": state,
            }
            self._emit("webhook_write", copy.deepcopy(outcome))

        try:
            self._set_webhook_language(
                kind, language, expected_revision=expected_revision, receive_state=True, on_settled=publish
            )
        except TimeoutError:
            return copy.deepcopy(outcome)
        except Exception:  # noqa: BLE001 - the UI outcome must not expose raw write failures
            if outcome is None:
                publish()
        return None if self.background_writes else copy.deepcopy(outcome)

    def _set_webhook_language(
        self,
        kind: str,
        language: str,
        *,
        expected_revision: str | None = None,
        receive_state: bool = False,
        on_settled: Callable[[_WriteHandle], None] | None = None,
    ) -> bool:
        if kind not in share.WEBHOOK_KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        code = i18n.normalize(language) if language else None
        if language and code not in i18n.LANGUAGES:
            raise i18n.Refusal(N_("langue inconnue : {0}"), language)
        conn = self._read()
        try:
            stored = repo.get_meta(conn, WEBHOOK_META_KEYS[kind])
            linked = bool(stored)
            config = self._auto_settings(conn)
        finally:
            conn.close()
        if not linked:
            raise i18n.Refusal(N_("relie d'abord ce salon : sa langue se règle ensuite"))
        if expected_revision is not None and _webhook_revision(stored) != expected_revision:
            raise i18n.Refusal(N_("le salon a changé : vérifie-le avant de modifier sa langue"))
        rewrite = kind in share.KINDS and config[kind].report
        key = share.LANGUAGE_META_KEYS[kind]
        revision = _webhook_revision(stored)
        committed = {"rewrite": False, "route": ""}

        def write(conn: sqlite3.Connection) -> dict[str, Any] | None:
            guard = alerts._alert_guard(conn) if kind in share.KINDS else nullcontext()
            with guard:
                current = repo.get_meta(conn, WEBHOOK_META_KEYS[kind])
                if _webhook_revision(current) != revision:
                    raise ValueError("Webhook changed before language was saved")
                committed["rewrite"] = kind in share.KINDS and self._auto_settings(conn)[kind].report
                committed["route"] = (
                    share.webhook_identity(vault.unprotect(current)) if committed["rewrite"] and current else ""
                )
                if code is None:
                    repo.delete_meta(conn, key)  # la langue de ton jeu, de nouveau
                else:
                    repo.set_meta(conn, key, code)
                if receive_state:
                    try:
                        return {"webhook": self._webhook_write_state(conn, kind), "rewrite": committed["rewrite"]}
                    except Exception:  # noqa: BLE001 - a saved choice may have an unavailable display snapshot
                        return None
                return None

        def after() -> None:
            if kind == "activity" or kind in share.PERSONAL_KINDS.values():
                self.forget_recap()
            elif committed["rewrite"] and committed["route"]:
                self._queue_report_request(kind, committed["route"], revision)
                self._emit("auto_share", {"kind": kind})

        settled = {"on_settled": on_settled} if on_settled is not None else {}
        self._write("langue d'un salon", write, after, **settled)
        return rewrite

    def _personal_route(self, conn: sqlite3.Connection, kind: str) -> dict[str, Any]:
        """Capture opaque address/language material once, never a displayed URL."""
        if kind not in share.PERSONAL_KINDS.values():
            raise ValueError("Invalid personal destination")
        keys = (WEBHOOK_META_KEYS[kind], share.LANGUAGE_META_KEYS[kind], f"ui:{i18n.LANGUAGE_KEY}")
        values = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT key,value FROM meta WHERE key IN (?,?,?)",
                keys,
            )
        }
        stored, raw_language, raw_ui = (values.get(key) for key in keys)
        language = i18n.normalize(raw_language) if isinstance(raw_language, str) else None
        code = (
            language
            if language in i18n.LANGUAGES
            else alerts.game_language(conn) or i18n.choose(raw_ui if isinstance(raw_ui, str) else None)
        )
        lang = share.channel_lang(kind, code)

        def opaque(value: Any) -> list[Any]:
            if isinstance(value, bytes):
                return ["bytes", hashlib.sha256(value).hexdigest()]
            return [type(value).__name__, value]

        fingerprint = json.dumps(
            ["emerit.personal-route.v1", kind, opaque(stored), opaque(raw_language), opaque(raw_ui), lang.code],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        configured = False
        if isinstance(stored, str) and stored:
            try:
                share.normalize_webhook(vault.unprotect(stored))
                configured = True
            except ValueError:
                pass
        return {
            "kind": kind,
            "report_lang": lang,
            "configured": configured,
            "route_revision": hashlib.sha256(fingerprint).hexdigest(),
            "stored": stored,
        }

    def _read_public_destination(self, kind: str) -> tuple[PublicDestination, str | None]:
        """Read the link and its effective language together; expose only the receipt to the UI."""
        if kind not in share.KINDS:
            raise ValueError("Invalid public destination")
        return self._read_manual_destination(kind)

    def _read_manual_destination(self, kind: str) -> tuple[PublicDestination, str | None]:
        """Resolve the address and effective language of the same stored channel snapshot."""
        language = i18n.current()
        try:
            conn = self._read()
            try:
                conn.execute("SAVEPOINT public_destination")
                language = alerts.channel_lang(conn, kind).code
                stored = repo.get_meta(conn, WEBHOOK_META_KEYS[kind])
            finally:
                conn.close()
            if stored is None or stored == "":
                return PublicDestination(id(self), kind, "", language, False), None
            if isinstance(stored, str):
                url = share.normalize_webhook(vault.unprotect(stored))
                return PublicDestination(id(self), kind, _webhook_revision(stored), language, True), url
        except FileNotFoundError:
            return PublicDestination(id(self), kind, "", language, False), None
        except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error, db.UsageError):
            pass
        return PublicDestination(id(self), kind, "", language, None), None

    def public_destination(self, kind: str) -> PublicDestination:
        return self._read_public_destination(kind)[0]

    def _webhook_url(self, kind: str) -> str:
        conn = self._read()
        try:
            value = repo.get_meta(conn, WEBHOOK_META_KEYS[kind])
        finally:
            conn.close()
        if not value:
            label = share.kind_label(kind, i18n.interface())
            raise share.ShareError(f"aucun webhook {label} : renseigne-le dans l'écran Réglages")
        try:
            return vault.unprotect(value)
        except ValueError as exc:
            raise share.ShareError(str(exc)) from exc

    def share_send(
        self,
        kind: str,
        payload: Mapping[str, Any],
        *,
        expected_generation: int | None = None,
        expected_route_revision: str | None = None,
        expected_public_destination: PublicDestination | None = None,
        expected_report: daily_report.Plan | None = None,
        separate: bool = False,
    ) -> str:
        """Publie un message sur le webhook `kind` (à appeler hors de l'interface : c'est une requête réseau).
        L'envoi est journalisé dans `source_requests`, le jeton du webhook masqué."""
        if kind not in share.WEBHOOK_KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        if self.settings.offline_mode:
            raise share.ShareError(MANUAL_SEND_OFFLINE)
        guarded = expected_generation is not None or expected_route_revision is not None
        if expected_report is not None:
            if (
                expected_public_destination is not None
                or not isinstance(expected_report, daily_report.Plan)
                or expected_report.engine != id(self)
                or expected_report.kind != kind
                or kind not in share.PERSONAL_KINDS.values()
                or expected_generation != expected_report.generation
                or expected_route_revision != expected_report.route_revision
                or type(separate) is not bool
            ):
                raise RecapSuperseded("Personal report context changed")
            return self._send_report(expected_report, payload, separate=separate)
        if separate:
            raise RecapSuperseded("Missing personal report preview")
        if expected_public_destination is not None:
            if guarded or kind not in share.KINDS:
                raise ValueError("Incompatible manual send identity")
            current, url = self._read_public_destination(kind)
            if url is None or current != expected_public_destination:
                raise PublicDestinationChanged
        elif guarded:
            if (
                kind not in share.PERSONAL_KINDS.values()
                or type(expected_generation) is not int
                or expected_generation < 0
                or not isinstance(expected_route_revision, str)
                or len(expected_route_revision) != 64
                or any(value not in "0123456789abcdef" for value in expected_route_revision)
            ):
                raise ValueError("Invalid personal send identity")
            if expected_generation != self.recap_generation():
                raise RecapSuperseded("Personal report context changed")
            read = self._read()
            try:
                route = self._personal_route(read, kind)
            finally:
                read.close()
            if route["route_revision"] != expected_route_revision or expected_generation != self.recap_generation():
                raise RecapSuperseded("Personal report destination changed")
            if not route["configured"]:
                raise share.ShareError(N_("Aucun webhook pour ce bilan personnel."))
            # Use this exact admitted value, not a second URL lookup after the guard.
            url = share.normalize_webhook(vault.unprotect(route["stored"]))
        else:
            url = self._webhook_url(kind)
        return self._post_manual_message(kind, url, payload)

    def _report_route(self, conn: sqlite3.Connection, kind: str, revision: str) -> str:
        route = self._personal_route(conn, kind)
        if not route["configured"] or route["route_revision"] != revision:
            raise RecapSuperseded("Personal report destination changed")
        return share.normalize_webhook(vault.unprotect(route["stored"]))

    def recap_publication(self, document: Mapping[str, Any]) -> daily_report.Plan | None:
        """Resolve the general preview's daily action on the views worker."""
        if not document["configured"]:
            return None
        identity = document["identity"]
        with self._recap_lock:
            bound = self._recap_profiles.get(document["period"])
            if not bound or bound[0] != identity["snapshot_id"] or self._recap_generation != identity["generation"]:
                raise RecapSuperseded("Personal report context changed")
        with closing(self._read()) as conn:
            url = self._report_route(conn, document["kind"], document["route_revision"])
            if daily_report.profile(conn) != bound[1]:
                self.forget_recap(commander_changed=True)
                raise RecapSuperseded("Personal report profile changed")
            return daily_report.prepare(conn, id(self), document, bound[1], url, self.clock())

    def _send_report(self, plan: daily_report.Plan, payload: Mapping[str, Any], *, separate: bool) -> str:
        message = copy.deepcopy(payload)
        if daily_report.digest(message) != plan.payload_digest:
            raise RecapSuperseded("Personal report content changed")
        with closing(db.connect(self.settings.db_path)) as conn:
            url = self._report_route(conn, plan.kind, plan.route_revision)

            def check() -> None:
                if (
                    self._report_route(conn, plan.kind, plan.route_revision) != url
                    or share.webhook_identity(url) != plan.destination
                    or daily_report.profile(conn) != plan.profile
                    or not plan.current(self.clock())
                    or self.recap_generation() != plan.generation
                    or self.settings.offline_mode
                    or self.stop_event.is_set()
                ):
                    raise RecapSuperseded("Personal report context changed")

            try:
                return daily_report.deliver(
                    conn,
                    plan,
                    url,
                    message,
                    separate=separate,
                    check=check,
                    client=lambda admit: self._client(conn, before_request=admit),
                    clock=self.clock,
                )
            except daily_report.Changed:
                raise RecapSuperseded("Daily report changed") from None

    def _post_manual_message(self, kind: str, url: str, payload: Mapping[str, Any]) -> str:
        """Post only to the already resolved address, retaining the confirmed Discord message ID."""
        message = f"message publié sur le webhook {share.kind_label(kind, i18n.interface())}"
        conn = db.connect(self.settings.db_path)
        try:
            confirmed = share.send_manual(self._client(conn), url, payload)
        except BaseException:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - preserve the original result, not a local cleanup error
                pass
            raise
        receipt = share.ManualSendReceipt(message, confirmed.message_id)
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - a local cleanup failure cannot undo a confirmed Discord send
            pass
        return receipt

    def share_hello(self, kind: str, *, expected: PublicDestination | None = None) -> str:
        """Send the test for the exact channel and language selected in Settings."""
        if expected is None:
            return self.share_send(kind, share.hello_message(kind, lang=self.channel_lang(kind)))
        if (
            kind not in (*share.KINDS, *share.PERSONAL_KINDS.values())
            or expected.owner != id(self)
            or expected.kind != kind
        ):
            raise PublicDestinationChanged
        if self.settings.offline_mode:
            raise share.ShareError(MANUAL_SEND_OFFLINE)
        current, url = self._read_manual_destination(kind)
        if current != expected or url is None:
            raise PublicDestinationChanged
        payload = share.hello_message(kind, lang=share.channel_lang(kind, current.language))
        return self._post_manual_message(kind, url, payload)

    # --- ton bilan et ton rapport personnel (décision D159) -----------------------------------------------------

    def _activity_data(
        self,
        period: str,
        *,
        now: datetime | None = None,
        include_missions: bool = False,
        power: str | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Acquire one contribution pass and preserve the public activity's historical shape."""
        conn = self._read()
        try:
            if cancelled is not None:
                if cancelled():
                    raise RecapSuperseded("Recap no longer requested")
                conn.set_progress_handler(cancelled, 4000)
            if include_missions:
                # The read-only connection closes the snapshot after loading all the facts.
                conn.execute("SAVEPOINT recap_facts")
                profile = daily_report.profile(conn)
            _typed, faction = self._followed_faction(conn)
            squad = [address for address, kind in repo.target_systems(conn).items() if kind == "squad"]
            loader = contribution.load_recap if include_missions else contribution.load
            received = loader(
                conn,
                self.rules,
                power=self.settings.power if power is None else power,
                faction=faction,
                squad=squad,
                period=contribution.parse_period(period),
                now=self.clock() if now is None else now,
            )
            override = repo.get_meta(conn, share.SIGNATURE_META_KEY) or ""
            report_configured = (
                _received_webhook_state(repo.get_meta(conn, WEBHOOK_META_KEYS["activity"]))["configured"]
                if include_missions
                else None
            )
        finally:
            conn.close()
        data = received["activity"] if include_missions else received
        facts = (
            {
                "profile": profile,
                "mission_facts": received["mission_facts"],
                "bgs_facts": received["bgs_facts"],
                "origins": received.get("origins", ()),
                "report_configured": report_configured,
            }
            if include_missions
            else None
        )
        commander = self.commander_name()
        data["signature"] = share.activity_signature(override, commander)
        data["signature_source"] = "settings" if override else ("journal" if commander else "")
        return data, facts

    def activity(self, period: str) -> dict[str, Any]:
        """Ta contribution sur une période (`contribution.PERIODS`) : mérites, déstabilisation, actions pour la faction
        suivie, rangés en cibles d'escadron, systèmes de ta puissance, de la faction, ailleurs. Lue de tes journaux."""
        return self._activity_data(period)[0]

    def activity_here(self, period: str, address: int | None = None) -> dict[str, Any]:
        """Ton bilan dans un seul système sur la période (décision D171), le système courant par défaut : la
        ligne qu'il a dans ton rapport personnel, ou `system` à None."""
        chosen = contribution.parse_period(period)
        if address is None:
            address = self.live.snapshot(self.clock()).get("system_address")
        if address is None:
            return {"period": chosen, "period_label": contribution.PERIODS[chosen], "address": None, "system": None}
        # le lot de journaux qui a signalé l'activité est enfilé, pas encore forcément validé : on l'attend (borné) ;
        # hors délai, `settled` dit à la fenêtre de repasser
        settled = self.writer is None or self.writer.barrier(5.0)
        conn = self._read()
        try:
            _typed, faction = self._followed_faction(conn)
            squad = [entry for entry, kind in repo.target_systems(conn).items() if kind == "squad"]
            data = contribution.at_system(
                conn,
                self.rules,
                power=self.settings.power,
                faction=faction,
                squad=squad,
                address=int(address),
                period=chosen,
                now=self.clock(),
            )
        finally:
            conn.close()
        data["settled"] = settled
        return data

    def activity_payload(self, period: str, scope: str = "all") -> dict[str, Any]:
        """Ton rapport personnel pour le webhook Bilan : tout (`scope="all"`) ou les seules cibles d'escadron
        (`"targets"`) de la période, signé de ta signature ; à publier après un aperçu (`share_send`)."""
        return self.recap_report(period, scope)["payload"]

    def recap_report(
        self, period: str, scope: str = "all", *, expected_generation: int | None = None
    ) -> dict[str, Any]:
        """Return a message and its exact captured language, date and identity."""
        if scope not in ("all", "targets", "bgs"):
            raise ValueError("Invalid personal report scope")
        result = self.recap(period, expected_generation=expected_generation, as_received=True)
        snapshot = result["bgs_factions"]
        payload = (
            result["report"]
            if scope == "all"
            else share.activity_report(
                result["activity"],
                lang=result["report_lang"],
                scope=scope,
                signature=snapshot["signature"],
                now=parse_timestamp(result["computed_at"]),
                bgs_snapshot=snapshot,
            )
        )
        with self._recap_lock:
            if snapshot["identity"]["generation"] != self._recap_generation:
                raise RecapSuperseded("Recap context changed")
        return {
            "period": result["period"],
            "scope": scope,
            "payload": copy.deepcopy(payload),
            "report_lang": result["report_lang"],
            "computed_at": result["computed_at"],
            "identity": dict(snapshot["identity"]),
        }

    def recap_for_ui(
        self,
        period: str,
        *,
        fresh: bool = False,
        expected_generation: int | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Receive two independently addressed documents over one canonical fact pass."""
        legacy = self.recap(period, fresh=fresh, expected_generation=expected_generation, cancelled=cancelled)
        if cancelled is not None and cancelled():
            raise RecapSuperseded("Recap no longer requested")
        identity = dict(legacy["bgs_factions"]["identity"])
        generation = identity["generation"]
        if generation != self.recap_generation():
            raise RecapSuperseded("Recap context changed")
        conn = self._read()
        try:
            routes = {part: self._personal_route(conn, kind) for part, kind in share.PERSONAL_KINDS.items()}
            private_law = justice.private_recap(conn, legacy["activity"]["start"], legacy["activity"]["end"])
        finally:
            conn.close()
        bgs = copy.deepcopy(legacy["bgs_factions"])
        missions = copy.deepcopy(legacy["mission_factions"])
        bgs["report_lang"] = missions["report_lang"] = routes["bgs"]["report_lang"]
        bgs_factions.validate(bgs)
        documents = {}
        for part, route in routes.items():
            payload = share.personal_report(
                legacy["activity"],
                part=part,
                lang=route["report_lang"],
                signature=bgs["signature"],
                now=parse_timestamp(legacy["computed_at"]),
                bgs_snapshot=bgs,
            )
            documents[part] = {
                "kind": route["kind"],
                "part": part,
                "configured": route["configured"],
                "report_lang": route["report_lang"],
                "payload": payload,
                "computed_at": legacy["computed_at"],
                "identity": dict(identity),
                "route_revision": route["route_revision"],
                "address_revision": _webhook_revision(route["stored"]) if route["configured"] else "",
            }
        if generation != self.recap_generation():
            raise RecapSuperseded("Recap context changed")
        return {
            "period": legacy["period"],
            "activity": {
                **copy.deepcopy(legacy["activity"]),
                **({"private_law": private_law} if private_law else {}),
                **({"private_origins": legacy["origins"]} if legacy.get("origins") else {}),
            },
            "computed_at": legacy["computed_at"],
            "identity": identity,
            "bgs_factions": bgs,
            "mission_factions": missions,
            "personal_reports": documents,
        }

    def recap_part_report(
        self,
        period: str,
        part: str,
        scope: str = "all",
        *,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        """Return the exact selected personal part, route and language as one receipt."""
        share.personal_kind(part)
        if scope not in ("all", "targets"):
            raise ValueError("Invalid personal report scope")
        received = self.recap_for_ui(period, expected_generation=expected_generation)
        document = dict(received["personal_reports"][part])
        if scope == "targets":
            document["payload"] = share.personal_report(
                received["activity"],
                part=part,
                scope=scope,
                lang=document["report_lang"],
                signature=received["bgs_factions"]["signature"],
                now=parse_timestamp(received["computed_at"]),
                bgs_snapshot=received["bgs_factions"],
            )
        if document["identity"]["generation"] != self.recap_generation():
            raise RecapSuperseded("Recap context changed")
        return {"period": received["period"], "scope": scope, **document}

    def commander_name(self) -> str | None:
        """Ton nom de commandant, relu dans tes journaux (jamais gardé en base, décision D160) ; None sans journal."""
        now = time.monotonic()
        with self._recap_lock:
            generation = self._recap_generation
            if self._commander is not None and now - self._commander[0] < 60.0:
                return self._commander[1]
        name = identity.commander_name(self.settings.journal_dir)
        with self._recap_lock:
            if generation != self._recap_generation:
                return None
            self._commander = (now, name)
        return name

    def recap(
        self,
        period: str,
        *,
        fresh: bool = False,
        expected_generation: int | None = None,
        cancelled: Callable[[], bool] | None = None,
        as_received: bool = False,
    ) -> dict[str, Any]:
        """Read personal activity and its complete report from the same snapshot.

        Calendar periods expire at local midnight or the Powerplay tick. The legacy report can reuse a recent
        receipt exactly as dated. All periods respect the cache age limit, generation and explicit refresh.
        """
        chosen = contribution.parse_period(period)
        if expected_generation is not None and (type(expected_generation) is not int or expected_generation < 0):
            raise ValueError("Invalid Recap generation")
        with self._recap_lock:
            generation = self._recap_generation
            if expected_generation is not None and expected_generation != generation:
                raise RecapSuperseded("Recap context changed")
            power = self.settings.power
            moment = None if as_received else self.clock()
            start = contribution.fixed_period_start(chosen, moment) if moment is not None else None
            cached = self._recap_cache.get(chosen)
            if cached is not None and not fresh and time.monotonic() - cached[0] < RECAP_FRESH_SECONDS:
                identity = cached[1].get("mission_factions", {}).get("identity", {})
                if (
                    cached[1].get("period") == chosen
                    and identity.get("generation") == generation
                    and (start is None or cached[1]["activity"]["start"] == iso_utc(start))
                ):
                    return cached[1]
        if moment is None:
            moment = self.clock()
        try:
            data, facts = self._activity_data(
                chosen, now=moment, include_missions=True, power=power, cancelled=cancelled
            )
            lang = self.channel_lang("activity")
        except Exception:
            with self._recap_lock:
                if generation != self._recap_generation or power != self.settings.power:
                    raise RecapSuperseded("Recap context changed") from None
            raise
        with self._recap_lock:
            if generation != self._recap_generation or power != self.settings.power or (cancelled and cancelled()):
                raise RecapSuperseded("Recap context changed")
            latest = self._recap_cache.get(chosen)
            if latest is not None and latest is not cached and parse_timestamp(latest[1]["computed_at"]) > moment:
                return latest[1]
            computed_at = iso_utc(moment)
            serial = self._recap_serial + 1
            bgs_snapshot = {
                "schema_version": 1,
                "identity": {"generation": generation, "snapshot_id": serial},
                "facts": facts["bgs_facts"],
                "computed_at": computed_at,
                "report_lang": lang,
                "signature": str(data["signature"]),
            }
            bgs_factions.validate(bgs_snapshot)
            report = share.activity_report(
                data, lang=lang, scope="all", signature=str(data["signature"]), now=moment, bgs_snapshot=bgs_snapshot
            )
            result = {
                "period": chosen,
                "activity": data,
                "report": report,
                "report_lang": lang,
                "computed_at": computed_at,
                "report_configured": facts["report_configured"],
                **({"origins": facts["origins"]} if facts.get("origins") else {}),
                "bgs_factions": bgs_snapshot,
                "mission_factions": {
                    "schema_version": 1,
                    "identity": {"generation": generation, "snapshot_id": serial},
                    "facts": facts["mission_facts"],
                    "computed_at": computed_at,
                    "report_lang": lang,
                    "signature": str(data["signature"]),
                },
            }
            self._recap_serial = serial
            self._recap_profiles[chosen] = (serial, facts["profile"])
            self._recap_cache[chosen] = (time.monotonic(), result)
            return result

    def confirm_merit_origin(self, choice: merit_origins.Choice, address: int | None, generation: int) -> _WriteHandle:
        """Only accept a payment shown in a current, private Recap receipt."""

        def save(conn: sqlite3.Connection) -> None:
            with self._recap_lock:
                current = generation == self._recap_generation and any(
                    choice in result.get("origins", ()) for _, result in self._recap_cache.values()
                )
            if not current or not merit_origins.confirm(conn, choice, address):
                raise Refusal(N_("Le bilan a changé. Vérifie à nouveau le gain de mérites."))

        def after() -> None:
            self.forget_recap()
            self._emit(
                "recap_committed",
                {
                    "generation": self.recap_generation(),
                    "missions": False,
                    "bgs": False,
                    "merits": True,
                },
            )

        return self._write(N_("Origine des mérites"), save, after)

    def recap_generation(self) -> int:
        """Return the current RAM-only Recap admission generation."""
        with self._recap_lock:
            return self._recap_generation

    def forget_recap(self, *, commander_changed: bool = False) -> None:
        """Le prochain bilan se refait (une signature, la langue du salon Bilan ont changé)."""
        with self._recap_lock:
            self._recap_generation += 1
            self._recap_cache.clear()
            self._recap_profiles.clear()
            if commander_changed:
                self._commander = None

    def activity_signature(self) -> str:
        """Le nom saisi à la place de ton nom de commandant pour signer ton rapport personnel ; vide : ton nom."""
        try:
            conn = self._read()
        except FileNotFoundError:
            return ""
        try:
            return repo.get_meta(conn, share.SIGNATURE_META_KEY) or ""
        finally:
            conn.close()

    def set_activity_signature(self, text: str) -> str:
        """Le nom qui signe ton rapport personnel à la place de ton nom de commandant (un surnom d'escadron, par
        exemple) ; vide, le rapport est signé « CMDR <ton nom> », relu dans tes journaux."""
        value = " ".join((text or "").split())[: share.SIGNATURE_MAX]
        if value:
            self._write(
                "signature du rapport",
                lambda conn: repo.set_meta(conn, share.SIGNATURE_META_KEY, value),
                self.forget_recap,
            )
        else:
            self._write(
                "signature du rapport", lambda conn: repo.delete_meta(conn, share.SIGNATURE_META_KEY), self.forget_recap
            )
        return value

    # --- alertes et rapport de la semaine (décision D154) ------------------------------------------------------

    def auto_share(self) -> dict[str, Any]:
        """Réglages et état des envois automatiques, pour l'écran Réglages : dernière alerte et alertes en cours de
        chaque webhook, message du rapport (publié, réécrit, épinglé ou non), dernier passage de la tâche."""
        config = alerts.load_settings(None)
        reports = {kind: alerts.ReportState().public() for kind in share.KINDS}
        rows: dict[str, list[Any]] = {kind: [] for kind in share.KINDS}
        conflict_rows: list[Any] = []
        uncertain: dict[str, list[dict[str, Any]]] = {kind: [] for kind in share.KINDS}
        try:
            conn = self._read()
        except FileNotFoundError:
            conn = None
        if conn is not None:
            try:
                config = self._auto_settings(conn)
                reports = {kind: alerts.load_report(conn, kind).public() for kind in share.KINDS}
                rows = {kind: repo.share_alerts(conn, alerts.ALERT_KINDS[kind]) for kind in share.KINDS}
                conflict_rows = repo.share_alerts(conn, alerts.ALERT_KINDS["bgs_conflict"])
                attempts: dict[str, dict[str, Any]] = {}
                for row in repo.discord_alert_intents(conn):
                    attempt = attempts.setdefault(
                        str(row["attempt_id"]),
                        {
                            "id": str(row["attempt_id"]),
                            "channel": str(row["channel"]),
                            "at": str(row["attempted_at"]),
                            "webhook_id": str(row["webhook_id"]),
                            "labels": [],
                        },
                    )
                    label, headline = str(row["label"]), str(row["headline"] or "")
                    attempt["labels"].append(f"{label} — {headline}" if headline else label)
                for attempt in attempts.values():
                    if attempt["channel"] in uncertain:
                        uncertain[attempt["channel"]].append(attempt)
            finally:
                conn.close()
        states: dict[str, Any] = {}
        for kind, found in rows.items():
            sent = [row for row in found if row["notified_at"]]
            last = max(sent, key=lambda row: str(row["notified_at"]), default=None)
            states[kind] = {
                "active": sum(1 for row in found if row["active"]),
                "last_label": str(last["label"]) if last is not None else None,
                "last_at": str(last["notified_at"]) if last is not None else None,
            }
        job: dict[str, Any] = {}
        conflict_sent = [row for row in conflict_rows if row["notified_at"]]
        conflict_last = max(conflict_sent, key=lambda row: str(row["notified_at"]), default=None)
        try:
            job = self.scheduler.get("discord").describe(self.clock())
        except KeyError:
            pass
        return {
            "settings": {kind: asdict(value) for kind, value in config.items()},
            "reports": reports,
            "alerts": states,
            "conflicts": {
                "signalled": len(conflict_sent),
                "last_label": str(conflict_last["label"]) if conflict_last is not None else None,
                "last_at": str(conflict_last["notified_at"]) if conflict_last is not None else None,
            },
            "errors": dict(self._auto_errors),
            "uncertain": uncertain,
            "job": job,
        }

    def resolve_uncertain_discord_alert(self, attempt_id: str, *, seen: bool) -> None:
        """Keep the player's decision for one alert batch; never send from this action."""
        if not isinstance(attempt_id, str) or not attempt_id or type(seen) is not bool:
            raise ValueError("Invalid alert decision")

        def resolve(conn: sqlite3.Connection) -> bool:
            try:
                return alerts.resolve_uncertain_alert(conn, attempt_id, seen=seen)
            except usage.UsageError as exc:
                raise i18n.Refusal(N_("Une autre opération sur les alertes Discord est en cours.")) from exc

        self._write(
            tr("Décision sur une alerte Discord"),
            resolve,
            on_settled=lambda _handle: self._emit("auto_share", {}),
        )

    def resolve_uncertain_final_report(self, kind: str, attempt_id: str, *, seen: bool) -> None:
        """Keep the player's decision for one final report without sending anything."""
        if kind not in share.KINDS or not isinstance(attempt_id, str) or not attempt_id or type(seen) is not bool:
            raise ValueError("Invalid final report decision")

        def resolve(conn: sqlite3.Connection) -> bool:
            try:
                return alerts.resolve_uncertain_final_report(conn, kind, attempt_id, seen=seen)
            except usage.UsageError as exc:
                raise i18n.Refusal(N_("Une autre opération sur les alertes Discord est en cours.")) from exc

        self._write(
            tr("Décision sur un rapport final Discord"),
            resolve,
            on_settled=lambda _handle: self._emit("auto_share", {}),
        )

    def resolve_uncertain_report_creation(self, kind: str, attempt_id: str, *, seen: bool) -> None:
        """Keep one observation of an unconfirmed weekly report without sending anything."""
        if kind not in share.KINDS or not isinstance(attempt_id, str) or not attempt_id or type(seen) is not bool:
            raise ValueError("Invalid report creation decision")

        def resolve(conn: sqlite3.Connection) -> bool:
            try:
                return alerts.resolve_uncertain_report_creation(conn, kind, attempt_id, seen=seen)
            except usage.UsageError as exc:
                raise i18n.Refusal(N_("Une autre opération sur les alertes Discord est en cours.")) from exc

        self._write(
            tr("Décision sur un rapport hebdomadaire Discord"),
            resolve,
            on_settled=lambda _handle: self._emit("auto_share", {}),
        )

    def set_auto_share(self, kind: str, values: Mapping[str, Any]) -> dict[str, Any]:
        """Save automatic channel settings for the next scheduled pass.

        Reject invalid settings and unknown fixed centers; return the canonical saved choices. A changed BGS
        faction also requests its history through the existing scheduler.
        """
        return self._set_auto_share(kind, values)

    def set_auto_share_received(
        self,
        kind: str,
        values: Mapping[str, Any],
        *,
        request_id: int,
        expected_revision: str,
        expected_values: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Confirm automatic settings only after the matching channel transaction settles."""
        if type(request_id) is not int or request_id <= 0 or kind not in share.KINDS:
            raise ValueError("Invalid automatic settings request")
        expected_settings = alerts.parse_kind(
            kind,
            expected_values,
            strict=True,
            known_powers=self.rules.headquarters,
            windows=self.rules.strategy.windows_hours,
        )
        outcome: dict[str, Any] | None = None

        def publish(handle: _WriteHandle | None = None, *, validation_error: str | None = None) -> None:
            nonlocal outcome
            committed = handle is not None and handle.committed
            state = copy.deepcopy(handle.receipt) if committed else None
            if not committed:
                try:
                    conn = self._read()
                    try:
                        webhook = self._webhook_write_state(conn, kind)
                        settings = asdict(self._auto_settings(conn)[kind])
                        if webhook == self._webhook_write_state(conn, kind):
                            state = {"webhook": webhook, "settings": settings}
                    finally:
                        conn.close()
                except Exception:  # noqa: BLE001 - no raw storage or address details in a receipt
                    state = None
            outcome = {
                "owner": id(self),
                "kind": kind,
                "request_id": request_id,
                "operation": "auto",
                "status": "committed" if committed else "failed",
                "state": state,
            }
            if validation_error is not None:
                outcome["validation_error"] = validation_error
            self._emit("webhook_write", copy.deepcopy(outcome))

        try:
            self._set_auto_share(
                kind,
                values,
                expected_revision=expected_revision,
                expected_settings=expected_settings,
                receive_state=True,
                on_settled=publish,
            )
        except TimeoutError:
            return copy.deepcopy(outcome)
        except Refusal as exc:
            codes = {
                N_("système inconnu localement : {0}"): "unknown_system",
                N_(
                    "coordonnées de {0} inconnues : enrichissement demandé, réessaie dans quelques minutes"
                ): "enriching",
                N_("coordonnées de {0} inconnues : hors ligne ou enrichissement coupé"): "no_coordinates",
            }
            if outcome is None:
                publish(validation_error=codes.get(exc.template))
        except Exception:  # noqa: BLE001 - failed receipt avoids exposing raw configuration errors
            if outcome is None:
                publish()
        return None if self.background_writes else copy.deepcopy(outcome)

    def _set_auto_share(
        self,
        kind: str,
        values: Mapping[str, Any],
        *,
        expected_revision: str | None = None,
        expected_settings: alerts.PowerplayAuto | alerts.BgsAuto | None = None,
        receive_state: bool = False,
        on_settled: Callable[[_WriteHandle], None] | None = None,
    ) -> dict[str, Any]:
        chosen = alerts.parse_kind(
            kind,
            values,
            strict=True,
            known_powers=self.rules.headquarters,
            windows=self.rules.strategy.windows_hours,
        )
        previous = self.auto_share_settings()[kind]
        if "controlled_only" not in values:
            chosen = replace(chosen, controlled_only=previous.controlled_only)
        if isinstance(chosen, alerts.PowerplayAuto) and chosen.center == alerts.CENTER_SYSTEM:
            assert isinstance(previous, alerts.PowerplayAuto)
            # contrôlé quand il change (la casse mise à part) : un centre gardé qui aurait perdu ses coordonnées
            # n'empêche pas de régler le reste (la phrase le signale), et garde son nom connu
            same = previous.center_system.casefold() == chosen.center_system.casefold()
            if previous.center == alerts.CENTER_SYSTEM and same:
                chosen = replace(chosen, center_system=previous.center_system)
            else:
                chosen = replace(chosen, center_system=self._checked_reference(chosen.center_system))
        faction_changed = (
            isinstance(chosen, alerts.BgsAuto)
            and isinstance(previous, alerts.BgsAuto)
            and chosen.faction != previous.faction
        )

        def write(conn: sqlite3.Connection) -> dict[str, Any] | None:
            with alerts._alert_guard(conn):
                if (
                    expected_revision is not None
                    and _webhook_revision(repo.get_meta(conn, WEBHOOK_META_KEYS[kind])) != expected_revision
                ):
                    raise ValueError("Webhook changed before automatic settings were saved")
                config = self._auto_settings(conn)
                if expected_settings is not None and config[kind] != expected_settings:
                    raise ValueError("Automatic settings changed before they were saved")
                config[kind] = chosen
                repo.set_meta(conn, alerts.SETTINGS_META_KEY, alerts.dump_settings(config))
                if faction_changed:
                    archive_zones.request_check(conn, archive_zones.DISCORD_FACTION, self.clock())
                if receive_state:
                    try:
                        return {"webhook": self._webhook_write_state(conn, kind), "settings": asdict(chosen)}
                    except Exception:  # noqa: BLE001 - committed settings can outlive an unavailable display snapshot
                        return None
                return None

        def after() -> None:
            if faction_changed:  # comme `set_strategy_faction` : la zone suivie s'étend à ses systèmes
                self._schedule_archive_zone(archive_zones.DISCORD_FACTION)
            self._emit("auto_share", {"kind": kind})  # la phrase du périmètre se relit, l'écriture validée

        settled = {"on_settled": on_settled} if on_settled is not None else {}
        self._write("envois Discord automatiques", write, after, **settled)
        return asdict(chosen)

    def auto_share_settings(self) -> alerts.Settings:
        """Les réglages des envois automatiques tels qu'ils sont gardés ; ceux par défaut sans base."""
        try:
            conn = self._read()
        except FileNotFoundError:
            return alerts.load_settings(None)
        try:
            return self._auto_settings(conn)
        finally:
            conn.close()

    def digest_preview(self, kind: str, *, language: str | None = None) -> dict[str, Any]:
        """Compose the public digest with its destination, scope and message language."""
        if kind not in share.KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        conn = self._read()
        try:
            config = self._auto_settings(conn)
            scope = self._discord_scope(conn, config)
            lang = alerts.channel_lang(conn, kind) if language is None else share.channel_lang(kind, language)
            payload = alerts.digest_payload(
                conn, self.rules, scope, config, kind, self.clock(), lang=lang, history=self._strategy_history
            )
            return {
                "payload": payload,
                "scope": {**self._scope_info(conn, config, scope), "kind": kind},
                "language": lang.code,
            }
        finally:
            conn.close()

    def digest_payload(self, kind: str) -> dict[str, Any]:
        """Synthèse d'un webhook partagée à la main (bouton « Partager » de l'onglet Stratégie), calculée comme les
        rapports, sur le même périmètre (décision 8) : sans tes cibles perso, les cibles de l'escadron marquées ★ ou
        dans leur section, les puissances visées des réglages Discord (D157). Une à trois secondes : à appeler hors de
        l'interface."""
        return self.digest_preview(kind)["payload"]

    def auto_preview(self, kind: str) -> dict[str, Any]:
        """Ce que partirait maintenant sur ce webhook (alerte en attente, rapport de la semaine), sans rien envoyer,
        sur le périmètre des réglages Discord."""
        if kind not in share.KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        conn = self._read()
        try:
            config = self._auto_settings(conn)
            scope = self._discord_scope(conn, config)
            data = alerts.preview(conn, self.rules, scope, config, kind, self.clock(), history=self._strategy_history)
            data["scope"] = {**self._scope_info(conn, config, scope), "kind": kind}
            return data
        finally:
            conn.close()

    def report_now(self, kind: str, *, expected_revision: str | None = None) -> None:
        """Request one report update on the next scheduled pass for this exact webhook and thread."""
        if kind not in share.KINDS:
            raise ValueError(f"webhook inconnu : {kind}")
        with self._force_lock:
            conn = self._read()
            try:
                stored = repo.get_meta(conn, WEBHOOK_META_KEYS[kind])
                revision = _webhook_revision(stored)
                if expected_revision is not None and revision != expected_revision:
                    raise ValueError("Webhook changed before the report request")
                identity = share.webhook_identity(vault.unprotect(stored)) if stored else ""
            finally:
                conn.close()
            if not identity:
                raise i18n.Refusal(N_("relie d'abord ce salon : son rapport ne peut pas être demandé"))
            self._force_reports[kind] = (identity, revision, uuid4().hex)
            self._report_request_outcomes.pop(kind, None)

    def _queue_report_request(self, kind: str, identity: str, revision: str) -> None:
        with self._force_lock:
            if kind in self._force_reports:
                return
            self._force_reports[kind] = (identity, revision, uuid4().hex)
            self._report_request_outcomes.pop(kind, None)

    def report_pending(self, kind: str) -> bool:
        """Whether this session still holds an explicit report request for this destination."""
        with self._force_lock:
            return kind in self._force_reports

    def report_request_outcome(self, kind: str) -> str | None:
        with self._force_lock:
            return self._report_request_outcomes.get(kind)

    def _retire_report_request(self, kind: str, revision: str) -> None:
        with self._force_lock:
            request = self._force_reports.get(kind)
            if request is not None and request[1] != revision:
                del self._force_reports[kind]
                self._report_request_outcomes[kind] = "route_changed"

    def report_request_state(self, kind: str, revision: str | None) -> str:
        """Render a held request without waiting on a potentially busy writer."""
        if not self._force_lock.acquire(blocking=False):
            return "checking"
        try:
            request = self._force_reports.get(kind)
            if request is not None and revision is not None and request[1] != revision:
                return "route_unverified"
            return "pending" if request is not None else self._report_request_outcomes.get(kind, "")
        finally:
            self._force_lock.release()

    # --- emplacements d'extraction au sol (D215), le relevé du corps au gisement (D229) -----------------------------

    def surface_status(self) -> SurfaceStatus | None:
        """Ta position sur un corps, ton véhicule et ta cible, lus dans `Status.json` (en lecture seule, relu quand le
        fichier change) ; None sans fichier lisible (jeu jamais lancé, dossier des journaux inconnu)."""
        path = self.settings.journal_dir / STATUS_FILE
        if self._status_watcher is None or self._status_watcher.path != path:
            self._status_watcher = StatusWatcher(path)
        return self._status_watcher.poll()

    def coordinate_bodies(self, address: int) -> list[dict[str, Any]]:
        """Read body names and landing evidence for the coordinates dialog, without computing markets."""
        conn = self._read()
        try:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT body_name, body_class, distance_ls, mining_locations, landable FROM bodies"
                    " WHERE system_address = ? AND body_name IS NOT NULL"
                    " ORDER BY lower(body_name), body_name",
                    (int(address),),
                )
            ]
        finally:
            conn.close()

    def ground_view(self, address: int) -> dict[str, Any]:
        """Les emplacements d'extraction au sol d'un système : ses corps (leur nombre d'emplacements, ceux où tu as noté
        ou récolté quelque chose ; D229 : leur type, les minerais possibles pour ce type, ceux vus, ce que le score
        lit), les emplacements notés, les récoltes positionnées, les gisements notés et les captures à qualifier, les
        sorties numérotées (`emerit.ground`) ; (D232) les lettres gardées de ses gisements, le prix moyen galactique des
        marchandises ; (D236) les autres corps posables du système (`others`, au choix de la facette sans attendre leurs
        emplacements) et le meilleur prix de vente de chaque marchandise dans le système (`system_prices`), celui de la
        facette « Marchés » (D241, `markets.best_sell_prices`)."""
        conn = self._read()
        try:
            bodies = conn.execute(
                "SELECT b.body_name,b.mining_locations,b.mining_locations_at,b.mining_locations_source,"
                " b.body_class,b.distance_ls,b.landable,"
                " v.kind,v.intensity,v.observed_at,v.source FROM bodies b"
                " LEFT JOIN body_volcanism v USING(system_address,body_id)"
                " WHERE b.system_address=? AND b.body_name IS NOT NULL",
                (int(address),),
            ).fetchall()
            spots = [dict(row) for row in repo.ground_spots(conn, int(address))]
            samples = [dict(row) for row in repo.ground_samples(conn, int(address))]
            deposits = [dict(row) for row in repo.ground_deposits(conn, int(address))]
            sorties = [dict(row) for row in repo.ground_sorties(conn, int(address))]
            letters = [dict(row) for row in repo.ground_letters(conn, int(address))]
            seen = candidate_engine.ground_seen_by_body(conn, int(address))
            means = candidate_engine.price_means(conn, self.rules)
            landable = [row for row in bodies if row["landable"] == 1]
            # le meilleur prix du système tel que la facette « Marchés » le retient : une station qui achète, ton pad,
            # un marché ouvert, un relevé frais (D241)
            name = conn.execute("SELECT name FROM systems WHERE system_address = ?", (int(address),)).fetchone()
            system_name = str(name[0]) if name is not None and name[0] else None
            excluded = self._markets_excluded(conn, int(address))  # les marchés que tu en as écartés (D243)
            system_prices = markets_engine.best_sell_prices(
                conn,
                int(address),
                system_name,
                now=self.clock(),
                max_age_hours=self.settings.market_max_age_hours,
                required_pad=self.settings.required_pad,
                excluded=excluded,
            )
            # leurs noms, que la facette « Au sol » dit là où elle range ses minerais par ce meilleur prix
            found = markets_engine.system_markets(conn, int(address), system_name)[0] if excluded else []
            excluded_names = sorted((m.name for m in found if m.market_id in excluded), key=str.casefold)
        finally:
            conn.close()
        counts: dict[str, int] = {}
        classes: dict[str, str | None] = {}
        geology: dict[str, dict[str, Any]] = {}
        for row in bodies:
            name = str(row["body_name"])
            classes[name] = terms.canonical("body_class", row["body_class"]) if row["body_class"] else None
            facts = geology.setdefault(name, {})
            if row["mining_locations"] is not None:
                facts["signals"] = {"observed_at": row["mining_locations_at"], "source": row["mining_locations_source"]}
            if row["kind"]:
                facts["volcanism"] = {key: row[key] for key in ("kind", "intensity", "observed_at", "source")}
                for survey in self.rules.prospecting:
                    if (
                        row["landable"] == 1
                        and (row["mining_locations"] or 0) > 0
                        and survey.body_class == classes[name]
                        and survey.volcanism == row["kind"]
                        and self.rules.planetary_compatible(survey.commodity, classes[name])
                    ):
                        facts["survey"] = asdict(survey)
                        break
            if int(row["mining_locations"] or 0) > 0:
                counts[name] = int(row["mining_locations"] or 0)
        for row in (*spots, *samples, *deposits):
            counts.setdefault(str(row["body_name"]), 0)
        out = []
        for name in sorted(counts, key=str.casefold):
            klass = classes.get(name)
            possible = sorted(c for c, kinds in self.rules.planetary.items() if klass and klass in kinds)
            out.append(
                {
                    "name": name,
                    "locations": counts[name],
                    **geology.get(name, {}),
                    "class": klass,
                    "possible": possible,
                    "seen": sorted(seen.get(name.strip().lower(), set())),
                }
            )
        # Include other known landable bodies so an observation can be recorded before a specific site is identified.
        listed = set(counts)
        others = []
        for row in sorted(landable, key=lambda each: str(each["body_name"]).casefold()):
            name = str(row["body_name"])
            if name in listed:
                continue
            klass = terms.canonical("body_class", row["body_class"]) if row["body_class"] else None
            others.append(
                {
                    "name": name,
                    "locations": int(row["mining_locations"] or 0),
                    **geology.get(name, {}),
                    "class": klass,
                    "possible": sorted(c for c, kinds in self.rules.planetary.items() if klass and klass in kinds),
                    "seen": sorted(seen.get(name.strip().lower(), set())),
                    "distance_ls": row["distance_ls"],
                }
            )
        return {
            "address": int(address),
            "bodies": out,
            "others": others,
            # D236 : le meilleur prix de vente de chaque marchandise dans le système, et sa station ; la saisie et
            # l'en-tête rangent les minerais par lui (décision 25 : « le prix dans le système »)
            "system_prices": {c: {"price": price, "station": station} for c, (price, station) in system_prices.items()},
            "excluded_markets": excluded_names,  # D243 : les marchés écartés dans « Marchés », que ce prix oublie
            "spots": spots,
            "samples": samples,
            "deposits": deposits,
            "sorties": sorties,
            "letters": letters,
            # D232 : le prix moyen galactique des marchandises (`commodity_means`, à défaut la table mesurée des prix
            # par état, comme le score) ; l'en-tête d'un corps dit ses minerais du plus cher au moins cher
            "prices": {commodity: int(price) for commodity, price in means.items()},
        }

    def save_ground_spot(
        self,
        address: int,
        body: str,
        spot_id: int | None,
        number: int | None,
        latitude: float | None,
        longitude: float | None,
        deposits: Sequence[ground.Deposit],
        state: str | None,
        note: str | None,
    ) -> _WriteHandle:
        """Enregistre un emplacement noté (nouveau sans `spot_id`), puis prévient la fenêtre (évènement « ground »)."""
        now = iso_utc(self.clock())
        text = ground.deposits_json(deposits)

        def write(conn: sqlite3.Connection) -> None:
            if spot_id is not None:
                self._require_ground_spot(conn, address, spot_id, body)
            self._freeze_letters(conn, address, body)  # ce qui est montré garde ses lettres (D232)
            repo.save_ground_spot(
                conn, spot_id, int(address), body, number, latitude, longitude, text, state, note or None, now
            )
            self._freeze_letters(conn, address, body)

        return self._write("emplacement au sol", write, lambda: self._emit("ground", {"system_address": int(address)}))

    def delete_ground_spot(self, address: int, spot_id: int) -> _WriteHandle:
        def write(conn: sqlite3.Connection) -> None:
            self._require_ground_spot(conn, address, spot_id)
            self._freeze_letters(conn, address)
            repo.delete_ground_spot(conn, int(spot_id))
            self._freeze_letters(conn, address)

        return self._write("emplacement au sol", write, lambda: self._emit("ground", {"system_address": int(address)}))

    @staticmethod
    def _require_ground_spot(conn: sqlite3.Connection, address: int, spot_id: int, body: str | None = None) -> str:
        """Validate an edited identity inside the write transaction, including suspended drafts."""
        row = conn.execute("SELECT system_address, body_name FROM ground_spots WHERE id = ?", (spot_id,)).fetchone()
        if row is None or row["system_address"] != address or (body is not None and row["body_name"] != body):
            raise Refusal(N_("Cet emplacement n'existe plus sur ce corps."))
        return str(row["body_name"])

    @staticmethod
    def _require_ground_deposit(
        conn: sqlite3.Connection, address: int, deposit_id: int, body: str | None = None
    ) -> str:
        """A removed or foreign deposit cannot turn an update into a successful no-op."""
        row = conn.execute(
            "SELECT system_address, body_name FROM ground_deposits WHERE id = ?", (deposit_id,)
        ).fetchone()
        if row is None or row["system_address"] != address or (body is not None and row["body_name"] != body):
            raise Refusal(N_("Ce gisement n'existe plus sur ce corps."))
        return str(row["body_name"])

    def _freeze_letters(self, conn: sqlite3.Connection, address: int, body: str | None = None) -> None:
        """Les lettres des gisements d'un corps (de tous ceux du système) gardées en base, calculées comme la facette
        les montre (D232) : une saisie l'appelle avant son écriture (ce qui est montré garde sa lettre) et après (ce
        qu'elle ajoute prend la suivante)."""
        rhino = self.rules.rhino
        repo.freeze_ground_letters(
            conn, int(address), body, rhino.deposit_radius_m, rhino.rig_range_m, iso_utc(self.clock())
        )

    def save_ground_deposit(
        self,
        address: int,
        body: str,
        deposit_id: int | None,
        spot_id: int | None,
        latitude: float,
        longitude: float,
        commodity: str | None,
        state: str | None,
        note: str | None,
    ) -> _WriteHandle:
        """Enregistre un gisement noté (D229 : « + Gisement », « Noter ici », une capture qualifiée ; nouveau sans
        `deposit_id`), puis prévient la fenêtre (évènement « ground »). Ni taille (D242) ni nombre (décision 52)."""
        now = iso_utc(self.clock())

        def write(conn: sqlite3.Connection) -> None:
            if deposit_id is not None:
                self._require_ground_deposit(conn, address, deposit_id, body)
            if spot_id is not None:
                self._require_ground_spot(conn, address, spot_id, body)
            # ce qui est montré garde sa lettre ; le gisement enregistré (une capture qualifiée) a la suivante (D232)
            self._freeze_letters(conn, address, body)
            repo.save_ground_deposit(
                conn,
                deposit_id,
                int(address),
                body,
                spot_id,
                float(latitude),
                float(longitude),
                commodity or None,
                state if state in ground.STATES else None,
                note or None,
                now,
            )
            self._freeze_letters(conn, address, body)

        return self._write("gisement au sol", write, lambda: self._emit("ground", {"system_address": int(address)}))

    def set_ground_capture_separate(
        self, address: int, body: str, capture_id: int, created_at: str | None, separate: bool
    ) -> _WriteHandle:
        """Change screenshot matching only on an explicit click, validating its full identity in the transaction."""

        def write(conn: sqlite3.Connection) -> None:
            self._require_ground_deposit(conn, address, capture_id, body)
            row = conn.execute(
                "SELECT source, commodity, created_at FROM ground_deposits WHERE id = ?", (capture_id,)
            ).fetchone()
            if row["source"] != ground.SCREENSHOT or row["commodity"] is not None or row["created_at"] != created_at:
                raise Refusal(N_("Cette capture n'est plus disponible pour ce rapprochement."))
            repo.set_ground_capture_separate(conn, capture_id, separate)

        return self._write("capture F10", write, lambda: self._emit("ground", {"system_address": int(address)}))

    def delete_ground_deposit(self, address: int, deposit_id: int) -> _WriteHandle:
        """Retire un gisement noté, ou une capture qui ne sert pas (« c'est le même » : un gisement de tes récoltes) ;
        sa lettre n'est jamais redonnée (D232)."""

        def write(conn: sqlite3.Connection) -> None:
            self._require_ground_deposit(conn, address, deposit_id)
            self._freeze_letters(conn, address)
            repo.delete_ground_deposit(conn, int(deposit_id))
            self._freeze_letters(conn, address)

        return self._write("gisement au sol", write, lambda: self._emit("ground", {"system_address": int(address)}))

    def merge_ground_capture(self, address: int, capture_id: int, into_id: int) -> _WriteHandle:
        """« Mettre à jour » (D229) : le gisement noté prend la position de la capture, qui s'efface ; il garde sa
        lettre (D232)."""
        now = iso_utc(self.clock())

        def write(conn: sqlite3.Connection) -> None:
            body = self._require_ground_deposit(conn, address, capture_id)
            self._require_ground_deposit(conn, address, into_id, body)
            self._freeze_letters(conn, address)
            repo.merge_ground_capture(conn, int(capture_id), int(into_id), now)
            self._freeze_letters(conn, address)

        return self._write("gisement au sol", write, lambda: self._emit("ground", {"system_address": int(address)}))

    def _rig_recovery_scope(self, status: SurfaceStatus | None = None) -> tuple[int, str, str] | None:
        """Identify the current mining sortie without inferring deployed equipment."""
        status = status if status is not None else self.surface_status()
        sortie = self.live.sortie()
        if (
            status is None
            or status.vehicle != "srv"
            or not status.body
            or sortie is None
            or sortie.get("system_address") is None
            or not sortie.get("launched_at")
            or not self.rules.rhino.mines(sortie.get("vehicle"))
        ):
            return None
        return int(sortie["system_address"]), status.body, str(sortie["launched_at"])

    @staticmethod
    def _rig_recovery_cutoff(conn: sqlite3.Connection, scope: tuple[int, str, str]) -> str | None:
        """Read a confirmed recovery only for its original system, body and sortie."""
        try:
            data = json.loads(repo.get_meta(conn, ground.RIG_RECOVERY_META_KEY) or "null")
            if (
                not isinstance(data, dict)
                or data.get("system_address") != scope[0]
                or str(data.get("body") or "").casefold() != scope[1].casefold()
                or data.get("launched_at") != scope[2]
                or not isinstance(data.get("cutoff_at"), str)
            ):
                return None
            cutoff = data["cutoff_at"]
            return cutoff if parse_timestamp(cutoff) >= parse_timestamp(scope[2]) else None
        except (TypeError, ValueError):
            return None

    def _rig_recovery_changed(self, address: int) -> None:
        """Publish a recovery change after its transaction commits."""
        with self._rigs_lock:
            self._rigs = None
        self._emit("ground", {"system_address": address, "rig_recovery": True})
        self._emit("live", self.with_rig_recovery(self.live.snapshot(self.clock())))

    def mark_rigs_recovered(self) -> bool:
        """Queue confirmation that all rigs were recovered; return whether the request was accepted.

        Display state changes only after commit. Historical samples remain intact and later harvests
        establish new estimated rig positions. In synchronous mode a failed write raises normally.
        """
        scope = self._rig_recovery_scope()
        if scope is None or not self._sortie_rigs(*scope):
            return False
        address, body, launched_at = scope
        data = {"system_address": address, "body": body, "launched_at": launched_at, "cutoff_at": iso_utc(self.clock())}

        def write(conn: sqlite3.Connection) -> None:
            repo.set_meta(conn, ground.RIG_RECOVERY_META_KEY, json.dumps(data))

        self._write(i18n.tr("Foreuses relevées"), write, lambda: self._rig_recovery_changed(address))
        return True

    def undo_rigs_recovered(self) -> bool:
        """Queue reversal of the active recovery confirmation, without changing any harvest."""
        scope = self._rig_recovery_scope()
        if scope is None or not self.rigs_recovered():
            return False
        address = scope[0]
        conn = self._read()
        try:
            expected = self._rig_recovery_cutoff(conn, scope)
        finally:
            conn.close()
        if expected is None:
            return False

        def write(conn: sqlite3.Connection) -> None:
            if self._rig_recovery_cutoff(conn, scope) != expected:
                return
            # A harvest can arrive while the request waits in the write queue. Restoring older
            # positions at that point would resurrect rigs that the player already recovered.
            if any(
                row["reason"] == "harvest" and parse_timestamp(str(row["at"])) > parse_timestamp(expected)
                for row in repo.ground_samples(conn, address, scope[1])
            ):
                return
            snapshot = self.live.snapshot(self.clock())
            last = (snapshot.get("session") or {}).get("last_mining_at")
            if (
                snapshot.get("system_address") == address
                and (snapshot.get("vehicle") or {}).get("launched_at") == scope[2]
                and last
                and parse_timestamp(str(last)) > parse_timestamp(expected)
            ):
                return
            repo.delete_meta(conn, ground.RIG_RECOVERY_META_KEY)

        self._write(i18n.tr("Foreuses relevées"), write, lambda: self._rig_recovery_changed(address))
        return True

    def with_rig_recovery(self, live_state: Mapping[str, Any]) -> dict[str, Any]:
        """Copy live presentation state, applying a committed recovery without rewriting its history."""
        result = dict(live_state)
        vehicle = live_state.get("vehicle")
        scope = self._rig_recovery_scope()
        if (
            not isinstance(vehicle, Mapping)
            or scope is None
            or live_state.get("system_address") != scope[0]
            or vehicle.get("launched_at") != scope[2]
        ):
            return result
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return result
        try:
            cutoff = self._rig_recovery_cutoff(conn, scope)
        finally:
            conn.close()
        if cutoff is None:
            return result
        drills = self._sortie_rigs(*scope)
        last = (live_state.get("session") or {}).get("last_mining_at")
        newer_harvest = bool(last and parse_timestamp(str(last)) > parse_timestamp(cutoff))
        recovered = not drills and not newer_harvest
        result["vehicle"] = {
            **vehicle,
            "rigs": 0 if recovered else len(drills) or None,
            "rigs_recovered": recovered,
        }
        return result

    def rigs_recovered(self) -> bool:
        """Whether the current sortie's recovery is still uncontradicted by a later harvest."""
        state = self.with_rig_recovery(self.live.snapshot(self.clock()))
        return bool((state.get("vehicle") or {}).get("rigs_recovered"))

    def rig_range(self, status: SurfaceStatus | None = None) -> ground.RigRange | None:
        """Estimate current rig distances from located harvests after any confirmed recovery.

        Deployment and pickup are not journaled. A range remains an estimate until the player
        confirms recovery or the sortie ends; no range exists without a located harvest.
        """
        status = status if status is not None else self.surface_status()
        if status is None or status.vehicle != "srv" or not guide.located(status) or not status.body:
            return None
        sortie = self.live.sortie()
        if sortie is None or sortie.get("system_address") is None or not sortie.get("launched_at"):
            return None
        drills = self._sortie_rigs(int(sortie["system_address"]), status.body, str(sortie["launched_at"]))
        return ground.rig_range(
            [head for head, _last in drills],
            float(status.latitude),  # type: ignore[arg-type]
            float(status.longitude),  # type: ignore[arg-type]
            status.radius,
            self.rules.rhino,
            [last for _head, last in drills],
        )

    def _sortie_rigs(self, address: int, body: str, launched_at: str) -> list[tuple[ground.Sample, str]]:
        """Read estimated rig positions for the sortie, excluding harvests through a recovery cutoff.

        The committed cutoff is part of the cache key, so a concurrent read cannot retain a stale
        estimate after confirmation. Historical samples are never modified.
        """
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return []
        try:
            cutoff = self._rig_recovery_cutoff(conn, (address, body, launched_at))
            key = (address, body, launched_at, cutoff)
            now = time.monotonic()
            with self._rigs_lock:
                cached = self._rigs
                if cached is not None and cached[0] == key and now - cached[1] < RIGS_FRESH_SECONDS:
                    return cached[2]
            rows = [dict(row) for row in repo.ground_samples(conn, address, body)]
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        samples = [
            ground.sample_from_row(row)
            for row in rows
            if row["reason"] == "harvest"
            and str(row["at"]) >= launched_at
            and (cutoff is None or parse_timestamp(str(row["at"])) > parse_timestamp(cutoff))
        ]
        drills = ground.posed_drills(samples, None, carried=self.rules.rhino.max_rigs)
        with self._rigs_lock:
            self._rigs = (key, now, drills)
        return drills

    # --- guidage au sol ------------------------------------------------------

    def route(self) -> guide.Route:
        """L'itinéraire du guidage au sol, lu dans la méta `ground:route` à la première demande ; vide sans base."""
        with self._route_lock:
            if self._route is not None:
                return self._route
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return guide.Route()  # pas encore de base : relu à la demande suivante
        try:
            text = repo.get_meta(conn, guide.ROUTE_META_KEY)
        except sqlite3.Error:
            log.warning("itinéraire au sol illisible", exc_info=True)
            text = None
        finally:
            conn.close()
        loaded = guide.Route.from_json(text)
        with self._route_lock:
            if self._route is None:
                self._route = loaded
            return self._route

    def _set_route(self, route: guide.Route, reason: str = "changed") -> guide.Route:
        """Le nouvel itinéraire : gardé en mémoire (il fait foi), mémorisé dans la méta `ground:route` par le fil des
        écritures de la fenêtre, puis l'évènement « guide » : la barre, la mini-boussole, les éditeurs et les tableaux
        se remettent à jour ensemble."""
        with self._route_lock:
            previous = self._route
            self._route = route
        text = route.as_json()
        if previous is None or previous.as_json() != text:
            try:
                self._write("itinéraire au sol", lambda conn: repo.set_meta(conn, guide.ROUTE_META_KEY, text))
            except Exception:  # noqa: BLE001 - l'itinéraire en mémoire continue ; l'erreur va au journal
                log.warning("itinéraire au sol non mémorisé", exc_info=True)
        self._emit("guide", {"reason": reason, "current": route.current, "steps": len(route.steps)})
        return route

    def go_to(self, target: guide.Step) -> guide.Step:
        """« ➤ Y aller » : le point devient l'étape en cours (un détour quand un itinéraire est en cours)."""
        route, step = guide.go_to(self.route(), target)
        self._arrival = None
        self._set_route(route)
        return step

    def add_to_route(self, target: guide.Step) -> tuple[guide.Step, bool]:
        """« + Ajouter à l'itinéraire » : le point à la fin ; déjà présent, son étape (vrai en second), sans doublon."""
        route, step, already = guide.add(self.route(), target)
        if not already:
            self._set_route(route)
        return step, already

    def add_steps(self, targets: Sequence[guide.Step]) -> list[guide.Step]:
        """« + Tous les emplacements à exploiter » : les points à la fin, sans doublon ; les étapes ajoutées."""
        route, added = guide.add_many(self.route(), targets)
        if added:
            self._set_route(route)
        return added

    def move_step(self, key: int, to_index: int) -> None:
        """Une étape non atteinte à une autre place (glisser-déposer) ; le guidage suit l'ordre aussitôt."""
        self._change_route(guide.move(self.route(), int(key), int(to_index)))

    def move_step_by(self, key: int, delta: int) -> None:
        """↑ ↓, Alt+↑ / Alt+↓."""
        self._change_route(guide.move_by(self.route(), int(key), int(delta)))

    def remove_step(self, key: int) -> None:
        self._change_route(guide.remove(self.route(), int(key)))

    def reverse_route(self) -> None:
        self._change_route(guide.reverse(self.route()))

    def clear_route(self) -> None:
        self._arrival = None
        self._change_route(guide.clear(self.route()))

    def restart_route(self) -> None:
        self._arrival = None
        self._change_route(guide.restart(self.route()))

    def start_route(self) -> None:
        """« Démarrer » ou « Reprendre »."""
        self._change_route(guide.start(self.route()))

    def stop_guide(self) -> None:
        """✕ : le guidage s'arrête, l'itinéraire reste."""
        self._arrival = None
        self._change_route(guide.stop(self.route()))

    def next_step(self) -> None:
        """« Suivant ▸ » : l'étape en cours sautée, elle reste non atteinte."""
        self._arrival = None
        self._change_route(guide.skip(self.route()))

    def set_current_step(self, key: int) -> None:
        """« Aller ici » (double-clic sur une étape de l'éditeur)."""
        self._arrival = None
        self._change_route(guide.set_current(self.route(), int(key)))

    def optimise_route(self, radius: float | None = None) -> guide.Route:
        """« Optimiser l'ordre » depuis ta position ; `radius` : le rayon du corps quand ni ta lecture ni les étapes ne
        le disent (la facette « Au sol » le tient de tes récoltes). L'ordre d'avant reste pour « Annuler »."""
        known = (lambda _body: radius) if radius else None
        status = self.surface_status()
        context = self._guidance_context(status)
        return self._set_route(
            guide.optimise(
                self.route(),
                status if context["position_compatible"] else None,
                known,
                system_address=context["system_address"],
            )
        )

    def undo_optimise(self) -> None:
        self._change_route(guide.undo_optimise(self.route()))

    def _change_route(self, route: guide.Route) -> None:
        current = self.route()
        if route is not current:
            self._set_route(route)

    def refresh_route_spots(self, body: str, spots: Sequence[ground.Spot]) -> None:
        """La facette « Au sol » vient de lire les emplacements notés d'un corps : les étapes qui en sont prennent leur
        numéro, leurs minerais et leur position d'aujourd'hui (un emplacement modifié depuis son ajout). Sans évènement
        quand rien ne change."""
        route = self.route()
        by_id = {spot.id: spot for spot in spots if spot.id is not None and spot.body == body}
        steps = []
        changed = False
        for step in route.steps:
            spot = by_id.get(step.spot_id) if step.spot_id is not None and step.body == body else None
            if spot is not None and spot.located:
                fresh = replace(
                    step,
                    number=spot.number,
                    latitude=float(spot.latitude),  # type: ignore[arg-type]
                    longitude=float(spot.longitude),  # type: ignore[arg-type]
                    deposits=tuple(d.commodity for d in spot.deposits),
                )
                changed = changed or fresh != step
                step = fresh
            steps.append(step)
        if changed:
            self._set_route(replace(route, steps=tuple(steps)))

    def guidance_view(self) -> guide.GuideView:
        """Le guidage à cet instant, sur la dernière lecture de ta position (rien ne change) ; dans le Rhino, la portée
        de tes foreuses (D229)."""
        status = self.surface_status()
        shown = guide.view(
            self.route(), status, self._trail, self.clock(), self._arrival, **self._guidance_context(status)
        )
        return self._with_rigs(shown, status)

    def _guidance_context(self, status: SurfaceStatus | None) -> dict[str, Any]:
        """Keep the reading's age while preventing an older visit from guiding in the current system."""
        live = self.live.snapshot(self.clock())
        address = live.get("system_address")
        if not isinstance(address, int) or isinstance(address, bool):
            address = None
        return {
            "system_address": address,
            "position_compatible": address is None or guide.position_system_address(status, live) == address,
        }

    def _with_rigs(self, shown: guide.GuideView, status: SurfaceStatus | None) -> guide.GuideView:
        """La vue du guidage avec la portée de tes foreuses, quand elle se dit (la barre la montre pendant un
        guidage)."""
        if shown.state == guide.OFF or not shown.position_compatible:
            return shown
        try:
            rigs = self.rig_range(status)
        except Exception:  # noqa: BLE001 - la portée n'est qu'une aide : le guidage continue sans elle
            log.debug("portée des foreuses illisible", exc_info=True)
            rigs = None
        return replace(shown, rigs=rigs) if rigs is not None else shown

    def guidance_tick(self) -> guide.GuideView:
        """À la seconde, pendant un guidage ou un éditeur d'itinéraire montré : relit ta position, garde tes dernières
        lectures (ta vitesse) et, arrivé sur une lecture fraîche, marque l'étape atteinte et passe seul à la suivante
        non atteinte (l'enchaînement : évènement « guide »)."""
        status = self.surface_status()
        self._trail = guide.trail_with(self._trail, status)
        now = self.clock()
        route = self.route()
        context = self._guidance_context(status)
        shown = guide.view(route, status, self._trail, now, self._arrival, **context)
        if shown.arrival_due and shown.guidance is not None and shown.step is not None:
            distance = shown.guidance.distance
            route, following = guide.arrive(route, distance)
            reached = route.get(shown.step.key) or replace(shown.step, reached=True, arrived_m=distance)
            self._arrival = guide.Arrival(reached, now, following.key if following is not None else None)
            self._set_route(route, "arrived")
            shown = guide.view(route, status, self._trail, now, self._arrival, **context)
        return self._with_rigs(shown, status)

    def nearest_workable_spot(self, address: int) -> dict[str, Any] | None:
        """L'emplacement à exploiter le plus proche de toi sur le corps où tu es, dans ce système (la ligne « Session
        de minage » de l'écran Ici) : l'emplacement, sa distance, le rayon du corps ; None ailleurs ou sans base."""
        status = self.surface_status()
        if status is None or not guide.located(status):
            return None
        try:
            conn = self._read()
        except (FileNotFoundError, sqlite3.Error):
            return None
        try:
            rows = repo.ground_spots(conn, int(address), status.body)
        except sqlite3.Error:
            return None
        finally:
            conn.close()
        found = guide.nearest_workable([ground.spot_from_row(dict(row)) for row in rows], status)
        if found is None:
            return None
        spot, distance = found
        return {"system_address": int(address), "spot": spot, "distance": distance, "radius": status.radius}

    def strategy_table(self, kind: str) -> dict[str, Any]:
        """Page d'une synthèse de l'onglet Stratégie : au tick, ta puissance, la faction suivie, tes cibles."""
        prefs = self.strategy_prefs()
        conn = self._read()
        try:
            stamp = market_selection.load(conn).stamp
            data = strategy_engine.table(
                conn, self.rules, prefs, kind, self.clock(), view=self._current_strategy_view(conn)
            )
            if market_selection.load(conn).stamp != stamp:
                raise candidate_engine.CandidateSelectionChanged("Market selection changed during strategy table")
            data["market_selection_stamp"] = stamp
            return data
        finally:
            conn.close()

    def strategy_faction_names(self) -> list[str]:
        """Factions connues dans la zone suivie (à défaut, dans les systèmes de ta puissance), pour la saisie."""
        conn = self._read()
        try:
            zone = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'tracked_zone'")
            if zone.fetchone() is not None and conn.execute("SELECT 1 FROM tracked_zone LIMIT 1").fetchone():
                rows = conn.execute(
                    "SELECT DISTINCT faction FROM system_factions WHERE system_address IN"
                    " (SELECT system_address FROM tracked_zone)"
                )
            else:
                rows = conn.execute(
                    "SELECT DISTINCT faction FROM system_factions WHERE system_address IN"
                    " (SELECT system_address FROM systems WHERE controlling_power = ?)",
                    (self.settings.power,),
                )
            return sorted({str(row[0]) for row in rows}, key=str.casefold)
        finally:
            conn.close()

    def _resume_archive_zone(self, request):
        due, trigger = request
        self._request_safely("history", trigger, max(timedelta(0), due - self.clock()))

    def _schedule_archive_zone(self, trigger):
        self._request_safely("history", trigger, timedelta(seconds=archive_zones.ZONE_DELAYS[trigger]))

    def set_strategy_faction(self, name: str) -> None:
        """Faction suivie par l'onglet Stratégie (vide : celle de ton escadron). Mémorisée ; la tâche d'historique
        étend la zone suivie à ses systèmes et les rattrape."""
        value = (name or "").strip()

        def after() -> None:
            self._schedule_archive_zone(archive_zones.FOLLOWED_FACTION)
            self._emit("strategy", {"faction": value})

        def write(conn):
            repo.set_meta(conn, strategy_engine.FACTION_META_KEY, value)
            archive_zones.request_check(conn, archive_zones.FOLLOWED_FACTION, self.clock())

        self._write("faction suivie", write, after)

    def set_strategy_filters(self, radius_ly: float | None, window_hours: int) -> None:
        """Rayon d'action (al autour du départ, None = partout) et fenêtre de la déstabilisation récente, mémorisés."""
        if window_hours not in self.rules.strategy.windows_hours:
            raise ValueError(f"fenêtre inconnue : {window_hours} h")
        radius = radius_ly if radius_ly and radius_ly > 0 else None
        value = json.dumps({"radius_ly": radius, "window_hours": window_hours})
        self._write(
            "filtres de la stratégie", lambda conn: repo.set_meta(conn, strategy_engine.FILTERS_META_KEY, value)
        )

    def target_system(self, name: str, kind: str | None, address: int | None = None) -> tuple[int, str]:
        """Fait d'un système connu localement une cible d'escadron (`kind="squad"`, partagée dans les messages Discord
        Powerplay) ou perso (`"perso"`, jamais partagée), ou le retire des cibles (`None`) : une cible est toujours
        montrée, relevée en priorité par la tâche Powerplay et suivie par l'historique des factions, où qu'elle soit
        (décision D157). Renvoie (adresse, nom)."""
        if kind is not None and kind not in repo.SYSTEM_TARGET_KINDS:
            raise ValueError(f"sorte de cible inconnue : {kind}")
        if address is None:
            conn = self._read()
            try:
                found = views.resolve_local(conn, name.strip())
            finally:
                conn.close()
            if found is None:
                raise Refusal(N_("système inconnu localement : {0}"), name)
            address, name = found
        moment = iso_utc(self.clock())
        label = name.strip() or str(address)

        def write(conn: sqlite3.Connection) -> None:
            if kind is None:
                for each in repo.SYSTEM_TARGET_KINDS:
                    repo.set_strategy_target(conn, each, str(address), label, moment, active=False)
            else:
                repo.set_strategy_target(conn, kind, str(address), label, moment, system_address=int(address))
            archive_zones.request_check(conn, archive_zones.SYSTEM_TARGET, self.clock())

        def after() -> None:
            if kind is not None:
                self._request_safely("powerplay", "cible", timedelta(seconds=5))
            self._schedule_archive_zone(archive_zones.SYSTEM_TARGET)
            self._emit("strategy", {"system_address": address, "target": kind})

        self._write("cible système" if kind else "cible retirée", write, after)
        return int(address), label

    def target_power(self, power: str, targeted: bool = True, *, track: bool = False) -> str:
        """Cible (ou ne cible plus) une puissance : les listes d'attaque s'y tiennent. `track` suit aussi l'historique
        de sa zone (archives EDDN) : la fenêtre ne le passe qu'après ta confirmation (décision D149)."""
        name = str(canonical_power(power) or power).strip()
        if name not in self.rules.headquarters:
            raise ValueError(f"puissance inconnue : {power}")
        if name == self.settings.power and targeted:
            raise ValueError("ta propre puissance ne se cible pas")
        moment = iso_utc(self.clock())

        def write(conn: sqlite3.Connection) -> None:
            repo.set_strategy_target(conn, "power", name, name, moment, active=targeted)
            if track and targeted:
                repo.set_tracked_power(conn, name, "confirmed", True, moment)
                archive_zones.request_check(conn, archive_zones.TRACKED_POWER, self.clock())

        def after() -> None:
            if track and targeted:
                self._schedule_archive_zone(archive_zones.TRACKED_POWER)
            self._emit("strategy", {"power": name, "targeted": targeted})

        self._write("puissance ciblée" if targeted else "puissance retirée", write, after)
        return name
