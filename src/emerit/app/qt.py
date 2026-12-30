# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""Interface Qt d'Emerit : les écrans Ici, Destinations, Stratégie, Bilan, Sessions de minage, Règles, Collecte et
Réglages.

La fenêtre héberge le moteur (`AppEngine`) : ouvrir Emerit, c'est collecter, mettre à jour les tables et
suivre la partie ; la fermer arrête tout proprement. Aucune socket d'écoute, aucun contenu distant.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import html
import itertools
import json
import logging
import math
import os
import sqlite3
import struct
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import wraps
from importlib import resources
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QMargins,
    QObject,
    QPoint,
    QRect,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QVBoxLayout,
    QWidget,
)

from emerit import (
    PROJECT_URL,
    SOURCE_URL,
    __version__,
    alerts,
    build_info,
    combat_present,
    contribution,
    i18n,
    market_selection,
    outings,
    profile,
    rank_prose,
    rare_nearby,
    rare_nearby_registry,
    sheet,
    ship_role_reader,
    terms,
    update,
)
from emerit.app import (
    bgs_goals_qt,
    collection_log,
    destinations_qt,
    destinations_view,
    frame_qt,
    frame_view,
    guide_qt,
    local_ranking_store,
    lock,
    mineral_search_qt,
    nav_qt,
    navigation,
    navigation_trace,
    pins_qt,
    present,
    ranking_diagnostics,
    rare_nearby_qt,
    restart,
    sheet_cache,
    squad_qt,
    strategy_qt,
    system_menu,
    tab_workspace,
    theme,
    welcome_qt,
)
from emerit.app.collection_health_qt import CollectionHealthMixin, CollectionHealthPanel
from emerit.app.collection_jobs_qt import CollectionJobDetail, CollectionJobsMixin, CollectionJobsTable
from emerit.app.collection_log_qt import CollectionLogMixin, CollectionLogPanel
from emerit.app.engine import (
    CACHE_JOURNAL_DOMAINS,
    CACHE_JOURNAL_HINT_MAX,
    AppEngine,
    RankingReadBusy,
    RoleEditorReadFailure,
    optional_ranking_read,
)
from emerit.app.first_launch import OPENING_ACTIONS
from emerit.app.fit import (
    ELIDED_MIN_CHARS,
    FLOW_SHRINK,
    ElidedLabel,
    ElidingDelegate,
    FlowLayout,
    WrapLabel,
    WrappingWidget,
    client_area,
    fit_contents,
    fit_rect,
    fit_widths,
    geometry_blob_ok,
    initial_rect,
    install_text_tips,
    pair,
    screen_for,
    show_placeholder,
    term_tips,
)
from emerit.app.rules_find_qt import RulesFindMixin
from emerit.app.rules_qt import RulesDocumentMixin
from emerit.app.settings_qt import SettingsMixin, show_update_history
from emerit.app.settings_view import GAME_TERMS_TIP as GAME_TERMS_TIP
from emerit.app.settings_view import LANGUAGE_TIP as LANGUAGE_TIP
from emerit.app.ship_roles_qt import VehicleChoice
from emerit.app.system_sheet import SystemSheet
from emerit.bgs import state_key, state_label
from emerit.catalog import PAD_RANK
from emerit.config import Settings
from emerit.i18n import N_, Nn_, tr
from emerit.powerplay import cycle_id, iso_utc, parse_timestamp
from emerit.rare_plan_hint import NearbyReference
from emerit.rules import (
    MINING_ACTIVITY,
    PENALTY_LEVELS,
)
from emerit.storage import db, repo

log = logging.getLogger(__name__)
REFRESH_MS = 5000
PAGE_AGE_FILTER_REFRESH = timedelta(minutes=5)
GROUND_SETTLE_MS = 1500  # un lot de journaux qui touche le sol : la facette « Au sol » attend que l'écrivain le valide
# Refresh ages on the clock; position, derivation, ranking and other relevant events refresh the sheet immediately.
GUIDE_CLOCK_SECONDS = 60.0
# l'infobulle de la pastille « Stratégie •N » : le compte et l'heure du tableau de bord qui l'a donné
STRATEGY_BADGE_TIP = Nn_(
    "{0} système à défendre avant le tick (tableau de bord de {1})",
    "{0} systèmes à défendre avant le tick (tableau de bord de {1})",
)
# tâches dont la fin change ce que le bandeau de contexte lit en base (l'état du système où tu es, tes mérites) ; et
# celles qui apportent des systèmes en nombre : la liste de la recherche se relit après elles
CONTEXT_JOBS = frozenset({"rescan", "derive", "powerplay", "enrich", "history", "sites", "factions"})
NAMES_JOBS = frozenset({"rescan", "powerplay", "history", "sites"})
NOT_MINE = "__not_mine__"  # valeur du filtre « toutes les puissances sauf la mienne »
# les réglages du périmètre Discord (décision 8) : actifs même alertes décochées, ils valent aussi pour la synthèse et
# le rapport
# « un système fixe » choisi sans nom : le centre attend sa saisie ; quitté vide, le champ rend le centre gardé
VERIF_COLUMNS = 2  # les boutons de vérification des Destinations : C R / T E / V
# Décision 14 : l'écran d'ouverture peut changer une seule fois, dans les trente premières secondes, si tu n'as rien
# touché ; ensuite Emerit ne change plus d'écran de lui-même
OPENING_RECHECK_SECONDS = 30
FIRST_RANKING_RADIUS_LY = 25
OPENING_SETTLE_MS = 2000  # un lot de journaux arrivé : la réévaluation attend la fin de la rafale
# « rien touché » : aucun appui de souris (barre de titre et bords de la fenêtre compris : la glisser vers un autre
# écran, c'est cliquer), aucune touche, aucun tour de molette dans une fenêtre d'Emerit
OPENING_GESTURES = frozenset(
    {
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonDblClick,
        QEvent.Type.NonClientAreaMouseButtonPress,
        QEvent.Type.NonClientAreaMouseButtonDblClick,
        QEvent.Type.KeyPress,
        QEvent.Type.Wheel,
    }
)
QUIT_FLUSH_SECONDS = 2.0  # fin de session Windows : le processus est tué juste après, la géométrie s'écrit avant
# géométrie de la fenêtre et état des séparateurs, mémorisés à la fermeture (méta `ui:…`, décision 12)
GEOMETRY_KEY = "window_geometry"
SPLITTERS_KEY = "splitters"
HERE_NARROW_KEY = "here_stacked"  # dans SPLITTERS_KEY : l'écran Ici en fenêtre étroite, « À faire ici » au-dessus
# largeurs de colonnes des Destinations que tu as posées à la main (clé de colonne → pixels) ; les autres suivent le
# contenu à chaque table (l'ancienne liste `candidates_widths` figeait des largeurs par défaut de 100 px)
COLUMN_WIDTHS_KEY = "candidates_column_widths"
# colonnes des Destinations dont le texte peut se couper par « … » quand tout ne tient pas : texte entier en
# infobulle ; les chiffres, les sigles et les cases ne se coupent jamais
ELIDABLE_COLUMNS = frozenset(
    {"doing", "system", "power", "state", "bgs", "activity", "site", "hotspots", "overlap", "station", "status"}
    | {"notes", "ship"}
)
NOTES_MIN_WIDTH = 160  # la colonne des notes garde au moins cette largeur avant que les autres ne se coupent
ELIDED_SHARE = 0.8  # tant que la place le permet, une colonne coupée montre en entier cette part de ses cellules
# les colonnes d'étiquettes courtes, qui disent ce qu'est la ligne (le système, sa puissance, son état, l'effet et son
# bonus, le statut) : coupées au plus jusqu'à cette part, jamais jusqu'à l'en-tête. Les listes et les noms longs (site,
# hotspots, station, Hot+RES) rendent la place d'abord.
PROTECTED_COLUMNS = frozenset({"system", "power", "state", "bgs", "activity", "status"})
COLUMN_SAMPLE = 500  # cellules mesurées par colonne pour cette part : les premières lignes, celles qu'on lit
# le panneau de détail sous la table : sa hauteur de départ, et le séparateur qui la garde
DETAIL_HEIGHT = 200
DETAIL_OPEN_KEY = "candidates_detail_open"  # méta `ui:` : le panneau de détail déplié (« 1 ») ou replié (« 0 »)
COLUMNS_BUTTON_TIP = N_(
    "Les colonnes de la table, rangées en cinq groupes : coche ou décoche, ou prends un préréglage (Essentiel, Minage,"
    " Powerplay, Tout). Ton choix est gardé ; sans minage, ses colonnes restent masquées. Aussi au clic droit sur un"
    " en-tête."
)
VIEWS_TIP = N_(
    "Une vue réunit des filtres (sans la recherche par nom), un tri et des colonnes, sous un nom : les vues fournies,"
    " et les tiennes (« Enregistrer la vue… »). Retouchée, elle se dit « (modifiée) ». La première ligne de la table"
    " fait « Mieux ailleurs » de l'écran Ici, qui suit le filtre et le tri des Destinations : une vue le change aussi."
)
HIDDEN_SORT_WORDS = N_("{0} (masquée)")  # la puce d'un tri sur une colonne que tu as masquée
HIDDEN_SORT_TIP = N_("Sa colonne est masquée (« Colonnes ▾ ») : le tri reste.")
# menu du filtre RES, sous son étiquette « RES » : libellé (traduit à l'affichage, ou forme courte du terme du site
# pour un niveau : [Danger], [Riche]… ; `_term_tips` le réétiquette), valeur du filtre (la clé reste)
RES_FILTER_ITEMS: tuple[tuple[str | None, str | None], ...] = (
    (N_("tous"), None),
    (N_("connu"), "any"),
    (None, "res_hazardous"),
    (None, "res_high"),
    (None, "res_low"),
    (None, "res"),
)


class Bridge(QObject):
    """Fait passer les événements du moteur (threads de collecte) vers le thread de l'interface."""

    event = Signal(str, object)


# Closed diagnostic labels: neither received names nor payloads enter the log.
_VIEW_FAMILY_NAMES = ("choices", "system_names", "context", "guide", "sheet", "rare", "markets", "strategy", "other")
_VIEW_FAMILIES = {
    "view:choices": "choices",
    "view:system_names": "system_names",
    "view:context": "context",
    "view:committed_merits": "context",
    "view:guide": "guide",
    "view:consulted:guide": "guide",
    "view:side:guide": "guide",
    **{
        f"view:{prefix}{name}": "sheet"
        for prefix in ("", "consulted:", "side:")
        for name in (
            "guide_origin",
            "here",
            "here_gauge",
            "here_focus",
            "fleet",
            "combat",
            "bgs_consignes",
            "here_powerplay",
            "physical_rigs",
        )
    },
    **{
        f"view:{prefix}{name}": "rare"
        for prefix in ("", "consulted:", "side:")
        for name in ("rare_circuit", "rare_history_draft")
    },
    "view:rare_sellers:here": "rare",
    "view:rare_sellers:consulted": "rare",
    "view:rare_sellers:side": "rare",
    **{
        f"view:{prefix}{name}": "markets"
        for prefix in ("", "consulted:", "side:")
        for name in ("markets", "markets_around", "markets_selection")
    },
    **{
        f"view:{name}": "strategy"
        for name in ("strategy", "strategy_factions", "strategy_activity", "squad", "sessions")
    },
}


class _UIWork:
    """Aggregate outer GUI callback durations without inspecting their data."""

    CATEGORIES = ("view_table", "view_other", "engine_event", "frame", "header", "flush")

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.clock = clock
        self.active = False
        self.reset()

    def reset(self) -> None:
        """Discard a diagnostic window if its bookkeeping fails."""
        self.since: float | None = None
        self.values = {key: [0, 0.0, 0.0] for key in self.CATEGORIES}
        self.families = {key: [0, 0.0, 0.0] for key in _VIEW_FAMILY_NAMES}

    def record(self, category: str, started: float, finished: float, family: str | None = None) -> None:
        if self.since is None:
            self.since = started
        elapsed = max(0.0, finished - started)
        item = self.values[category]
        item[0] += 1
        item[1] += elapsed
        item[2] = max(item[2], elapsed)
        if category == "view_other":
            name = family if type(family) is str and family in self.families else "other"
            bucket = self.families[name]
            bucket[0] += 1
            bucket[1] += elapsed
            bucket[2] = max(bucket[2], elapsed)
        window = finished - self.since
        if window < 5.0:
            return
        values = self.values
        families = self.families
        self.since = finished
        self.values = {key: [0, 0.0, 0.0] for key in self.CATEGORIES}
        self.families = {key: [0, 0.0, 0.0] for key in _VIEW_FAMILY_NAMES}
        total = sum(item[1] for item in values.values())
        longest = max(item[2] for item in values.values())
        if longest < 0.250 and total < 1.0:
            return
        phases = " ".join(
            f"{key}={int(item[0])}/{round(item[1] * 1000)}/{round(item[2] * 1000)}" for key, item in values.items()
        )
        family_phases = " ".join(
            f"{key}={int(item[0])}/{round(item[1] * 1000)}/{round(item[2] * 1000)}" for key, item in families.items()
        )
        log.warning(
            "Slow UI callbacks: window_ms=%d total_ms=%d max_ms=%d phases=count/total_ms/max_ms %s "
            "view_families=count/total_ms/max_ms %s",
            round(window * 1000),
            round(total * 1000),
            round(longest * 1000),
            phases,
            family_phases,
        )


def _observe_ui_work(category: str) -> Callable:
    """Keep callback behaviour intact; nested callbacks belong to the outer one."""

    def decorate(callback: Callable) -> Callable:
        @wraps(callback)
        def observed(owner: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                state = getattr(owner, "_ui_work", None)
                if state is None:
                    state = owner._ui_work = _UIWork()
                nested = state.active
                started = None if nested else state.clock()
            except Exception:  # noqa: BLE001 - a diagnostic failure cannot suppress the callback
                return callback(owner, *args, **kwargs)
            if nested:
                return callback(owner, *args, **kwargs)
            code = category
            family = None
            if category == "engine_event":
                kind = args[0] if args else kwargs.get("kind")
                if type(kind) is str and kind.startswith("view:"):
                    code = "view_table" if kind in ("view:table", "view:table_first_paint") else "view_other"
                    if code == "view_other":
                        try:
                            family = _VIEW_FAMILIES.get(kind, "other") if len(kind) <= 128 else "other"
                        except Exception:  # noqa: BLE001 - classification is best effort
                            family = "other"
            state.active = True
            try:
                return callback(owner, *args, **kwargs)
            finally:
                state.active = False
                try:
                    if code == "view_other":
                        state.record(code, started, state.clock(), family)
                    else:
                        state.record(code, started, state.clock())
                except Exception:  # noqa: BLE001 - diagnostics must not change a callback's result or exception
                    try:
                        state.reset()
                    except Exception:  # noqa: BLE001 - even a failed reset is only diagnostic
                        pass

        return observed

    return decorate


_HISTORICAL_READ_REASONS = frozenset(
    {
        "role_source_changed",
        "role_source_unstable",
        "role_source_incomplete",
        "role_document_unavailable",
        "owner_generation_changed",
        "origin_changed",
        "role_context_changed",
        "context_changed",
        "head_changed",
        "head_proof_changed",
        "head_unavailable",
        "missing_provenance",
        "invalid_provenance",
        "unsupported_projection",
        "unqualified",
        "source_changed",
        "read_failed",
        "historical_reference_unknown",
        "activity_context_changed",
        "origin_closed_or_changed",
        "ranking_is_dated",
        "read_error",
        "unknown",
    }
)


def _table_read_reason(error: object) -> str:
    """Keep diagnostic keys closed even when an exception contains private data."""
    if isinstance(error, ship_role_reader.RoleReadFailure) and len(error.args) == 1:
        value = error.args[0]
        return value if type(value) is str and value in _HISTORICAL_READ_REASONS else "read_error"
    return error if type(error) is str and error in _HISTORICAL_READ_REASONS else "read_error"


def _destination_progress(window: MainWindow, job: Mapping[str, Any]) -> str | None:
    received = getattr(window, "_global_admission", None) or {}
    return present.ranking_progress(
        job,
        jobs=window.engine.settings.jobs_enabled,
        running=getattr(window, "_ranking_running", False),
        first_ranking=received.get("head_presence") == "absent",
    )


def _global_read_failed(received: Mapping[str, Any] | None) -> bool:
    """Distinguish a failed read from a readable ranking produced under earlier rules."""
    return bool(received and received.get("read_failed") and not received.get("admission_only"))


def _previous_context_page(payload: Mapping[str, Any]) -> bool:
    """Recognise a proved, display-only page eligible for the normal refresh interval."""
    page = payload.get("page") or {}
    return (
        payload.get("prelude") is None
        and payload.get("historical_projection") is True
        and (
            payload.get("read_failure") == {"stage": "admission", "reason": "context_changed", "fallback": "received"}
            or payload.get("ranking_busy") is True
            and not payload.get("read_failure")
        )
        and page.get("ranking_state") == "historical"
        and page.get("ranking_epoch") == payload.get("ranking_epoch")
        and present.valid_snapshot_time(page.get("ranking_snapshot_at"))
        and (
            bool(page.get("rows"))
            or (
                (page.get("historical_context") or {}).get("activity_preview") is True
                and page.get("rows") == []
                and page.get("filtered") == 0
                and payload.get("offset", 0) == 0
            )
        )
    )


@dataclass(frozen=True)
class _TablePrelude:
    """UI-owned inputs for one display-only historical read."""

    spec: present.CandidateFilter
    sort: present.SortSpec
    limit: int
    columns: frozenset[str]
    prose: rank_prose.RankProseContext
    receipt: int
    encoded_filter: str
    reference: str
    departure_revision: int
    selection_stamp: Any
    role_stamp: tuple[Any, ...]
    ranking_epoch: str
    settings: Settings
    database: Path
    opening_token: int
    normal_admissions: int
    offset: int = 0
    filter_at: datetime | None = None


_view_warning_clock = time.monotonic


class _ViewWarningBudget:
    """Share bounded slow-view reservations across this process, not log writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: float | None = None
        self._suppressed = 0

    def reserve(self) -> int | None:
        with self._lock:
            now = _view_warning_clock()
            if self._last is not None and now - self._last < 5.0:
                self._suppressed = min(65535, self._suppressed + 1)
                return None
            suppressed = self._suppressed
            self._last = now
            self._suppressed = 0
            return suppressed


_view_warning_budget = _ViewWarningBudget()


class _TimedDestinationView:
    """Keep timing with one callable, without changing or retaining its result."""

    def __init__(self, compute: Callable[[], Any], submitted: float) -> None:
        self._compute = compute
        self._submitted = submitted
        self._started: float | None = None
        self._finished: float | None = None

    def __call__(self) -> Any:
        try:
            self._started = _view_warning_clock()
        except BaseException:  # noqa: BLE001 - diagnostics must not replace the view
            self._started = None
        result = self._compute()
        if self._started is not None:
            try:
                self._finished = _view_warning_clock()
            except BaseException:  # noqa: BLE001 - preserve the original result
                self._finished = None
        return result

    def report(self) -> None:
        """Run only after ordinary delivery, outside the worker and budget locks."""
        try:
            if self._started is None or self._finished is None or self._finished - self._submitted < 0.5:
                return
            queue_ms = max(0, int((self._started - self._submitted) * 1000))
            compute_ms = max(0, int((self._finished - self._started) * 1000))
            suppressed = _view_warning_budget.reserve()
            if suppressed is not None:
                log.warning(
                    "Slow Destinations worker: queue_ms=%d compute_ms=%d suppressed=%d",
                    queue_ms,
                    compute_ms,
                    suppressed,
                )
        except BaseException:  # noqa: BLE001 - never replace delivery with a diagnostic failure
            pass


class ViewWorker:
    """Calcule les vues de la fenêtre hors du fil de l'interface et les lui renvoie par le pont Qt.

    Une fiche du guide demande l'évaluation complète du système, des requêtes sur une base de plusieurs
    gigaoctets et le rendu du document : calculée dans le fil de l'interface toutes les 5 s et à chaque événement
    du jeu, elle figeait la fenêtre (déplacement, boutons). Ici, une vue redemandée pendant un calcul n'est
    recalculée qu'une fois ensuite, avec la dernière demande : une rafale d'événements ne fait pas une file.
    """

    def __init__(
        self,
        deliver: Callable[[str, object], None],
        *,
        thread_name: str = "emerit-views",
        finalizer: Callable[[], Any] | None = None,
    ) -> None:
        self._deliver = deliver
        self._pending: dict[str, Callable[[], Any]] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = False
        self._finalizer = finalizer
        self._thread = threading.Thread(target=self._run, name=thread_name, daemon=True)
        self._thread.start()

    def request(self, name: str, compute: Callable[[], Any]) -> None:
        if name in ("table", "table_first_paint"):
            try:
                if log.isEnabledFor(logging.WARNING):
                    if isinstance(compute, navigation_trace.Read):
                        compute.compute = _TimedDestinationView(compute.compute, _view_warning_clock())
                    else:
                        compute = _TimedDestinationView(compute, _view_warning_clock())
            except BaseException:  # noqa: BLE001 - enqueue the unchanged callable if timing fails
                pass
        with self._lock:
            previous = self._pending.get(name)
            self._pending[name] = compute
            self._wake.set()
        if isinstance(previous, navigation_trace.Read):
            previous.note("cancel", "coalesced", previous.queued)

    def hurry(self, name: str) -> None:
        """Une vue en attente passe devant les autres : la prochaine calculée (celle en cours finit d'abord). La fiche
        d'un système qu'on vient d'ouvrir, la facette à l'écran : ce que tu attends, pas le tableau de bord d'à côté."""
        with self._lock:
            if name in self._pending:
                compute = self._pending.pop(name)
                self._pending = {name: compute, **self._pending}

    def discard(self, name: str) -> None:
        """Drop a queued read that navigation has superseded."""
        with self._lock:
            removed = self._pending.pop(name, None)
        if isinstance(removed, navigation_trace.Read):
            removed.note("cancel", "navigation", removed.queued)

    def _run(self) -> None:
        try:
            self._run_views()
        finally:
            if self._finalizer is not None:
                try:
                    self._finalizer()
                except Exception:  # noqa: BLE001 - preserve remaining cleanup ownership
                    log.exception("view worker finalizer failed")

    def _run_views(self) -> None:
        while True:
            self._wake.wait()
            with self._lock:
                stopping = self._stopping
                if stopping:
                    return
                elif not self._pending:
                    self._wake.clear()
                    continue
                else:
                    name = next(iter(self._pending))
                    compute = self._pending.pop(name)
            completed = False
            try:
                result: Any = compute()
                completed = True
            except Exception as exc:  # noqa: BLE001 - l'erreur s'affiche dans la vue concernée
                log.exception("vue %s impossible", name)
                result = exc
            try:
                if isinstance(compute, navigation_trace.Read):
                    navigation_trace.deliver(compute, self._deliver, name, result)
                else:
                    self._deliver(name, result)
            except RuntimeError:  # fenêtre déjà détruite : plus personne à qui livrer
                return
            timed = compute.compute if isinstance(compute, navigation_trace.Read) else compute
            if completed and isinstance(timed, _TimedDestinationView):
                timed.report()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._stopping = True
            pending = tuple(self._pending.values())
            self._pending.clear()
            self._wake.set()
        for compute in pending:
            if isinstance(compute, navigation_trace.Read):
                compute.note("cancel", "shutdown", compute.queued)
        self._thread.join(timeout)


def _named_anchor_cursor(view: QTextBrowser, name: str) -> QTextCursor | None:
    """Return the actual rich-text position of a named anchor, including table cells."""
    document = view.document()
    block = document.begin()
    while block.isValid():
        fragments = block.begin()
        while not fragments.atEnd():
            fragment = fragments.fragment()
            if name in fragment.charFormat().anchorNames():
                cursor = QTextCursor(document)
                cursor.setPosition(fragment.position())
                return cursor
            fragments += 1
        block = block.next()
    return None


def make_icon() -> QIcon:
    """L'icône embarquée (`data/emerit.png`, dessinée par `tools/make_icon.py`) ; à défaut, la lettre sur un fond."""
    try:
        data = resources.files("emerit").joinpath("data/emerit.png").read_bytes()
        pixmap = QPixmap()
        if pixmap.loadFromData(data, "PNG") and not pixmap.isNull():
            return QIcon(pixmap)
    except (OSError, TypeError):
        log.debug("icône embarquée illisible", exc_info=True)
    pixmap = QPixmap(64, 64)
    pixmap.fill(QColor("#14213d"))
    painter = QPainter(pixmap)
    painter.setPen(QColor("#f2a900"))
    theme.set_font(painter, 34, weight=QFont.Weight.Bold)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "E")
    painter.end()
    return QIcon(pixmap)


class AboutDialog(QDialog):
    """Show the version, licence, independence, data sources and component credits."""

    def __init__(self, parent: QWidget | None = None, *, available: update.Release | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("À propos d'Emerit"))
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        head = QLabel(f"<h2 style='margin:0'>Emerit {html.escape(__version__)}</h2>")
        head.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(head)
        kind, built_at = build_info.identity()
        identity = QLabel(
            tr("Construction : {0}").format(built_at)
            if kind == "built"
            else tr("Exécution depuis les sources")
            if kind == "source"
            else tr("Construction non identifiée")
        )
        identity.setObjectName("buildIdentity")
        identity.setWordWrap(True)
        identity.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(identity)
        body = QLabel(
            tr(
                "<p>Compagnon local d'Elite Dangerous pour le Powerplay 2.0 : minage de mérites, BGS et stratégie"
                " d'escadron. Il lit tes journaux sans jamais les modifier ; aucune donnée personnelle ne quitte cette"
                " machine, sauf ce que tu choisis de partager sur Discord après un aperçu.</p>"
            )
            + tr(
                "<p>Logiciel libre sous licence <b>GNU GPL v3 ou ultérieure</b>, avec des termes additionnels"
                " sur les noms Emerit et Allira (fichier <i>LICENSE</i>). Code source : <a href='{0}'>{0}</a>."
                " Site du projet : <a href='{1}'>{1}</a>."
                " Elite Dangerous est une marque de Frontier Developments plc ; Emerit est un outil indépendant.</p>"
            ).format(html.escape(SOURCE_URL), html.escape(PROJECT_URL))
            + tr(
                "<p>Données : EDDN (relayées par les joueurs), Spansh, Ardent Insight,"
                " les archives EDDN d'EDGalaxyData, la table de minage du wiki Elite Dangerous (CC BY-SA 3.0) ;"
                " règles citées du wiki Elite Dangerous et des forums"
                " Frontier. Composants : Python, Qt via PySide6 (LGPL v3), pyzmq, PyInstaller. Les licences et notices"
                " complètes sont dans le dossier de l'application (<i>LICENSE</i>, <i>THIRD_PARTY_NOTICES.md</i>,"
                " <i>DATA_SOURCES.md</i>).</p>"
            )
            + (
                tr("<p><b>Version {0} disponible</b> : {1}. Notes : <a href='{2}'>{2}</a>.</p>").format(
                    html.escape(available.version),
                    html.escape(present.settings_path("application")),
                    html.escape(available.notes_url),
                )
                if available is not None
                else ""
            )
        )
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setWordWrap(True)
        body.setOpenExternalLinks(True)
        body.setTextInteractionFlags(
            Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
        )
        body.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout.addWidget(body)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr("Fermer"))
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        buttons.button(QDialogButtonBox.StandardButton.Close).setFocus(Qt.FocusReason.OtherFocusReason)


class UpdateDialog(QDialog):
    """Téléchargement de l'installeur dans un fil, avancement à l'écran, annulation possible ; `path` à la fin."""

    def __init__(self, engine: AppEngine, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.path: Path | None = None
        self.error: str | None = None
        self.cancelled = False
        self._state: tuple[int, int | None] = (0, None)
        self._thread: threading.Thread | None = None
        release = engine.available_update
        self.setWindowTitle(tr("Mise à jour"))
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        self.status = QLabel(tr("Téléchargement de la version {0}…").format(release.version if release else "?"))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        layout.addWidget(self.bar)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Annuler"))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll)
        QTimer.singleShot(0, self.start)

    def start(self) -> None:
        def work() -> None:
            try:
                self.path = self.engine.download_update(progress=self._progress)
            except Exception as exc:  # noqa: BLE001 - montré dans la boîte
                self.error = i18n.reason(exc)

        self._thread = threading.Thread(target=work, name="emerit-update", daemon=True)
        self._thread.start()
        self.timer.start()

    def _progress(self, done: int, total: int | None) -> None:
        self._state = (done, total)
        if self.cancelled:
            raise update.UpdateError(N_("téléchargement annulé"))

    def reject(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.cancelled = True
            self.status.setText(tr("annulation…"))
            return
        super().reject()

    def _poll(self) -> None:
        done, total = self._state
        if total:
            self.bar.setRange(0, 100)
            self.bar.setValue(min(100, int(100 * done / total)))
            self.status.setText(
                tr("téléchargement : {0} Mo / {1} Mo").format(f"{done / 1e6:.0f}", f"{total / 1e6:.0f}")
            )
        if self._thread is not None and self._thread.is_alive():
            return
        self.timer.stop()
        if self.cancelled or self.path is None:
            if self.error and not self.cancelled:
                QMessageBox.warning(self, tr("Mise à jour"), tr("téléchargement impossible : {0}").format(self.error))
            super().reject()
            return
        self.accept()


def bgs_choices(keys: list[str]) -> list[tuple[str, str]]:
    """La liste « État BGS » : une entrée par clé (`views.candidate_choices` les regroupe), dans l'ordre de son libellé
    affiché, « aucun état » en dernier ; la donnée reste la clé."""
    labelled = [(state_label(key, None), key) for key in dict.fromkeys(keys)]
    return sorted(labelled, key=lambda item: (item[1] == "None", terms.fold(item[0])))


def pp_state_choices(keys: list[str]) -> list[tuple[str, str]]:
    """La liste « État » : les états dans l'ordre du jeu (Inoccupé, Exploité, Consolidé, Défendu), jamais dans celui de
    leur clé anglaise ; la donnée reste la clé."""
    order = {key: index for index, key in enumerate(terms.keys("pp_state"))}
    return [(terms.term("pp_state", key), key) for key in sorted(keys, key=lambda key: (order.get(key, 99), key))]


class _RankingProfileBar(QFrame):
    """Propagate the profile's wrapped height before its next paint."""

    def _fit_height(self) -> None:
        if getattr(self, "_fitting_parent", False):
            return
        before = self.minimumHeight()
        WrappingWidget._fit_height(self)
        if self.minimumHeight() == before:
            return
        parent = self.parentWidget()
        layout = parent.layout() if parent is not None else None
        if layout is not None:
            self._fitting_parent = True
            try:
                layout.invalidate()
                layout.activate()
            finally:
                self._fitting_parent = False

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._fit_height()

    def event(self, event: QEvent) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest:
            layout = self.layout()
            if layout is not None:
                layout.invalidate()
            self._fit_height()
        return result


def _ranking_freshness_pair(label: QLabel, button: QPushButton) -> QWidget:
    """Wrap every ranking fact within the native status and local-command pair."""
    label.setWordWrap(True)
    label.setMinimumWidth(0)
    policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
    policy.setHeightForWidth(True)
    label.setSizePolicy(policy)
    button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    holder = pair(label, button, spacing=6)
    holder.setObjectName("rankingFreshnessPair")
    holder.setProperty(FLOW_SHRINK, True)
    return holder


def _table(columns: tuple[str, ...], help_texts: tuple[str, ...] | None = None) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels([tr(column) for column in columns])
    if help_texts:
        for index, text in enumerate(help_texts):
            item = table.horizontalHeaderItem(index)
            if item is not None:
                item.setToolTip(text)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    table.horizontalHeader().setMaximumSectionSize(420)
    table.horizontalHeader().setStretchLastSection(True)
    table.setWordWrap(False)
    table.verticalHeader().setVisible(False)
    table.setItemDelegate(ElidingDelegate(table))  # une cellule coupée par « … » : son texte entier en infobulle
    return table


def _fill(
    table: QTableWidget,
    rows: list[list[str]],
    *,
    color_column: int | None = None,
    color_keys: list[str | None] | None = None,
    tooltips: list[list[str | None]] | None = None,
    tints: dict[int, QColor] | None = None,
    resize: bool = True,
) -> None:
    """Remplit un tableau d'un bloc : mises à jour suspendues, colonnes ajustées une seule fois à la fin.

    `color_keys` : la clé de statut de chaque ligne, d'où vient la couleur de la cellule `color_column` ; la
    cellule, elle, montre le mot du statut, qui n'a pas de couleur à lui.

    Le mode ResizeToContents recalculait toute la colonne à chaque cellule insérée : plusieurs minutes de
    blocage de l'interface pour un millier de lignes dans une vraie fenêtre."""
    table.setUpdatesEnabled(False)
    try:
        table.setRowCount(len(rows))
        for r, values in enumerate(rows):
            key = color_keys[r] if color_keys is not None and r < len(color_keys) else None
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                if color_column is not None and c == color_column and key in theme.STATUS:
                    item.setForeground(QColor(theme.status(key)))
                if tooltips is not None and c < len(tooltips[r]) and tooltips[r][c]:
                    item.setToolTip(tooltips[r][c])
                if tints and c in tints:
                    item.setBackground(QBrush(tints[c]))
                table.setItem(r, c, item)
        if resize:
            table.resizeColumnsToContents()
    finally:
        table.setUpdatesEnabled(True)


# la langue de chaque salon (C3) : sa ligne sur la carte du webhook, son infobulle, et ce qu'en dit la barre d'état
# le premier choix de la liste (D226) : la langue de ton client de jeu, nommée quand les journaux la disent


_RULE_OUTLINE_GROUPS = (
    ("rules-question-", N_("Par question"), True),
    ("rules-situation-", N_("Par situation du système"), True),
    ("rules-activity-", N_("Par activité"), False),
)


class _RulesOutlineTree(QTreeWidget):
    """Give received outline titles their actual wrapped height at the current width."""

    def __init__(self) -> None:
        super().__init__()
        self._reflow_queued = False
        self._reflowing = False
        self.setUniformRowHeights(False)
        self.header().sectionResized.connect(lambda *_args: self._queue_reflow())
        self.itemExpanded.connect(lambda _item: self._queue_reflow())

    def _queue_reflow(self) -> None:
        if not self._reflow_queued:
            self._reflow_queued = True
            QTimer.singleShot(0, self, self._deferred_reflow)

    def _deferred_reflow(self) -> None:
        self._reflow_queued = False
        self.reflow()

    def reflow(self) -> None:
        if self._reflowing or not self.isVisible():
            return
        self._reflowing = True
        try:
            items = [self.topLevelItem(index) for index in range(self.topLevelItemCount())]
            while items:
                item = items.pop()
                items.extend(item.child(index) for index in range(item.childCount()))
                rectangle = self.visualItemRect(item)
                if not rectangle.isValid():
                    continue
                option = QStyleOptionViewItem()
                option.initFrom(self)
                option.rect = rectangle
                self.itemDelegate().initStyleOption(option, self.indexFromItem(item))
                option.features |= QStyleOptionViewItem.ViewItemFeature.WrapText
                option.textElideMode = Qt.TextElideMode.ElideNone
                style = self.style()
                text = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, self)
                margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, option, self) + 1
                padding = 2 * (style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameVMargin, option, self) + 1)
                width = max(1, text.width() - 2 * margin)
                measured = option.fontMetrics.boundingRect(
                    QRect(0, 0, width, 100_000), Qt.TextFlag.TextWordWrap, item.text(0)
                )
                hint = QSize(rectangle.width(), max(option.fontMetrics.height(), measured.height()) + padding)
                if item.sizeHint(0) != hint:
                    item.setSizeHint(0, hint)
            self.doItemsLayout()
        finally:
            self._reflowing = False

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._queue_reflow()

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._queue_reflow()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.ApplicationFontChange, QEvent.Type.StyleChange):
            self._queue_reflow()


class MainWindow(
    RulesDocumentMixin,
    RulesFindMixin,
    CollectionLogMixin,
    CollectionJobsMixin,
    CollectionHealthMixin,
    SettingsMixin,
    QMainWindow,
):
    def __init__(
        self,
        engine: AppEngine,
        settings: Settings,
        *,
        background_views: bool = False,
        journal_choice_allowed: bool | None = None,
    ) -> None:
        """`background_views` : les vues se calculent dans un fil à part (l'application) ; sinon tout de suite, dans
        le fil de l'interface (tests)."""
        super().__init__()
        self.engine = engine
        self.settings = settings
        self._nearby_registry = rare_nearby_registry.RegistryState()
        self._journal_choice_allowed = journal_choice_allowed if type(journal_choice_allowed) is bool else None
        self._revisit_dialog = None
        self._revisit_quit_waiting = False
        self.rules = engine.rules
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_engine_event)
        # vue -> fonction qui l'affiche ; le calcul part dans `self.views` quand il existe
        self._navigation_visit: navigation_trace.Visit | None = None
        self._powerplay_scope_revision = 0
        self._appliers: dict[str, Callable[[Any], None]] = {}
        self._market_strict_verification_required = False
        self._market_strict_refresh_generation = 0
        self._market_strict_read_order = itertools.count(1)
        self._market_strict_last_receipt = 0
        self.views = ViewWorker(self._deliver_view) if background_views else None
        self.guide_views = ViewWorker(self._deliver_view, thread_name="emerit-guide") if background_views else None
        self.mining_guide_views: ViewWorker | None = None
        self.table_views: ViewWorker | None = None
        self.filter_views: ViewWorker | None = None
        self.bgs_views: ViewWorker | None = None
        self.strategy_views: ViewWorker | None = None
        self.profile_views: ViewWorker | None = None
        self.local_ranking_views = (
            ViewWorker(self._deliver_view, thread_name="emerit-local-ranking", finalizer=self._finish_local_worker)
            if background_views
            else None
        )
        self._local_scope = None
        self._local_request = None
        self._local_mode = False
        self._local_running = False
        self._local_stopping = False
        self._nearby_preview = False
        self._nearby_preview_attempt = None
        self._nearby_preview_dismissed = False
        self._global_admission = None
        self._first_paint_token = 0
        self._first_paint_attempted = None
        self._first_paint_context = None
        self._table_normal_admissions = 0
        self._ranking_choices_due = True
        self._ranking_choices_pending: threading.Event | None = None
        self.merits_views = ViewWorker(self._deliver_view, thread_name="emerit-merits") if background_views else None
        self.here_recap_views = (
            ViewWorker(self._deliver_view, thread_name="emerit-here-recap") if background_views else None
        )
        self.ground_views = ViewWorker(self._deliver_view, thread_name="emerit-ground") if background_views else None
        self.rare_views = ViewWorker(self._deliver_view, thread_name="emerit-rare") if background_views else None
        self.rare_sellers_views: ViewWorker | None = None
        self.markets_preload_views: ViewWorker | None = None
        self._markets_preload_stopped = threading.Event()
        self.faction_views = (
            ViewWorker(self._deliver_view, thread_name="emerit-faction-preview") if background_views else None
        )
        self._merits_stopping = False
        self._rare_stopping = False
        self.listener = self.bridge.event.emit
        engine.subscribe(self.listener)
        self.candidate_rows: list[dict[str, Any]] = []
        self.quitting = False
        self.visible_rows: list[dict[str, Any]] = []
        self.setWindowTitle(tr("Emerit {0}").format(__version__))
        self.setWindowIcon(make_icon())
        # les termes du jeu affichés (décision 3) : le réglage mémorisé, sinon la langue de l'interface, avant le
        # moindre libellé
        engine.apply_game_terms()
        sheet.set_html_colors(theme.html_colors())  # les documents HTML suivent le thème de la fenêtre (D166)
        # au lancement, `restore_window_state` pose la géométrie mémorisée ou une taille bornée à l'écran ; cette
        # taille-ci ne sert qu'aux fenêtres construites sans lancement (tests, outils de mesure)
        self.resize(1400, 860)
        # pas de largeur minimale imposée : celle du contenu (environ 950 px) ; rien ne se perd jusqu'à 1536 px, cadre
        # compris (décision 12, `fit.NO_LOSS_WIDTH`), et la fenêtre s'ancre encore sur une moitié d'écran de 1920
        self._frame = QMargins()  # le cadre de la fenêtre, connu une fois la fenêtre native créée
        # l'écran d'ouverture (décision 14) : il peut changer une fois dans les trente premières secondes, puis jamais
        self._opening_open = False
        self._opening_at: datetime | None = None
        self._opening_choice = "strategy"
        self._opening_deadline = QTimer(self)
        self._opening_deadline.setSingleShot(True)
        self._opening_deadline.timeout.connect(lambda: self._recheck_opening(final=True))
        self._opening_settle = QTimer(self)
        self._opening_settle.setSingleShot(True)
        self._opening_settle.timeout.connect(self._recheck_opening)
        self.tabs = tab_workspace.TabWorkspace()
        self.screen_keys: list[str] = []  # les clés de `present.SCREENS`, dans l'ordre de la pile (`add_screen`)
        # vrai pendant une ouverture ou un retour : le changement d'écran qu'ils font n'est pas un saut
        self._navigating = False
        self._build_frame()
        # le guidage au sol (D220) : sa barre sous celle des écrans, la mini-boussole, Ctrl+G ; avant les fiches, dont
        # la facette « Au sol » porte ses actions
        self.guide = guide_qt.install(self)
        self.bgs_goal_ui = bgs_goals_qt.BgsGoalUi(self)
        # l'ordre des écrans est celui de `present.SCREENS` : Ici, Destinations, Stratégie, Bilan (et ses sessions de
        # minage), Règles, Collecte, Réglages
        self.sheet_cache = sheet_cache.SheetCache()
        self._sheet_reads_suspended = False
        self._previous_pages: tuple[QWidget, ...] = ()
        self.here = SystemSheet(self)  # l'écran Ici : zones A à F
        self.guide_page = self.here
        self.add_screen("guide", self.here)
        self._build_candidates()
        self.strategy_page = strategy_qt.install(self, self.add_screen)
        self.squad_page = squad_qt.install(self, self.add_screen)  # ses sessions de minage comprises (tranche 2)
        self._build_rules()
        self._build_activity()
        self._build_settings()
        # la fiche consultée : la page d'un système ouvert d'une liste, d'une carte ou de la
        # recherche, dernière de la pile et hors de la barre de navigation (le bouton de l'écran d'origine reste coché)
        self.consulted = SystemSheet(self, key="consulted")
        self.tabs.addTab(self.consulted, "")
        self.sheets = (self.here, self.consulted)
        self.side_sheet: SystemSheet | None = None
        self.bgs_goal_ui.advice_changed.connect(self._sheet_bgs_advice)
        self.bgs_goal_ui.advice_loaded.connect(lambda address: self._sheet_bgs_advice(address, first=True))
        self._build_tray()
        self._build_nav()
        # les séparateurs dont la position se mémorise, par nom stable ; ceux que le lancement a restaurés, et ceux que
        # la session a montrés (un séparateur jamais affiché n'a pas de position à retenir)
        self.splitters: dict[str, QSplitter] = {
            "here": self.here.here_splitter,
            # la facette « Powerplay et BGS » : ses courbes et son texte
            "sheet_powerplay": self.here.powerplay_panel.detail_split,
            "recap_report": self.squad_page.report_split,
            # la table des Destinations et le détail de sa ligne choisie
            "destinations_detail": self.detail_split,
        }
        self.restored_splitters: set[str] = set()
        self._shown_splitters: set[str] = set()
        for splitter in self.splitters.values():
            splitter.installEventFilter(self)
        self.tabs.currentChanged.connect(self.on_tab_changed)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_periodic)
        self.timer.start(REFRESH_MS)
        self.pending: set[str] = set()
        self.coalesce = QTimer(self)
        self.coalesce.setSingleShot(True)
        self.coalesce.timeout.connect(self.flush_pending)
        # une récolte, une capture, une sortie du Rhino lues dans les journaux (D229) : la facette « Au sol » de leur
        # système se refait une fois le lot écrit (l'écrivain valide toutes les secondes)
        self._ground_due: set[int] = set()
        self._ground_settle = QTimer(self)
        self._ground_settle.setSingleShot(True)
        self._ground_settle.timeout.connect(self._flush_ground)
        self.candidates_signature: tuple[Any, ...] | None = None
        self.table_signature: tuple[Any, ...] | None = None
        self._table_quick: tuple[Any, ...] | None = None  # dernière page relue : table, filtres, départ
        self._table_force = False  # une relecture forcée est demandée et pas encore affichée
        self.statusBar().showMessage(tr("démarrage…"))
        self.here._show_consulted()
        self._show_health()
        self._show_context()

    # --- construction ----------------------------------------------------------------------------------

    def _build_frame(self) -> None:
        """Le cadre commun (proposition, sections 3.1 et 4.1) : le bandeau de contexte au-dessus des onglets, la
        bannière d'avertissement sous lui, masquée sans objet, et la santé permanente à droite de la barre d'état ; les
        messages passagers gardent la gauche. Le bandeau et la santé ne lisent la base qu'hors du fil de l'interface,
        quand un lot de journaux ou une tâche le justifie (`refresh_context`) ; à l'horloge, ils ne relisent que ce que
        le moteur tient en mémoire (`refresh_frame`)."""
        central = QWidget()
        column = QVBoxLayout(central)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.context_bar = frame_qt.ContextBar()
        self.context_bar.system_clicked.connect(self.show_here_followed)
        self.context_bar.tick_clicked.connect(self.show_tick_page)
        self.context_bar.merits_clicked.connect(self.show_recap)
        self.context_bar.submitted.connect(self.open_searched_system)
        self.banner = frame_qt.BannerStack()
        self.banner.action.connect(self.on_banner_action)
        self.banner.job_action.connect(self.on_collection_job_route)
        column.addWidget(self.context_bar)
        # la barre de navigation vient entre les deux, une fois les écrans construits (`_build_nav`)
        column.addWidget(self.banner)
        column.addWidget(self.tabs, 1)
        self._frame_column = column
        self.setCentralWidget(central)
        self.health = frame_qt.HealthIndicator()
        self.health.clicked.connect(self.show_collection)
        self.statusBar().addPermanentWidget(self.health)
        # Ctrl+K : la recherche du bandeau, depuis tout écran ; Ctrl+F reste la recherche de la table des Destinations
        self.global_search_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.global_search_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self.global_search_shortcut.activated.connect(self.focus_search)
        # ce que le moteur a lu pour le bandeau (`AppEngine.context`), et la limite (cycle, jour du jeu) pour laquelle
        # il a été demandé : l'horloge ne le redemande qu'en la passant
        self._context: dict[str, Any] | None = None
        self._outing_pending_owner: str | None = None
        self._outing_message = ""
        self._context_asked: tuple[int, str] | None = None
        self._committed_merits: dict[str, Any] | None = None
        self._merits_retry = QTimer(self)
        self._merits_retry.setSingleShot(True)
        self._merits_retry.setTimerType(Qt.TimerType.PreciseTimer)
        self._merits_retry.timeout.connect(self._retry_committed_merits)
        self._merits_retry_armed_for: datetime | None = None
        self._merits_retry_after: datetime | None = None
        self._merits_retry_cycle: int | None = None
        self.frame_refresh_ms = 0.0  # durée du dernier rafraîchissement à l'horloge (bandeau, bannière, santé)

    def add_screen(self, key: str, page: QWidget) -> int:
        """Ajoute un écran à la fenêtre : le nom de l'onglet et son infobulle viennent de `present.SCREENS`."""
        title, tip = present.screen(key)
        index = self.tabs.addTab(page, title)
        self.tabs.setTabToolTip(index, tip)
        self.screen_keys.append(key)
        return index

    @property
    def history(self) -> list[navigation.Location]:
        return self.tabs.history

    def _build_nav(self) -> None:
        """La barre de navigation en deux groupes, sous le bandeau de contexte et
        au-dessus de la bannière : les écrans du jeu à gauche, ceux des outils à droite. Elle remplace la barre
        d'onglets, cachée ; le `QTabWidget` reste la pile des écrans. Ctrl+1 à Ctrl+9 vont aux écrans dans l'ordre de la
        barre ; F5 relit l'écran affiché ; Alt+Gauche, Échap dans une fiche et le bouton « précédent » de la souris
        reviennent d'où tu as ouvert la fiche."""
        self.tabs.tabBar().hide()
        self.tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav = nav_qt.NavBar(self.tabs, self.screen_keys)
        self.nav.jumped.connect(self._on_nav_jump)
        self._frame_column.insertWidget(1, self.nav)
        self.screen_shortcuts: list[QShortcut] = []
        for index in range(min(len(self.screen_keys), 9)):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda i=index: self._jump_to(i))
            self.screen_shortcuts.append(shortcut)
        self.refresh_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Refresh), self)
        self.refresh_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self.refresh_shortcut.activated.connect(self.refresh_current)
        self.back_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Back), self)
        self.back_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self.back_shortcut.activated.connect(self.go_back_key)
        # Échap ne vaut que dans une fiche, le curseur dedans : ailleurs elle garde son sens (le message sous la
        # recherche du bandeau, une liste ouverte)
        self.escape_shortcuts: list[QShortcut] = []
        for page in (self.consulted,):
            shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), page)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self._escape)
            self.escape_shortcuts.append(shortcut)
        self._back_filter = nav_qt.BackButtonFilter(self, self.go_back_key)
        self._back_filter_installed = False
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._back_filter)
            self._back_filter_installed = True
        self._show_back_buttons()
        # les fiches épinglées et la dernière fiche consultée (D221) : leurs pastilles dans la barre, leur mémoire
        self.pins = pins_qt.PinnedSheets(self)
        self.nav.dragged.connect(self._preview_tab_drop)
        self.nav.dropped.connect(self._drop_tab)
        self.context_bar.split.menu().aboutToShow.connect(self._fill_split_menu)
        self.tabs.visibleChanged.connect(self._sync_split_sheets)
        self.tabs.splitter.splitterMoved.connect(self._resize_split_sheets)

    def search_system(self) -> None:
        """« Chercher un système » : le champ de recherche du bandeau de contexte, prêt à la saisie."""
        self.focus_search()

    def show_destinations(self) -> None:
        """« Voir les destinations » : l'écran Destinations."""
        self.tabs.setCurrentWidget(self.candidates_page)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        super().resizeEvent(event)
        if hasattr(self, "health"):
            self.health.fit_room(self.width())  # la santé garde sa part de la barre d'état, les messages le reste
        for each in getattr(self, "sheets", ()):  # pendant la construction, les fiches ne sont pas encore là
            each._arrange_here()
            each._schedule_fit_tasks()

    def _build_candidates(self) -> None:
        """L'écran Destinations dans l'ordre de lecture (proposition, section 4.4) : A, « Ce que j'évalue » (ce que le
        classement calcule, de quand il date, « Recalculer ») ; B, ce que tu affiches, en filtres rapides toujours
        visibles, suivis sur la même rangée de C, ce qui filtre en puces et le tri ; le panneau des filtres avancés,
        replié par défaut ; D, la table, ou ce que dit l'écran à sa place ; E, le pied de table (lignes affichées,
        « Afficher plus ») ; F, le détail de la ligne choisie, sous la table, dans un séparateur."""
        page = QWidget()
        layout = QVBoxLayout(page)
        self._building_candidates = True
        # ce que la dernière page a mis dans la table, gardé pour remplir une colonne qui se montre (seules les
        # colonnes montrées se remplissent), et les colonnes déjà remplies
        self._table_cells: list[list[str]] = []
        self._table_tips: list[list[str | None]] = []
        self._table_tints: dict[int, QColor] = {}
        self._filled_columns: set[int] = set()
        self._filling_candidates = False  # vrai pendant un remplissage : ses signaux de sélection ne comptent pas
        self.candidate_columns: frozenset[str] = destinations_view.ALL_COLUMNS  # posées plus bas, d'après la mémoire
        self.user_views: list[destinations_view.View] = []
        self.current_view: str | None = None
        self._build_destinations_profile(layout)
        self.outing_bar = QWidget()
        outing_row = QHBoxLayout(self.outing_bar)
        outing_row.setContentsMargins(0, 0, 0, 0)
        self.outing_status = QLabel()
        self.outing_status.setTextFormat(Qt.TextFormat.PlainText)
        self.outing_status.setWordWrap(True)
        outing_row.addWidget(self.outing_status, 1)
        self.outing_stop = QPushButton(tr("Terminer le suivi"))
        self.outing_stop.clicked.connect(lambda: self._request_outing(None))
        outing_row.addWidget(self.outing_stop)
        self.outing_bar.hide()
        layout.addWidget(self.outing_bar)
        self.first_destination_button = QPushButton()
        self.first_destination_button.clicked.connect(self._use_first_destination)
        self.first_destination_button.hide()
        layout.addWidget(self.first_destination_button)
        self._build_quick_filters(layout)
        self._build_active_row(layout)
        self._build_advanced_filters(layout)
        self.candidates_table = _table(present.CANDIDATE_COLUMNS, present.candidate_column_help(self.rules))
        self.candidates_table.cellDoubleClicked.connect(self.on_candidate_double_clicked)
        # un clic choisit la ligne (son détail sous la table) ; sur ⧉, il copie aussi son nom : le signe se dessine
        # dans sa cellule, sans un bouton par ligne
        self.candidates_table.cellClicked.connect(self.on_candidate_clicked)
        self.candidates_table.setItemDelegateForColumn(
            present.COPY_COLUMN, destinations_qt.CopyDelegate(self.candidates_table)
        )
        self.candidates_table.setMouseTracking(True)
        self.candidates_table.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.candidates_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.candidates_table.itemSelectionChanged.connect(self._on_candidate_selected)
        # le menu d'un système, le même dans toutes les listes (`system_menu`) ; Entrée ouvre, Ctrl+C copie
        self.candidates_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.candidates_table.customContextMenuRequested.connect(self._candidate_menu)
        system_menu.install_list_keys(
            self.candidates_table,
            open_current=lambda: self.on_candidate_double_clicked(self.candidates_table.currentRow(), 0),
            copy_current=self.copy_selected_candidate,
        )
        header = self.candidates_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMaximumSectionSize(16_000)  # les notes prennent la place qui reste (`_fit_candidate_columns`)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.on_header_clicked)
        header.sectionResized.connect(self._on_section_resized)
        # une colonne réglée à la main revient à l'ajustement automatique : double-clic sur son bord d'en-tête ; toutes
        # à la fois : clic droit sur l'en-tête (sans ce menu, celui de la table s'y ouvrait), qui porte aussi le
        # sélecteur des colonnes (« Colonnes ▾ » en sous-menu)
        header.sectionHandleDoubleClicked.connect(self._on_handle_double_clicked)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.header_columns_action = QAction(tr(destinations_qt.COLUMNS_WORDS), header)
        self.header_columns_action.setToolTip(tr(COLUMNS_BUTTON_TIP))
        self.header_columns_action.setMenu(self.columns_menu)
        header.addAction(self.header_columns_action)
        automatic = QAction(tr("Largeurs de colonnes automatiques"), header)
        automatic.setToolTip(tr("Les colonnes élargies ou resserrées à la main reprennent la largeur de leur contenu"))
        automatic.triggered.connect(self.reset_column_widths)
        header.addAction(automatic)
        # D et E au-dessus, F dessous, dans un séparateur mémorisé (« destinations_detail ») : le détail se replie
        table_box = QWidget()
        table_column = QVBoxLayout(table_box)
        table_column.setContentsMargins(0, 0, 0, 0)
        table_column.addWidget(self.candidates_table, 1)
        self._build_rows_footer(table_column)
        self.detail_panel = destinations_qt.DetailPanel(
            open_sheet=self.open_detail_sheet,
            copy_name=self.copy_selected_candidate,
            open_menu=self._detail_menu,
            follow=self._follow_selected_outing,
        )
        self.detail_panel.folded_changed.connect(self._detail_folded)
        self.detail_split = QSplitter(Qt.Orientation.Vertical)
        self.detail_split.addWidget(table_box)
        self.detail_split.addWidget(self.detail_panel)
        self.detail_split.setChildrenCollapsible(False)
        self.detail_split.setStretchFactor(0, 1)
        self.detail_split.setSizes([700, DETAIL_HEIGHT])
        self._detail_height: int | None = None  # la hauteur du détail déplié, gardée pendant qu'il est replié
        layout.addWidget(self.detail_split, 1)
        # à la place de la table vide : premier classement en calcul, base presque vide, aucun résultat
        self.destinations_empty = destinations_qt.EmptyDestinations(
            self.reset_filters, self.show_data_settings, self.show_collection
        )
        self._destinations_empty_holder = QWidget()
        holder = QVBoxLayout(self._destinations_empty_holder)
        holder.setContentsMargins(0, 12, 0, 0)
        holder.addWidget(self.destinations_empty, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.explain_button = QPushButton(tr("Pourquoi ce système est-il absent ?"))
        self.explain_button.clicked.connect(self._explain_search)
        holder.addWidget(self.explain_button, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.search_explanation = QLabel()
        self.search_explanation.setWordWrap(True)
        self.search_explanation.setTextFormat(Qt.TextFormat.PlainText)
        holder.addWidget(self.search_explanation)
        self.search_filter.textChanged.connect(self.search_explanation.clear)
        holder.addStretch(1)
        self._destinations_empty_holder.setVisible(False)
        layout.addWidget(self._destinations_empty_holder, 1)
        self._empty_inputs: dict[str, Any] | None = None  # ce que la dernière page a dit de la table (état vide)
        self.candidates_rank_page = page
        page.installEventFilter(self)
        self.destinations_empty.installEventFilter(self)
        self.destinations_stack = QStackedWidget()
        self.destinations_stack.addWidget(page)
        self.mineral_search_panel = mineral_search_qt.SearchPanel(self, self.return_to_destinations_ranking)
        self.destinations_stack.addWidget(self.mineral_search_panel)
        self.rare_nearby_panel = rare_nearby_qt.SearchPanel(self, self.return_to_destinations_ranking)
        self.destinations_stack.addWidget(self.rare_nearby_panel)
        self.destinations_stack.currentChanged.connect(self._trace_screen_selection)
        self.candidates_page = self.destinations_stack
        self.add_screen("candidates", self.candidates_page)
        # Ctrl+F : la recherche de l'écran Destinations, seulement quand il est affiché ; elle filtre la table, elle
        # n'ouvre pas de fiche (la recherche qui ouvre une fiche est celle du bandeau de contexte, Ctrl+K)
        self.search_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self)
        self.search_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self.search_shortcut.activated.connect(self.focus_screen_search)
        self.search_shortcut.setEnabled(False)
        # état mémorisé : tri, filtres, lignes affichées, panneau des filtres avancés, largeurs posées à la main
        self._persisted: dict[str, str] = {}
        self.sort_spec = present.parse_sort(self._ui_state("candidates_sort"))
        stored_page_size = self._ui_state(present.PAGE_SIZE_KEY)
        legacy_page_size = self._ui_state(present.LIMIT_KEY) if stored_page_size is None else None
        self.row_limit = present.candidate_page_size(stored_page_size, legacy_page_size)
        self._set_page_size_combo(self.row_limit)
        self.page_index = 0
        self._page_query_context = None
        self._page_filter_time = None
        self._page_run_identity = None
        self._page_pending_previous = None
        self._page_context_pending = False
        self._page_context_original_page = None
        self._page_selection_address = None
        self._page_table_inflight = None
        self._page_first_paint_inflight = None
        self.pending_filter: present.CandidateFilter | None = None
        stored = self._ui_state("candidates_filter")
        if stored:
            self._persisted["candidates_filter"] = stored
            try:
                # A search is local to the current launch; restoring it could conceal otherwise qualifying rows.
                self.pending_filter = replace(present.CandidateFilter.from_dict(json.loads(stored)), search="")
            except ValueError:
                self.pending_filter = None
        # largeurs des colonnes : ajustées au contenu et bornées à chaque nouvelle table, à la largeur de la fenêtre ;
        # une colonne que tu as élargie ou resserrée à la main garde ta largeur
        self._user_widths = self._stored_column_widths()
        self._restoring_widths = False
        self._fit_cells: list[list[str]] = []
        self._fit_table: tuple[Any, ...] | None = None  # la table, ses filtres et sa limite : ce qui fait ses lignes
        self._fit_key: tuple[Any, ...] | None = None
        self._widths_timer = QTimer(self)
        self._widths_timer.setSingleShot(True)
        self._widths_timer.timeout.connect(self._persist_widths)
        self._columns_timer = QTimer(self)
        self._columns_timer.setSingleShot(True)
        self._columns_timer.timeout.connect(self._fit_candidate_columns)
        self.candidates_table.viewport().installEventFilter(self)
        # Preserve a legacy layout once. Keep new profiles implicit until their first saved preference.
        chosen = destinations_view.read_columns(self._ui_state(destinations_view.COLUMNS_KEY))
        self._columns_news = False
        self._columns_unsaved = False
        if chosen is None:
            memories = {key: self._ui_state(key) for key in destinations_view.EXISTING_KEYS}
            chosen, self._columns_news = destinations_view.first_columns(memories)
            self._columns_unsaved = not self._columns_news
        self.candidate_columns = chosen
        # les vues : les tiennes, et la courante (une vue qui n'existe plus n'en est plus une)
        self.user_views = destinations_view.read_views(self._ui_state(destinations_view.VIEWS_KEY))
        current = self._ui_state(destinations_view.VIEW_KEY) or None
        self.current_view = current if destinations_view.find_view(current, self.user_views) is not None else None
        self.detail_panel.set_folded(self._ui_state(DETAIL_OPEN_KEY) == "0")
        self._show_filters_panel(self._ui_state(present.PANEL_KEY) == "1", persist=False)
        # après le tri mémorisé : cacher une colonne peut avoir à le remettre à zéro
        self._sync_activity_widgets()
        self._restore_filter(self.pending_filter or present.UI_DEFAULT_FILTER)
        self._apply_headers()
        for signal in (
            self.search_filter.textChanged,
            self.status_filter.currentIndexChanged,
            self.commodity_filter.textChanged,
            self.distance_filter.valueChanged,
            self.doing_filter.changed,
            self.power_filter.currentIndexChanged,
            self.state_filter.currentIndexChanged,
            self.res_filter.currentIndexChanged,
            self.site_filter.textChanged,
            self.hotspot_filter.textChanged,
            self.overlap_filter.toggled,
            self.price_min.valueChanged,
            self.price_max.valueChanged,
            self.demand_filter.valueChanged,
            self.pad_filter.currentIndexChanged,
            self.carrier_filter.currentIndexChanged,
            self.method_filter.currentIndexChanged,
            *(button.toggled for button in self.verif_buttons.values()),
            self.age_filter.valueChanged,
            self.activity_filter.currentIndexChanged,
            self.front_filter.valueChanged,
            self.population_filter.valueChanged,
            self.ssp_filter.currentIndexChanged,
            self.bfp_filter.currentIndexChanged,
            self.bgs_filter.currentIndexChanged,
            self.vulnerable_filter.toggled,
        ):
            signal.connect(self.on_filter_changed)
        self._building_candidates = False
        self._show_active()

    def _build_quick_filters(self, layout: QVBoxLayout) -> None:
        """Zone B, les filtres rapides, toujours visibles, chacun avec son étiquette permanente devant lui (la valeur
        est dans le contrôle, jamais répétée en puce) : recherche par nom, distance, statut, activité en tête,
        puissance, RES, pad ; puis « Filtres (n) ▾ », qui ouvre le panneau des filtres avancés, et « Tout effacer ».
        Son titre, « Ce que j'affiche », dans le rôle de celui de « Ce que j'évalue »."""
        row = FlowLayout()
        row.setContentsMargins(0, 2, 0, 0)
        shown_title = QLabel(tr("Ce que j'affiche"))
        theme.set_font(shown_title, "subtitle")
        shown_title.setToolTip(
            tr("Ce qui ne fait que choisir les lignes affichées : aucun filtre ne change un calcul ni une fiche")
        )
        self.search_filter = QLineEdit()
        self.search_filter.setPlaceholderText(tr("système ou station"))
        self.search_filter.setClearButtonEnabled(True)
        self.search_filter.setToolTip(
            tr(
                "Ne garde que les systèmes dont le nom, ou celui d'une station d'achat retenue, contient ce texte"
                " (Ctrl+F). La recherche ne choisit que les lignes affichées ; la fiche s'ouvre d'un double-clic sur la"
                " ligne."
            )
        )
        show_placeholder(self.search_filter, 150)
        self.distance_filter = destinations_qt.DecimalBox()
        self.distance_filter.setRange(0, 100000)
        self.distance_filter.setDecimals(0)  # des années-lumière entières : « ≤ 700 AL », pas « 700,00 »
        self.distance_filter.setPrefix("≤ ")
        self.distance_filter.setSuffix(" " + tr("AL"))
        self.distance_filter.setSpecialValueText(tr("toutes"))
        self.distance_filter.setValue(0)
        self.distance_filter.setToolTip(
            tr("Distance maximale au point de départ (« Ce que j'évalue ») ; 0 : toutes les distances")
        )
        self.status_filter = QComboBox()
        for label, value in present.status_filter_items():
            self.status_filter.addItem(label, value)
        self.status_filter.setToolTip(tr("Statut des destinations affichées"))
        self.doing_filter = destinations_qt.LeadActivityButton()
        self.power_filter = self._combo(tr("toutes"), tr("Puissance contrôlante du système, ou toutes sauf la tienne"))
        self.res_filter = QComboBox()
        self.res_filter.setToolTip(tr("Niveau de RES connu ; « connu » : n'importe quel niveau"))
        for label, value in RES_FILTER_ITEMS:
            self.res_filter.addItem(tr(label) if label else "", value)
        term_tips(self.res_filter, "site", short=True)
        self.pad_filter = QComboBox()
        self.pad_filter.addItem(tr("tous"), None)
        for pad in PAD_RANK:
            self.pad_filter.addItem(pad, pad)
        self.pad_filter.setToolTip(tr(present.PAD_FILTER_HELP))
        self.filters_button = QToolButton()
        self.filters_button.setCheckable(True)
        self.filters_button.setToolTip(
            tr(
                "Les filtres avancés : site, vente, Powerplay, vérifications ; le nombre compte ceux qui filtrent,"
                " dits en puces à la suite de la barre"
            )
        )
        self.filters_button.toggled.connect(self._show_filters_panel)
        self.clear_button = QPushButton(tr("Tout effacer"))
        self.clear_button.setToolTip(tr(destinations_qt.CLEAR_HELP))
        self.clear_button.clicked.connect(self.reset_filters)
        self._pad_pair = pair(QLabel(tr(present.FILTER_LABELS["pad_min"])), self.pad_filter)
        # « Vue : … ▾ » en tête des filtres rapides, « Colonnes ▾ » après « Filtres » : avant
        # `_quick_count`, sinon `_show_active` les retirerait avec la zone C
        self.views_button = QToolButton()
        self.views_button.setToolTip(tr(VIEWS_TIP))
        self.views_button.clicked.connect(self.open_views_menu)
        self.columns_button = QToolButton()
        self.columns_button.setText(tr(destinations_qt.COLUMNS_WORDS) + " ▾")
        self.columns_button.setToolTip(tr(COLUMNS_BUTTON_TIP))
        self.columns_button.clicked.connect(self.open_columns_menu)
        self.columns_menu = destinations_qt.ColumnsMenu(self)
        self.columns_menu.aboutToShow.connect(self._load_columns_picker)
        self.columns_menu.picker.changed.connect(self.set_columns)
        row.addWidget(shown_title)
        row.addWidget(self.views_button)
        for name, widget in (
            ("search", self.search_filter),
            ("max_distance", self.distance_filter),
            ("status", self.status_filter),
            ("doing", self.doing_filter),
            ("power", self.power_filter),
            ("res", self.res_filter),
        ):
            label = QLabel(tr(present.FILTER_LABELS[name]))
            label.setToolTip(widget.toolTip())
            row.addWidget(pair(label, widget))
        row.addWidget(self._pad_pair)
        row.addWidget(self.filters_button)
        row.addWidget(self.columns_button)
        row.addWidget(self.clear_button)
        # la zone C (puces, tri) suit sur la même rangée : sur une seule ligne à 1920 px tant que rien n'est posé ; les
        # contrôles rapides, placés d'abord, ne bougent jamais quand une puce paraît ou s'en va
        self.active_flow = row
        self._quick_count = row.count()
        layout.addLayout(row)

    def _build_advanced_filters(self, layout: QVBoxLayout) -> None:
        """Le panneau des filtres avancés, replié par défaut, son état mémorisé : quatre groupes (Site, Vente,
        Powerplay, Vérifications), l'étiquette au-dessus du champ. Minage non pratiqué, les champs du minage se
        masquent (tout Site ; marchandise, prix et demande de Vente) avec une mention ; leurs valeurs restent et
        reviennent avec le minage. L'âge des prix et l'état BGS, qui filtrent toujours, restent à l'écran."""
        self.filters_panel = QFrame()
        self.filters_panel.setObjectName("filtersPanel")
        flow = FlowLayout(self.filters_panel, fill=True)  # les groupes d'une ligne, de même hauteur
        flow.setContentsMargins(0, 2, 0, 2)
        # Site
        self.site_filter = QLineEdit()
        self.site_filter.setPlaceholderText(tr("roch, glace, 2 a…"))
        self.site_filter.setToolTip(tr("Texte cherché dans le site : classe d'anneau, nom d'anneau, corps posable"))
        show_placeholder(self.site_filter, 120)
        self.hotspot_filter = QLineEdit()
        self.hotspot_filter.setPlaceholderText(tr("platine…"))
        self.hotspot_filter.setToolTip(tr("Marchandise en hotspot dans le système, nom ou symbole"))
        show_placeholder(self.hotspot_filter, 110)
        self.overlap_filter = QCheckBox(tr("recoupements seulement"))
        self.overlap_filter.setToolTip(
            tr("Seulement les systèmes où un RES est placé sur un anneau à hotspot (listes, tes drops, tes notes)")
        )
        self.method_filter = self._combo(tr("toutes"), tr("Méthode de minage de la marchandise retenue"))
        # Vente
        self.commodity_filter = QLineEdit()
        self.commodity_filter.setPlaceholderText(tr("platine, LTD, …"))
        self.commodity_filter.setToolTip(tr("Marchandise retenue ou alternative contenant ce texte"))
        show_placeholder(self.commodity_filter, 120)
        self.price_min = self._amount_box(10_000, " cr", tr("aucun"))
        self.price_min.setToolTip(tr("Prix minimal de la marchandise retenue, en crédits par tonne"))
        self.price_max = self._amount_box(10_000, " cr", tr("aucun"))
        self.price_max.setToolTip(tr("Prix maximal de la marchandise retenue, en crédits par tonne"))
        self.demand_filter = self._amount_box(500, " t", tr("aucune"))
        self.demand_filter.setToolTip(tr("Demande minimale de la station retenue, en tonnes"))
        self.age_filter = destinations_qt.DecimalBox()
        self.age_filter.setRange(0, 10000)
        self.age_filter.setSuffix(" h")
        self.age_filter.setSpecialValueText(tr("tous"))
        self.age_filter.setToolTip(tr("Âge maximal du relevé de prix de la vente retenue, en heures"))
        self.bgs_filter = self._combo(tr("tous"), tr("État BGS de la station retenue ou du système (Boom…)"))
        # Powerplay
        self.state_filter = self._combo(tr("tous"), tr("État Powerplay du système"))
        self.activity_filter = self._combo(tr("tous"), "")  # infobulle : `_show_filter_terms`, dans les termes
        self.front_filter = destinations_qt.DecimalBox()
        self.front_filter.setRange(0, 100000)
        self.front_filter.setDecimals(0)
        self.front_filter.setSuffix(" " + tr("AL"))
        self.front_filter.setSpecialValueText(tr("toutes"))
        self.front_filter.setToolTip(tr("Distance maximale au système de ta puissance le plus proche (base du BFP)"))
        self.population_filter = destinations_qt.DecimalBox()
        self.population_filter.setRange(0, 100000)
        self.population_filter.setDecimals(1)
        self.population_filter.setSuffix(" " + tr("M hab."))
        self.population_filter.setSpecialValueText(tr("toutes"))
        self.population_filter.setToolTip(tr("Population maximale en millions (base du SSP) ; inconnue = conservée"))
        self.ssp_filter = QComboBox()
        self.ssp_filter.addItem(tr("tous"), None)
        self.bfp_filter = QComboBox()
        self.bfp_filter.addItem(tr("tous"), None)
        for level in PENALTY_LEVELS:
            self.ssp_filter.addItem(present.penalty_level(level), level)
            self.bfp_filter.addItem(present.penalty_level(level), level)
        term_tips(self.ssp_filter, "penalty_level")
        term_tips(self.bfp_filter, "penalty_level")
        self.carrier_filter = QComboBox()
        self.carrier_filter.addItem(tr("tous"))
        for value in present.CARRIER_CHOICES:
            self.carrier_filter.addItem(tr(present.CARRIER_LABELS[value]), value)
        self._show_filter_terms()
        self.vulnerable_filter = QCheckBox(tr("seulement ces puissances"))
        self.vulnerable_filter.setToolTip(
            tr(
                "Seulement les systèmes dont la puissance est vulnérable à la vente de minerai : Zemina Torval, ×1,5 à"
                " pénalités égales (liste communautaire, confirmé par les mesures). Colonne « Taux »."
            )
        )
        # Vérifications : une lettre par bouton, avec ce qu'elle vérifie
        self.verif_buttons: dict[str, QToolButton] = {}
        checks = QWidget()
        checks_grid = QGridLayout(checks)
        checks_grid.setContentsMargins(0, 0, 0, 0)
        checks_grid.setHorizontalSpacing(4)
        checks_grid.setVerticalSpacing(2)
        for index, letter in enumerate(present.VERIF_LETTERS):
            button = QToolButton()
            button.setCheckable(True)
            button.setText(f"{letter} · {tr(present.VERIF_NAMES[letter])}")
            button.setToolTip(tr("Exiger cette vérification : {0}").format(tr(present.VERIF_HELP[letter])))
            self.verif_buttons[letter] = button
            # deux colonnes (C R / T E / V) : le groupe tient à côté des trois autres à 1520 px
            checks_grid.addWidget(button, index // VERIF_COLUMNS, index % VERIF_COLUMNS)
        labels = present.FILTER_LABELS
        groups = {
            "site": destinations_qt.FilterGroup("site", tr(present.GROUP_TITLES["site"]), 2),
            "sale": destinations_qt.FilterGroup("sale", tr(present.GROUP_TITLES["sale"]), 3),
            "powerplay": destinations_qt.FilterGroup("powerplay", tr(present.GROUP_TITLES["powerplay"]), 4),
            "checks": destinations_qt.FilterGroup("checks", tr(present.GROUP_TITLES["checks"]), 1),
        }
        fields = {
            "site": self.site_filter,
            "hotspot": self.hotspot_filter,
            "overlap": self.overlap_filter,
            "method": self.method_filter,
            "commodity": self.commodity_filter,
            "price_min": self.price_min,
            "price_max": self.price_max,
            "demand_min": self.demand_filter,
            "max_age_hours": self.age_filter,
            "bgs_state": self.bgs_filter,
            "state": self.state_filter,
            "activity": self.activity_filter,
            "max_front": self.front_filter,
            "max_population": self.population_filter,
            "ssp_max": self.ssp_filter,
            "bfp_max": self.bfp_filter,
            "carrier": self.carrier_filter,
            "vulnerable": self.vulnerable_filter,
            "verif": checks,
        }
        for key, names in present.ADVANCED_GROUPS:
            for name in names:
                widget = fields[name]
                # le groupe « Vérifications » n'a qu'un champ, ses boutons : le titre du groupe lui sert d'étiquette
                caption = "" if key == "checks" else tr(labels[name])
                groups[key].add(caption, widget, widget.toolTip())
        self.filter_groups = groups
        self._filter_fields = fields  # le champ de chaque filtre avancé, pour les masquer un à un sans minage
        # minage non pratiqué : les champs du minage (tout Site, une part de Vente) cèdent la place à la mention, et à
        # l'invitation (décision 15)
        self.mining_note = QFrame()
        self.mining_note.setObjectName("filterGroup")
        note_box = QVBoxLayout(self.mining_note)
        note_box.setContentsMargins(8, 4, 8, 6)
        note_box.setSpacing(4)
        self.mining_note_label = QLabel(tr(present.MINING_FILTERS_HIDDEN))
        self.mining_note_label.setWordWrap(True)
        self.mining_note_label.setMaximumWidth(320)
        note_box.addWidget(self.mining_note_label)
        activities = QPushButton(tr("Modifier mes activités"))
        self.mining_activities_button = activities  # son infobulle nomme la case du minage
        self._show_mining_note_terms()
        activities.clicked.connect(self.open_profile_editor)
        note_box.addWidget(activities, 0, Qt.AlignmentFlag.AlignLeft)
        note_box.addStretch(1)
        self.mining_note.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        flow.addWidget(self.mining_note)
        for key in ("site", "sale", "powerplay", "checks"):
            flow.addWidget(groups[key])
        self._restyle_filters_panel()
        self.filters_panel.setVisible(False)
        layout.addWidget(self.filters_panel)

    @staticmethod
    def _amount_box(step: int, suffix: str, nothing: str) -> QSpinBox:
        """Un montant du panneau avancé (prix, demande), écrit comme sa puce : 0 ne filtre pas et se dit en clair."""
        box = destinations_qt.AmountBox()
        box.setRange(0, 100_000_000)
        box.setSingleStep(step)
        box.setSuffix(suffix)
        box.setSpecialValueText(nothing)
        return box

    def _restyle_filters_panel(self) -> None:
        for group in self.filter_groups.values():
            group.restyle()
        # une vérification exigée se voit quel que soit le thème : bord et texte de la couleur d'accent
        accent = theme.color("accent")
        for button in self.verif_buttons.values():
            button.setStyleSheet(
                f"QToolButton:checked {{ color: {accent}; border: 1px solid {accent}; border-radius: 3px;"
                " padding: 2px 4px; font-weight: 600; }"
            )
        self.mining_note.setStyleSheet(theme.frame_style("filterGroup", hover=False))
        self.mining_note_label.setStyleSheet(theme.muted_style())

    def _build_active_row(self, layout: QVBoxLayout) -> None:
        """Zone C, à la suite des filtres rapides sur leur rangée : une puce « libellé : valeur ✕ » par filtre avancé
        qui filtre (visible panneau fermé), la mention des filtres de minage masqués, puis le tri : « Tri : » (son mode
        d'emploi en infobulle) et une puce par niveau. L'avertissement du tri, dessous, n'apparaît que lorsqu'il
        sert."""
        self.filter_chips: list[QToolButton] = []
        self.sort_chips: list[QToolButton] = []
        self.mining_hidden = QLabel(tr(present.MINING_FILTERS_HIDDEN))
        self.sort_label = QLabel("")
        self.sort_label.setToolTip(
            tr(
                "Clic sur un en-tête : trier sur la colonne ; re-clic : inverser ; Maj+clic : ajouter un niveau (il"
                " départage les égalités du précédent) ; Ctrl+clic : retirer la colonne. ✕ sur une puce : retirer ce"
                " niveau."
            )
        )
        self.engine_order_button = QPushButton(tr("Classement conseillé"))
        self.engine_order_button.setToolTip(tr("Revenir au rang calculé : statut, score, prix, RES, distance"))
        self.engine_order_button.clicked.connect(self.reset_sort)
        # « Tri : », ses puces et « Classement conseillé » passent à la ligne d'un bloc : jamais le libellé seul
        self.sort_box = pair(self.sort_label, self.engine_order_button)
        self._active_signature: tuple[Any, ...] | None = None
        self.sort_hint_label = QLabel("")
        self.sort_hint_label.setWordWrap(True)
        self.sort_hint_label.setVisible(False)
        layout.addWidget(self.sort_hint_label)

    def _build_rows_footer(self, layout: QVBoxLayout) -> None:
        """Page navigation and the number of rows in the admitted ranking."""
        self.rows_footer = QWidget()
        footer = QVBoxLayout(self.rows_footer)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(2)
        self.rows_label = QLabel("")
        self.rows_label.setWordWrap(True)
        self.rows_label.setFixedHeight(self.rows_label.fontMetrics().lineSpacing() * 2 + 4)
        self.previous_page_button = QPushButton(tr("Précédent"))
        self.next_page_button = QPushButton(tr("Suivant"))
        self.previous_page_button.setEnabled(False)
        self.next_page_button.setEnabled(False)
        self.previous_page_button.clicked.connect(lambda: self.set_candidate_page(self.page_index - 1))
        self.next_page_button.clicked.connect(lambda: self.set_candidate_page(self.page_index + 1))
        self.page_number_label = QLabel(tr("Page {0}").format(1))
        self.page_size_label = QLabel(tr("Lignes par page"))
        self.page_size_combo = QComboBox()
        self.page_size_label.setBuddy(self.page_size_combo)
        for size in present.PAGE_SIZE_CHOICES:
            self.page_size_combo.addItem(present.integer_text(size), size)
        self._set_page_size_combo(getattr(self, "row_limit", present.PAGE_SIZE_DEFAULT))
        self.page_size_combo.currentIndexChanged.connect(
            lambda _index: self.set_row_limit(self.page_size_combo.currentData())
        )
        self.table_hint = ElidedLabel("")
        controls = QWidget()
        control_row = FlowLayout(controls)
        control_row.addWidget(pair(self.previous_page_button, self.page_number_label, self.next_page_button, spacing=2))
        control_row.addWidget(pair(self.page_size_label, self.page_size_combo, spacing=2))
        footer.addWidget(controls)
        status = QHBoxLayout()
        status.setContentsMargins(0, 0, 0, 0)
        status.setSpacing(12)
        status.addWidget(self.rows_label)
        status.addWidget(self.table_hint, 1)
        footer.addLayout(status)
        layout.addWidget(self.rows_footer)

    def _build_destinations_profile(self, layout: QVBoxLayout) -> None:
        """Zone A, « Ce que j'évalue » : pour qui et avec quoi le classement est calculé, en une ligne de résumé en
        lecture (puissance, activités pratiquées, méthodes de minage, soute, pad de ton vaisseau, départ des
        distances) ; « Modifier ▾ » ouvre l'éditeur en encart (`destinations_qt.ProfileEditor`, « Appliquer » : un seul
        recalcul par modification) ; à droite, de quand date le classement (pastille neutre sous
        `present.FRESH_RANKING_HOURS`, en avertissement au-delà ou quand il a été calculé avec autre chose que ce que
        tu évalues) et « Recalculer », un calcul local (D168 n'interdit qu'un « maintenant » pour un service
        communautaire). La zone est une carte, son titre dans le rôle des titres de groupe, comme celui de « Ce que
        j'affiche » : on distingue d'un coup d'œil ce qui se calcule de ce qui ne fait que s'afficher."""
        self.profile_bar = _RankingProfileBar()
        self.profile_bar.setObjectName("profileBar")
        profile = QVBoxLayout(self.profile_bar)
        profile.setContentsMargins(12, 4, 8, 4)
        profile.setSpacing(4)
        summary = QHBoxLayout()
        profile.addLayout(summary)
        row = FlowLayout()
        row.setContentsMargins(0, 0, 0, 0)
        profile.addLayout(row)
        title = QLabel(tr("Ce que j'évalue"))
        theme.set_font(title, "subtitle")
        title.setToolTip(tr(present.PROFILE_HELP))
        # un départ sans coordonnées, ou aucun départ : dit à part, en couleur d'avertissement, avant le résumé
        self.profile_warning = ElidedLabel("")
        self.profile_warning.setToolTip(
            tr(present.REFERENCE_HELP) + "\n" + tr("« Modifier ▾ » pour choisir un point de départ connu.")
        )
        self.profile_warning.setVisible(False)
        self.profile_summary = ElidedLabel("")
        self.profile_summary.setToolTip(tr(present.PROFILE_HELP))
        self.profile_button = QToolButton()
        self.profile_button.setText(tr("Modifier") + " ▾")
        self.profile_button.setToolTip(
            tr(
                "Ta puissance, tes activités, tes méthodes de minage, ta soute, le pad de ton vaisseau et le départ des"
                " distances, dans un encart ; « Appliquer » enregistre et relance le classement une seule fois"
            )
        )
        self.profile_button.clicked.connect(self.open_profile_editor)
        powers = sorted(set(self.rules.headquarters) | ({self.engine.power} if self.engine.power else set()))
        self.profile_editor = destinations_qt.ProfileEditor(self, powers, self.rules, self.apply_profile)
        self.profile_editor.profile_committed.connect(self._profile_applied)
        self._profile_roles_serial = 0
        self._profile_roles_open = False
        self._profile_roles_inflight = False
        self._profile_roles_attempted_generation = None
        self.profile_editor.editor_closed.connect(self._retire_profile_roles_read)
        self.profile_editor.roles_retry_requested.connect(self._request_profile_roles)
        spacer = QWidget()  # la place qui reste sur la ligne : la fraîcheur et « Recalculer » vont à droite
        self.freshness = QLabel("")
        self.freshness.setTextFormat(Qt.TextFormat.PlainText)
        self._freshness_style = ""
        self._last_run: dict[str, Any] | None = None
        self._table_error: str | None = None
        self._ranking_running = False
        self.recompute_button = QPushButton(tr("Demander le recalcul global"))
        self.recompute_button.clicked.connect(self.recompute_destinations)
        summary.addWidget(title)
        summary.addWidget(self.profile_warning)
        summary.addWidget(self.profile_summary, 1)
        summary.addWidget(self.profile_button)
        self.mineral_search_button = QPushButton(tr(mineral_search_qt.view.TITLE))
        self.mineral_search_button.clicked.connect(self.open_mineral_search)
        row.addWidget(self.mineral_search_button)
        self.rare_nearby_button = QPushButton(tr(rare_nearby_qt.TITLE))
        self.rare_nearby_button.clicked.connect(self.open_rare_nearby)
        row.addWidget(self.rare_nearby_button)
        self.local_ranking_button = QPushButton(tr("Calculer autour du départ"))
        self.local_ranking_button.clicked.connect(self.calculate_local_ranking)
        row.addWidget(self.local_ranking_button)
        self.global_ranking_button = QPushButton(tr("Afficher le classement global"))
        self.global_ranking_button.clicked.connect(self.show_global_ranking)
        policy = self.global_ranking_button.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.global_ranking_button.setSizePolicy(policy)
        self._set_global_return_available(False)
        row.addWidget(self.global_ranking_button)
        row.addWidget(spacer, 1)
        # la pastille et le bouton qui la corrige passent à la ligne d'un bloc, jamais « Recalculer » seul
        self.freshness_pair = _ranking_freshness_pair(self.freshness, self.recompute_button)
        # Reserve a stable width for the controls. Long messages can wrap to their actual height.
        self.freshness.setFixedWidth(self.freshness.fontMetrics().horizontalAdvance("M" * 26))
        self.freshness.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.freshness_pair)
        layout.addWidget(self.profile_bar)
        self.ranking_scope_help = QLabel(
            tr(
                "La distance filtre les lignes affichées. Elle sert aussi de rayon lorsque tu demandes le calcul"
                " autour du départ. Le nom recherché ne change pas le départ."
            )
        )
        self.ranking_scope_help.setTextFormat(Qt.TextFormat.PlainText)
        self.ranking_scope_help.setWordWrap(True)
        layout.addWidget(self.ranking_scope_help)
        self.local_ranking_status = QLabel(tr("Affiché : classement global"))
        self.local_ranking_status.setTextFormat(Qt.TextFormat.PlainText)
        self.local_ranking_status.setWordWrap(True)
        self.local_ranking_status.setMinimumHeight(self.local_ranking_status.fontMetrics().lineSpacing() * 2)
        policy = self.local_ranking_status.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.local_ranking_status.setSizePolicy(policy)
        layout.addWidget(self.local_ranking_status)
        self.local_global_status = QLabel("")
        self.local_global_status.setTextFormat(Qt.TextFormat.PlainText)
        self.local_global_status.setWordWrap(True)
        self.local_global_status.setMinimumHeight(self.local_global_status.fontMetrics().lineSpacing())
        layout.addWidget(self.local_global_status)
        self._profile_style = ""
        self._show_profile()
        self._show_freshness()

    def open_mineral_search(self) -> None:
        """Open the local extraction search within the Destinations screen."""
        self.destinations_stack.setCurrentWidget(self.mineral_search_panel)
        self.mineral_search_panel.activate()

    def _set_global_return_available(self, available: bool) -> None:
        self.global_ranking_button.setEnabled(available)
        label = tr("Afficher le classement global") if available else tr("Affiché : classement global")
        self.global_ranking_button.setToolTip(label)

    def calculate_local_ranking(self) -> None:
        """Request a complete, separately owned ranking for the selected radius."""
        self._start_local_ranking(self._current_filter().max_distance, preview=False)

    def _maybe_start_nearby_preview(self) -> None:
        received = self._global_admission or {}
        if (
            self._nearby_preview_dismissed
            or self._local_scope is not None
            or received.get("state") != "unavailable"
            or received.get("head_presence") != "absent"
            or _global_read_failed(received)
            or received.get("previous_snapshot_at")
            or not self._ranking_page_exposed()
        ):
            return
        reference = self._local_reference_info or {}
        job = self.engine.ranking_job_state()
        if (
            not reference.get("known")
            or not reference.get("name")
            or not job.get("running")
            or not self.engine.ranking_origin_ready()
        ):
            return
        attempt = (reference["name"], job.get("last_started_at"), self.engine._local_ranking.context_stamp())
        if self._nearby_preview_attempt != attempt and self.engine.ranking_epoch_matches(received.get("epoch")):
            self._nearby_preview_attempt = attempt
            self._start_local_ranking(FIRST_RANKING_RADIUS_LY, preview=True)

    def _start_local_ranking(self, radius: float | None, *, preview: bool) -> None:
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        self._invalidate_first_paint()
        reference = getattr(self, "_local_reference_info", None) or {}
        if radius is None:
            self.local_ranking_status.setText(tr("Choisis un rayon en AL pour calculer un classement local."))
            self.local_ranking_status.setVisible(True)
            return
        if not reference.get("known") or not reference.get("name"):
            self.local_ranking_status.setText(tr("Choisis un point de départ dont les coordonnées sont connues."))
            self.local_ranking_status.setVisible(True)
            return
        self._nearby_preview = preview
        if not preview:
            self._nearby_preview_dismissed = True
        owner = self.engine._local_ranking
        authority = self.engine._local_scope_authority
        revoked = False
        try:
            receipt = owner.issue_scope_receipt(authority)
            revoked = True
            scope = owner.observe(authority, receipt, reference["name"], float(radius))
        except Exception:  # noqa: BLE001 - do not expose technical or private details in the window
            self._nearby_preview = False
            had_local = self._local_mode
            if revoked:
                self._local_scope = None
                self._local_request = None
                self._local_mode = False
                self._local_running = False
            if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
                return
            if revoked:
                if had_local:
                    self._set_global_return_available(False)
                    self._hide_local_ranking()
                self._schedule_local_cleanup()
                self.refresh_candidates()
            self.local_ranking_status.setText(
                tr("Affiché : classement global") if preview else tr("Le calcul local ne peut pas démarrer. Réessaie.")
            )
            self.local_ranking_status.setVisible(True)
            self._show_local_global_status(self.engine.ranking_job_state())
            return
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            self._local_scope = None
            self._local_request = None
            self._local_mode = False
            self._local_running = False
            return
        self._local_scope = scope
        self._local_running = True
        if self._local_mode:
            self._local_mode = False
            self._local_request = None
            self._set_global_return_available(False)
            self._hide_local_ranking()
            self.refresh_candidates()
        self.local_ranking_status.setText(
            (
                tr("Recherche dans un rayon de {1} AL autour de {0} pendant le premier calcul global…")
                if preview
                else tr("Calcul local en cours pour {0} · {1} AL.")
            ).format(scope.center_name, present.amount_text(radius))
        )
        self.local_ranking_status.setVisible(True)
        self._show_local_global_status(self.engine.ranking_job_state())
        limits = local_ranking_store.Limits(
            rows=8000,
            row_bytes=4 * 1024 * 1024,
            total_bytes=256 * 1024 * 1024,
            database_bytes=512 * 1024 * 1024,
            free_reserve=512 * 1024 * 1024,
            page_rows=present.ROWS_MAX,
            page_input_bytes=640 * 1024 * 1024,
            choices_input_bytes=256 * 1024 * 1024,
        )

        def compute() -> tuple[Any, Any, Any]:
            try:
                request = owner.request(scope)
                owner.compute(request, limits)
                choices, _freshness = owner.choices(request)
                return scope, request, choices
            except Exception as exc:  # noqa: BLE001 - preserve the scope even on asynchronous failure
                return scope, None, exc

        self._appliers["local_ranking"] = self._apply_local_ranking
        if self.local_ranking_views is None:
            self._apply_local_ranking(compute())
        else:
            self.local_ranking_views.request("local_ranking", compute)

    def _apply_local_ranking(self, result: tuple[Any, Any, Any]) -> None:
        scope, request, choices = result
        if scope is not self._local_scope or self.quitting or self._local_stopping or self.engine.stop_event.is_set():
            return
        self._local_running = False
        if request is None or not self.engine._local_ranking.is_request_current(request):
            if self._nearby_preview:
                self._return_to_global()
                return
            if isinstance(choices, local_ranking_store.LocalResourceLimit):
                message = tr(
                    "Le calcul local a dépassé une limite de ressources. Tu peux réessayer avec un rayon plus petit."
                )
            else:
                message = tr("Le calcul local n'a pas pu être terminé. Réessaie.")
            self.local_ranking_status.setText(message)
            return
        self._retire_ranking_choices()
        self._local_request = request
        self._local_mode = True
        self._set_global_return_available(True)
        self._table_quick = None
        self._repopulate_filters(choices)
        if self._nearby_preview and not self._ranking_page_exposed():
            self._ranking_choices_due = True
        else:
            self.refresh_candidates_table(force=True)

    def show_global_ranking(self) -> None:
        self._nearby_preview_dismissed = True
        self._return_to_global()

    def _return_to_global(self) -> None:
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        self._invalidate_first_paint()
        preview = self._nearby_preview
        self._nearby_preview = False
        try:
            self.engine._local_ranking.issue_scope_receipt(self.engine._local_scope_authority)
        except ValueError:
            if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
                self._local_scope = None
                self._local_request = None
                self._local_mode = False
                self._local_running = False
                return
            raise
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            self._local_scope = None
            self._local_request = None
            self._local_mode = False
            self._local_running = False
            return
        self._local_scope = None
        self._local_request = None
        self._local_mode = False
        self._local_running = False
        self._show_local_global_status(self.engine.ranking_job_state())
        self._schedule_local_cleanup()
        self._set_global_return_available(False)
        self.local_ranking_status.setText(tr("Affiché : classement global"))
        self._table_quick = None
        self._hide_local_ranking()
        if preview and not self._ranking_page_exposed():
            self._ranking_choices_due = True
        else:
            self.refresh_candidates()

    def _schedule_local_cleanup(self) -> None:
        """Retire private files away from the user interface after leaving local mode."""
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        cleanup = self.engine._local_ranking.cleanup_retired
        if self.local_ranking_views is None:
            cleanup()  # synchronous test mode only
            return
        self._appliers["local_cleanup"] = lambda _result: None
        self.local_ranking_views.request("local_cleanup", cleanup)

    def _leave_changed_local_ranking(self, message: str) -> None:
        preview = self._nearby_preview
        self._return_to_global()
        if not preview:
            self.local_ranking_status.setText(message)
            self.local_ranking_status.setVisible(True)

    def _hide_local_ranking(self) -> None:
        """Never leave a revoked local result painted as if it remained admissible."""
        self.visible_rows = []
        self.candidates_table.setRowCount(0)
        self.table_signature = None
        self._last_run = None
        self._ranking_display_state = "unavailable"
        self._ranking_snapshot_at = None
        self._empty_inputs = {
            "run": None,
            "filtered": 0,
            "total": 0,
            "known_systems": None,
            "ranking_state": "unavailable",
        }
        self._show_candidate_detail()
        self._show_empty()
        self._show_freshness()

    def _local_action_ready(self) -> bool:
        """Reject gestures while a page is pending or its local generation is revoked."""
        if (
            self._local_stopping
            or self.quitting
            or self.engine.stop_event.is_set()
            or getattr(self, "_page_pending_previous", None) is not None
            or getattr(self, "_page_context_pending", False)
        ):
            return False
        if not self._local_mode:
            return True
        request = self._local_request
        if request is not None and self.engine._local_ranking.is_request_current(request):
            return True
        self._leave_changed_local_ranking(tr("Le contexte a changé. Calcule à nouveau pour ce rayon."))
        return False

    def _publish_rare_nearby(self, result: rare_nearby.Result) -> None:
        """Adopt on the UI thread, retiring caches before notifying either controller."""
        if self.quitting or self._rare_stopping:
            return
        publication = rare_nearby_registry.publish(
            self._nearby_registry, result, known_source=self.engine.rare_nearby_ram_key()
        )
        self._nearby_registry = publication.state
        for center in publication.retired_centres:
            for each in getattr(self, "sheets", ()):
                each.rare_circuit.nearby_retired(center)
        for center in publication.changed_centres:
            for each in getattr(self, "sheets", ()):
                each.rare_circuit.nearby_changed(center)

    def _nearby_reference(self, owner: rare_nearby_registry.Owner, address: int | None) -> NearbyReference | None:
        """Capture RAM only; incompatible sources retire caches before a lookup."""
        self._nearby_registry = rare_nearby_registry.bind_owner(self._nearby_registry, owner, address)
        if self._nearby_registry.entries:
            publication = rare_nearby_registry.clear_incompatible_source(
                self._nearby_registry, known_source=self.engine.rare_nearby_ram_key()
            )
            self._nearby_registry = publication.state
            for center in publication.retired_centres:
                for each in getattr(self, "sheets", ()):
                    each.rare_circuit.nearby_retired(center)
        return rare_nearby_registry.reference_for(self._nearby_registry, address) if address is not None else None

    def _release_nearby_owner(self, owner: rare_nearby_registry.Owner) -> None:
        """Release a controller's protected centre without withdrawing received data."""
        self._nearby_registry = rare_nearby_registry.bind_owner(self._nearby_registry, owner, None)

    def open_rare_nearby(self) -> None:
        """Open the local, dated search without changing the ranking."""
        self.destinations_stack.setCurrentWidget(self.rare_nearby_panel)
        self.rare_nearby_panel.activate()

    def return_to_destinations_ranking(self) -> None:
        """Restore the existing ranking, including its filter and selection state."""
        button = (
            self.rare_nearby_button
            if self.destinations_stack.currentWidget() is self.rare_nearby_panel
            else self.mineral_search_button
        )
        self.destinations_stack.setCurrentWidget(self.candidates_rank_page)
        button.setFocus(Qt.FocusReason.OtherFocusReason)
        self._invalidate_periodic_candidates()
        self._refresh_returned_ranking()

    def _profile_state(self, *, legacy_ship: bool = True) -> dict[str, Any]:
        """Ce que le moteur évalue maintenant, pour l'éditeur « Modifier ▾ » et le résumé : le départ choisi, vide quand
        les distances suivent ta position."""
        try:
            info = self.engine.reference_info()
        except Exception:  # noqa: BLE001 - base absente au premier lancement : le départ se dit sans coordonnées
            info = None
        try:
            ship = self.engine.mining_ship() if legacy_ship else None
        except Exception:  # noqa: BLE001 - le résumé se passe du vaisseau de minage plutôt que de ne pas s'afficher
            ship = None
        return {
            "mining_ship": ship,
            "power": self.engine.power,
            "activities": frozenset(self.engine.activities),
            "methods": frozenset(self.engine.mining_methods),
            "capacity": self.engine.mining_capacity or 0,
            "pad": self.engine.settings.required_pad,
            "reference": info["name"] if info and info.get("mode") == "choisi" else "",
            "reference_info": info,
            "default_reference": self.engine.profile_reference,  # le texte d'aide du point de départ vide
        }

    def _show_profile(self, info: dict[str, Any] | None = None) -> None:
        """La ligne de résumé de « Ce que j'évalue » (`present.profile_summary`), texte entier en infobulle quand elle
        se coupe, et l'avertissement du départ à part (`present.reference_warning`), en couleur d'avertissement."""
        roles = present.role_profile(self.engine.role_snapshot())
        state = self._profile_state(legacy_ship=roles.status == "absent")
        reference = info if info is not None else state["reference_info"]
        self._local_reference_info = dict(reference) if isinstance(reference, dict) else None
        self.profile_summary.setText(
            present.profile_summary(
                power=state["power"],
                activities=state["activities"],
                methods=state["methods"],
                capacity=state["capacity"],
                pad=state["pad"],
                reference=reference,
                mining_ship=state["mining_ship"],
                role_profile=roles,
            )
        )
        warning = present.reference_warning(reference, ranked=self._last_run is not None)
        # l'écart entre ton réglage et ton dernier vaisseau de minage, dit sans rien changer (D195)
        gap = (
            present.mining_ship_warning(
                activities=state["activities"],
                methods=state["methods"],
                capacity=state["capacity"],
                ship=state["mining_ship"],
            )
            if roles.status == "absent"
            else ""
        )
        self.profile_warning.setText("   ".join(text for text in (warning, gap) if text))
        self.profile_warning.setVisible(bool(warning or gap))
        tips = [tr(present.REFERENCE_HELP) + "\n" + tr("« Modifier ▾ » pour choisir un point de départ connu.")]
        if gap:
            tips.insert(0, tr(present.MINING_SHIP_HELP))
        self.profile_warning.setToolTip("\n\n".join(tips))
        style = theme.frame_style("profileBar", hover=False)
        if style != self._profile_style:  # la palette du moment (thème clair ou sombre)
            self._profile_style = style
            self.profile_bar.setStyleSheet(style)
            self.profile_warning.setStyleSheet(f"color: {theme.color('warn')};")

    def _show_local_global_status(self, job_state: dict[str, Any]) -> None:
        """Keep a received global result distinct from the currently displayed local one."""
        if not hasattr(self, "local_global_status"):
            return
        received = self._global_admission
        progress = _destination_progress(self, job_state)
        showing_progress = (
            progress
            and not getattr(self, "_local_mode", False)
            and received
            and received["state"] == "unavailable"
            and not _global_read_failed(received)
            and not self._table_error
            and job_state.get("last_status") != "erreur"
            and not received.get("previous_snapshot_at")
        )
        visible = not self._local_stopping and not showing_progress
        self.local_global_status.setVisible(visible)
        if not visible:
            return
        if received is None:
            text = tr("Classement global — état non encore reçu")
        elif received.get("state") == "historical":
            saved = getattr(self, "_historical_context", None) or {}
            moment = present._fmt_moment(received["snapshot_at"])
            if saved.get("activity_preview"):
                text = tr("Aperçu du {0} · seules les activités sélectionnées déjà en tête sont affichées.").format(
                    moment
                )
            else:
                text = tr("Résultat précédent du {0} — réglages actuels non vérifiés.").format(moment)
            if progress and not getattr(self, "_local_mode", False):
                text += " " + tr(present.RANKING_AUTOMATIC_DETAIL)
            text += "\n" + present.historical_ranking_context(saved)
            if not saved.get("activity_preview"):
                text += "\n" + tr(
                    "Les notes gardent la langue du calcul d'origine. Ouvre une fiche pour une nouvelle évaluation."
                )
        elif _global_read_failed(received):
            text = tr("Classement global — dernière lecture en échec")
        elif received["state"] == "unavailable":
            text = tr("Classement global — dernier état reçu : indisponible")
        elif present.valid_snapshot_time(received.get("snapshot_at")):
            text = tr("Classement global — dernier résultat reçu : calculé le {0}").format(
                present._fmt_moment(received["snapshot_at"])
            )
        else:
            text = tr("Classement global — dernier résultat reçu : date de calcul inconnue")
        if (
            received is not None
            and present.valid_snapshot_time(received.get("previous_snapshot_at"))
            and received["read_failed"]
            and received.get("state") != "historical"
        ):
            text += " · " + tr("résultat précédent calculé le {0}").format(
                present._fmt_moment(received["previous_snapshot_at"])
            )
        if job_state.get("running") and (
            not received or received["state"] != "historical" or getattr(self, "_local_mode", False)
        ):
            text += " · " + tr("calcul global en cours")
        elif progress == "scheduled" and getattr(self, "_local_mode", False):
            text += " · " + present.ranking_progress_title(progress)
        if job_state.get("last_status") == "erreur":
            text += " · " + tr("dernier calcul global en échec")
        self.local_global_status.setText(text)

    def _show_freshness(self) -> None:
        """La pastille de fraîcheur du classement (`present.ranking_freshness`), neutre ou en avertissement."""
        job_state = self.engine.ranking_job_state()
        self._show_local_global_status(job_state)
        progress = _destination_progress(self, job_state)
        if hasattr(self, "recompute_button"):
            self._show_recompute(job_state)
            # Paging may append a read error to the dated result. Reserve its space only while showing that table.
            dated_table = getattr(self, "_ranking_display_state", None) in (
                "current",
                "dated",
            ) and present.valid_snapshot_time(getattr(self, "_ranking_snapshot_at", None))
            self.freshness.setMinimumHeight(3 * self.freshness.fontMetrics().lineSpacing() + 8 if dated_table else 0)
        if getattr(self, "_ranking_display_state", None) == "historical":
            failed = bool(self._table_error) or _global_read_failed(self._global_admission)
            if progress and not failed:
                self.freshness.setText(present.ranking_progress_title(progress))
            else:
                self.freshness.setText(
                    tr("Résultat précédent · vérification indisponible")
                    if failed
                    else tr("Résultat précédent · réglages non vérifiés")
                )
            self.freshness.setToolTip(
                tr("Ce résultat conservé n'est pas une recommandation avec tes réglages actuels.")
            )
            style = theme.chip_style(theme.color("warn")) if failed else theme.muted_style()
            if style != self._freshness_style:
                self._freshness_style = style
                self.freshness.setStyleSheet(style)
            return
        fresh = present.ranking_freshness(
            self._last_run,
            self.engine.clock(),
            power=self.engine.power,
            activities=self.engine.activities,
            methods=self.engine.mining_methods,
            pad=self.engine.settings.required_pad,
            running=self._ranking_running,
            error=self._table_error,
            jobs=self.engine.settings.jobs_enabled,
            terms_lang=terms.current(),
            selection_stamp=getattr(self, "_market_selection_stamp", None),
            prose=self.engine.ranking_prose(),
            job_state=job_state,
            role_profile=present.role_profile(self.engine.role_snapshot()),
        )
        state = getattr(self, "_ranking_display_state", None)
        if state in ("local_current", "local_dated") and getattr(self, "_ranking_snapshot_at", None):
            fresh = {
                "text": tr("Local partiel"),
                "tip": tr("La date est celle du calcul. Les prix et observations ont chacun leur propre date."),
                "tone": "warn" if state == "local_dated" else "muted",
            }
            if state == "local_dated":
                fresh["tip"] += "\n" + tr("Les données ont changé depuis ce calcul.")
        if state in ("current", "dated") and getattr(self, "_ranking_snapshot_at", None):
            moment = present._fmt_moment(self._ranking_snapshot_at)
            fresh = {
                "text": tr("Classement calculé le {0} · actualité non garantie").format(moment),
                "tip": tr("La date est celle du calcul. Les prix et observations ont chacun leur propre date.")
                + "\n"
                + fresh["tip"],
                "tone": "warn" if state == "dated" else "muted",
            }
        elif state in ("current", "dated", "unavailable"):
            fresh = {
                "text": tr("Classement indisponible"),
                "tip": tr("Le classement ne peut pas être utilisé avec les données et réglages actuels."),
                "tone": "warn",
            }
        if (
            progress
            and state in (None, "unavailable")
            and not self._table_error
            and (progress == "computing" or job_state.get("last_status") != "erreur")
            and not _global_read_failed(getattr(self, "_global_admission", None))
        ):
            fresh = {
                "text": present.ranking_progress_title(progress),
                "tip": tr(present.RANKING_AUTOMATIC_DETAIL),
                "tone": "muted",
            }
        elif state in ("current", "dated", "unavailable"):
            if self._table_error:
                fresh["text"] += " · " + tr("lecture impossible")
                fresh["tip"] += "\n" + tr("Lecture impossible : {0}").format(self._table_error)
                fresh["tone"] = "warn"
            elif self._ranking_running or job_state.get("running"):
                fresh["text"] += " · " + tr("calcul en cours")
            elif job_state.get("last_status") == "erreur":
                fresh["text"] += " · " + tr("dernier calcul en erreur")
                fresh["tone"] = "warn"
            elif job_state.get("available") and job_state.get("requested") is not None:
                fresh["text"] += " · " + tr("recalcul demandé")
        if self.freshness.text() != fresh["text"]:
            self.freshness.setText(fresh["text"])
        self.freshness.setToolTip(fresh["tip"])
        style = theme.muted_style() if fresh["tone"] == "muted" else theme.chip_style(theme.color(fresh["tone"]))
        if style != self._freshness_style:
            self._freshness_style = style
            self.freshness.setStyleSheet(style)

    def open_profile_editor(self, *_args: Any, anchor: QWidget | None = None, roles: bool = False) -> None:
        """Open the shared editor without replacing either part of a draft."""
        # The editor needs the departure name and mode, not the database lookup
        # for its coordinates or the last mining ship used by the summary bar.
        try:
            name, mode = self.engine.departure()
            info = {"name": name, "mode": mode}
        except Exception:  # noqa: BLE001 - keep the existing empty-departure fallback
            info = None
        self.profile_editor.load(
            {
                "power": self.engine.power,
                "activities": frozenset(self.engine.activities),
                "methods": frozenset(self.engine.mining_methods),
                "capacity": self.engine.mining_capacity or 0,
                "pad": self.engine.settings.required_pad,
                "reference": info["name"] if info and info.get("mode") == "choisi" else "",
                "reference_info": info,
                "default_reference": self.engine.profile_reference,
            }
        )
        self.profile_editor.open_below(anchor or self.profile_button, roles=roles)
        self._profile_roles_open = True
        self._request_profile_roles()

    def _request_profile_roles(self) -> None:
        """Read a single editor context, without replacing a draft or an in-flight read."""
        if not self._profile_roles_open or self._profile_roles_inflight or self.quitting:
            return
        if not self.profile_editor.begin_roles_read():
            return
        self._profile_roles_serial += 1
        serial = self._profile_roles_serial
        attempted = self.engine.role_editor_generation()
        self._profile_roles_attempted_generation = attempted
        self._profile_roles_inflight = True

        def compute() -> dict[str, Any]:
            reason = None
            try:
                value = self.engine.role_editor_context()
            except RoleEditorReadFailure as exc:
                value = None
                reason = exc.reason
            except Exception:  # noqa: BLE001 - a failed role read is shown in the editor
                value = None
                reason = "acquisition_failed"
            return {"serial": serial, "value": value, "reason": reason}

        def receive(result: Any) -> None:
            if serial != self._profile_roles_serial or self.quitting:
                return
            if isinstance(result, Mapping) and result.get("serial") != serial:
                return
            if not isinstance(result, Mapping):
                self._profile_roles_inflight = False
                self.profile_editor.roles_read_failed()
                return
            self._profile_roles_inflight = False
            context = result.get("value")
            current_generation = self.engine.role_editor_generation()
            if (
                not isinstance(context, Mapping)
                or context.get("stamp") != self.engine.role_context_stamp()
                or current_generation != attempted
            ):
                reason = result.get("reason")
                if reason not in {
                    "version_unavailable",
                    "inputs_changed",
                    "identity_changed",
                    "generation_changed",
                    "ram_changed",
                    "acquisition_failed",
                }:
                    reason = "generation_changed" if current_generation != attempted else "context_not_received"
                log.warning("Profile roles read refused: request=%s reason=%s", serial, reason)
                self.profile_editor.roles_read_failed()
                current = self.engine.role_context_stamp()
                if current and current[0] == "received" and current_generation != attempted:
                    self._request_profile_roles()
                return
            vehicles = tuple(
                VehicleChoice(key, tr("Véhicule planétaire ({0} t)").format(capacity), False)
                for key, capacity in self.rules.rhino.vehicles.items()
            )
            self.profile_editor.load_roles(context, vehicles=vehicles)

        self._request_view("profile_roles", compute, receive)

    def _retire_profile_roles_read(self) -> None:
        """Do not let an earlier view response alter a later editor opening."""
        self._profile_roles_serial += 1
        self._profile_roles_open = False
        self._profile_roles_inflight = False
        self._profile_roles_attempted_generation = None

    def apply_profile(self, values: dict[str, Any]) -> dict[str, Any] | str:
        """Submit one atomic edit; durable receipts alone update the window."""
        role_arguments = {key: values[key] for key in ("ship_roles_document", "ship_roles_expected") if key in values}
        try:
            return self.engine.set_profile(
                power=values.get("power"),
                activities=values.get("activities"),
                methods=values.get("methods"),
                capacity=values.get("capacity", 0),
                pad=values.get("pad"),
                reference=values.get("reference", ""),
                **role_arguments,
            )
        except Exception as exc:  # noqa: BLE001 - keep the refusal beside the draft
            return tr("non appliqué : {0}").format(i18n.reason(exc))

    def _profile_applied(self, result: object) -> None:
        """Project a successful shared-editor receipt after its commit."""
        if not isinstance(result, Mapping):
            return
        changed = result.get("changed") or []
        if not changed:
            self.statusBar().showMessage(tr("rien n'a changé"), 4000)
            return
        if set(changed) - {"ship_roles"}:
            self.sheet_cache.invalidate()
            for each in self.sheets:
                each.invalidate_cache()
            self.mineral_search_panel.mark_stale()
        names = {
            "power": tr("puissance"),
            "activities": tr("activités"),
            "methods": tr("méthodes de minage"),
            "capacity": tr("soute"),
            "pad": tr("pad"),
            "reference": tr("départ"),
            "ship_roles": tr("vaisseaux par activité"),
        }
        if "activities" in changed or "methods" in changed:
            self._sync_activity_widgets()
        self.table_signature = None
        self._show_profile(result.get("reference"))
        self._show_freshness()
        self.statusBar().showMessage(
            tr("enregistré : {0} ; mise à jour du classement…").format(", ".join(names[key] for key in changed))
        )
        self.refresh_candidates_table(force=True)
        for each in self.sheets:
            each._guide_event()

    def _show_recompute(self, job_state: Mapping[str, Any] | None = None) -> None:
        """Keep the request available between runs and explain an already queued or running job."""
        jobs = self.engine.settings.jobs_enabled
        if job_state is None:
            job_state = self.engine.ranking_job_state()
        progress = _destination_progress(self, job_state)
        self.recompute_button.setVisible(not progress)
        self.recompute_button.setEnabled(jobs and not progress)
        self.recompute_button.setToolTip(tr(present.LOCAL_RECOMPUTE_HELP if jobs else present.JOBS_OFF_TEXT))

    def recompute_destinations(self) -> None:
        """Request the existing local candidate job and report its actual scheduler state."""
        if not self.engine.settings.jobs_enabled:
            self.statusBar().showMessage(tr("tâches automatiques coupées : le classement ne se recalcule pas"), 8000)
            return
        try:
            if not _destination_progress(self, self.engine.ranking_job_state()):
                self.engine.request("candidates")
        except KeyError:  # le moteur n'a pas encore déclaré ses tâches
            self.statusBar().showMessage(tr("le moteur démarre : réessaie dans un instant"), 6000)
            return
        self._show_freshness()
        self._show_empty()

    def on_filter_changed(self, *_args: object) -> None:
        self.pending_filter = None
        self._invalidate_first_paint()
        scope = self._local_scope
        if scope is not None and not self._nearby_preview and self._current_filter().max_distance != scope.radius_ly:
            self._return_to_global()
            self.local_ranking_status.setText(tr("Le rayon a changé. Calcule à nouveau pour ce rayon."))
            self.local_ranking_status.setVisible(True)
            return
        self._show_active()  # les puces et le compte de « Filtres (n) » tout de suite, la table quand elle est relue
        self.refresh_candidates_table()

    def welcome(self) -> None:
        """L'accueil du premier lancement ; après « Commencer », les écrans reflètent les choix."""
        dialog = welcome_qt.WelcomeDialog(self.engine, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.statusBar().showMessage(
                tr("accueil reporté : choisis ta puissance dans « Modifier ▾ » de l'écran Destinations"), 10000
            )
            return
        power = self.engine.power
        if power and self.profile_editor.power_box.findText(power) < 0:
            self.profile_editor.power_box.addItem(power)
        self._show_profile()
        self.refresh_squadron()
        self.squadron_faction.setText(self.engine.squadron().get("faction", ""))
        self.table_signature = None
        self.refresh_candidates_table()
        self.statusBar().showMessage(tr("bienvenue : puissance {0}").format(self.engine.power), 8000)

    def _stored_column_widths(self) -> dict[str, int]:
        """Les largeurs posées à la main (clé de colonne → pixels) ; une méta illisible ne compte pas."""
        stored = self._ui_state(COLUMN_WIDTHS_KEY)
        if not stored:
            return {}
        try:
            data = json.loads(stored)
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            key: int(value)
            for key, value in data.items()
            if key in present.COLUMN_INDEX and isinstance(value, int) and not isinstance(value, bool) and value > 0
        }

    def _on_section_resized(self, index: int, old: int, new: int) -> None:
        """Une colonne resserrée ou élargie à la souris garde ta largeur ; les ajustements d'Emerit ne comptent pas."""
        if self._restoring_widths or old <= 0 or new <= 0 or not 0 <= index < len(present.COLUMN_KEYS):
            return
        self._user_widths[present.COLUMN_KEYS[index]] = int(new)
        self._widths_timer.start(800)

    def _on_handle_double_clicked(self, index: int) -> None:
        """Double-clic sur le bord d'une colonne : elle revient à l'ajustement automatique (Qt vient de la mettre à la
        largeur de son contenu, qui ne compte pas comme un réglage à la main)."""
        if 0 <= index < len(present.COLUMN_KEYS) and self._user_widths.pop(present.COLUMN_KEYS[index], None):
            self._widths_timer.start(800)
        self._schedule_column_fit()

    def reset_column_widths(self) -> None:
        """Toutes les colonnes reprennent l'ajustement automatique : les largeurs réglées à la main sont oubliées."""
        self._user_widths.clear()
        self._persist_widths()
        self._schedule_column_fit()

    def _persist_widths(self) -> None:
        self._persist(COLUMN_WIDTHS_KEY, json.dumps(self._user_widths, sort_keys=True))

    def _schedule_column_fit(self) -> None:
        """Nouvelle largeur de la table ou colonnes cachées : les largeurs se refont un peu après, une fois."""
        self._fit_key = None
        self._columns_timer.start(120)

    def _fit_candidate_columns(self, cells: list[list[str]] | None = None) -> None:
        """Largeurs des colonnes des Destinations ajustées au contenu et bornées pour tenir dans la table.

        Tant que la place le permet, toutes les colonnes montrées se voient sans défilement horizontal : la colonne des
        notes (masquée, la dernière colonne de texte montrée, `_filler_column`) rend d'abord sa place, puis les colonnes
        de texte (`ELIDABLE_COLUMNS`), les plus larges d'abord, se resserrent
        jusqu'à montrer encore en entier la plupart de leurs cellules ; puis les listes (site, hotspots, station)
        jusqu'à leur en-tête ou quelques lettres, les étiquettes qui disent ce qu'est la ligne (`PROTECTED_COLUMNS`)
        restant à leur part. Si cela ne suffit pas, le tableau défile, du moins possible. Une cellule coupée garde son
        texte entier en infobulle ; les chiffres ne se coupent jamais. Une colonne réglée à la main garde ta largeur."""
        if cells is not None:
            self._fit_cells = cells
        table = self.candidates_table
        header = table.horizontalHeader()
        available = table.viewport().width()
        if available < 200:
            return  # la table n'est pas encore à sa taille : l'ajustement suivra son premier affichage
        hidden = tuple(header.isSectionHidden(column) for column in range(header.count()))
        # refaites pour une nouvelle table, d'autres filtres ou une autre limite (des gestes : d'autres lignes), une
        # autre largeur, d'autres colonnes ou un autre tri ; jamais à chaque relecture pour un départ qui bouge (les
        # distances changent à chaque saut) : les colonnes ne dansent pas sous l'œil. Sauf si un nombre ne tient plus
        # dans sa colonne : les chiffres ne se coupent jamais.
        key = (self._fit_table, hidden, available, present.encode_sort(self.sort_spec))
        if key == self._fit_key and not self._numbers_cut():
            return
        self._fit_key = key
        metrics = table.fontMetrics()
        style = table.style()
        pad = 2 * (style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, table) + 1) + 2
        # couper ne sert à rien quand la place gagnée ne vaut pas celle de « … » et d'une lettre ; une cellule coupée
        # garde au moins quelques lettres, comme une ligne coupée (`ELIDED_MIN_CHARS`)
        gain = metrics.horizontalAdvance("…") + metrics.averageCharWidth()
        readable = metrics.averageCharWidth() * ELIDED_MIN_CHARS + metrics.horizontalAdvance("…") + pad
        natural: list[int] = []
        preferred: list[int] = []
        lowest: list[int] = []
        for column, name in enumerate(present.COLUMN_KEYS):
            if hidden[column]:
                natural.append(0)
                preferred.append(0)
                lowest.append(0)
                continue
            if name in self._user_widths:
                width = self._user_widths[name]
                natural.append(width)
                preferred.append(width)
                lowest.append(width)
                continue
            head = header.sectionSizeHint(column)
            content = max(head, table.sizeHintForColumn(column))
            natural.append(content)
            if name not in ELIDABLE_COLUMNS:
                preferred.append(content)
                lowest.append(content)
                continue
            if name == "notes":  # la colonne qui rend sa place la première, et prend celle qui reste
                preferred.append(min(content, max(head, NOTES_MIN_WIDTH)))
                lowest.append(preferred[-1])
                continue
            texts = sorted(
                metrics.horizontalAdvance(row[column]) + pad
                for row in self._fit_cells[:COLUMN_SAMPLE]
                if column < len(row) and row[column]
            )
            share = texts[min(len(texts) - 1, int(len(texts) * ELIDED_SHARE))] if texts else 0
            kept = min(content, max(head, share))
            kept = content if content - kept < gain else kept
            preferred.append(kept)
            # les étiquettes qui disent ce qu'est la ligne ne descendent jamais sous cette part ; les listes, jusqu'à
            # leur en-tête ou quelques lettres
            low = kept if name in PROTECTED_COLUMNS else min(kept, max(head, readable))
            lowest.append(content if content - low < gain else low)
        widths = fit_widths(natural, available, preferred=preferred, minimum=lowest, filler=self._filler_column(hidden))
        self._restoring_widths = True
        try:
            for column, width in enumerate(widths):
                if width > 0 and header.sectionSize(column) != width:
                    table.setColumnWidth(column, width)
        finally:
            self._restoring_widths = False

    def _filler_column(self, hidden: Sequence[bool]) -> int | None:
        """La colonne qui prend la place qui reste quand tout tient : la dernière colonne montrée qui peut se couper
        (une colonne de texte, `ELIDABLE_COLUMNS`), celle des notes tant qu'elle est montrée ; jamais une colonne de
        chiffres ni une colonne réglée à la main (D228, tranché par délégation)."""
        for column in reversed(range(len(present.COLUMN_KEYS))):
            name = present.COLUMN_KEYS[column]
            if not hidden[column] and name in ELIDABLE_COLUMNS and name not in self._user_widths:
                return column
        return None

    def _numbers_cut(self) -> bool:
        """Un nombre, un sigle ou une case plus large que sa colonne (un départ plus lointain, des distances à quatre
        chiffres) : les colonnes se refont, sinon ce chiffre serait coupé."""
        table = self.candidates_table
        header = table.horizontalHeader()
        for column, name in enumerate(present.COLUMN_KEYS):
            if name in ELIDABLE_COLUMNS or name in self._user_widths or header.isSectionHidden(column):
                continue
            if table.sizeHintForColumn(column) > header.sectionSize(column):
                return True
        return False

    @staticmethod
    def _combo(all_label: str, tooltip: str) -> QComboBox:
        combo = fit_contents(QComboBox())
        combo.addItem(all_label)
        combo.setToolTip(tooltip)
        return combo

    @staticmethod
    def _combo_value(combo: QComboBox) -> str | None:
        if combo.currentIndex() <= 0:
            return None
        data = combo.currentData()
        return str(data) if data is not None else combo.currentText()

    @staticmethod
    def _repopulate(
        combo: QComboBox, values: list[tuple[str, str]] | None, wanted: str | None, *, keep: bool = True
    ) -> None:
        """Recharge un menu (libellé, valeur), ou garde ses entrées si `values` est None.

        Sélection : `wanted` ; sinon la sélection courante si `keep`, sinon la première entrée (« tous »).
        """
        current = wanted if (wanted is not None or not keep) else MainWindow._combo_value(combo)
        combo.blockSignals(True)
        try:
            if values is not None:
                first = combo.itemText(0)
                combo.clear()
                combo.addItem(first)
                for label, value in values:
                    combo.addItem(label, value)
            index = combo.findData(current) if current is not None else -1
            if index < 0 and current is not None:
                combo.addItem(current, current)
                index = combo.count() - 1
            combo.setCurrentIndex(max(index, 0))
        finally:
            combo.blockSignals(False)

    def _ui_state(self, key: str) -> str | None:
        try:
            return self.engine.ui_state(key)
        except Exception:  # noqa: BLE001 - base absente au premier lancement : valeurs par défaut
            return None

    def _persist(self, key: str, value: str) -> None:
        if self._persisted.get(key) == value:
            return
        if getattr(self, "_columns_unsaved", False) and key in destinations_view.EXISTING_KEYS:
            # This first preference would otherwise identify a new profile as a legacy layout on restart.
            self._columns_unsaved = False
            self._persist(destinations_view.COLUMNS_KEY, destinations_view.write_columns(self.candidate_columns))
        self._persisted[key] = value
        try:
            self.engine.set_ui_state(key, value)
        except Exception:  # noqa: BLE001
            log.debug("état d'interface non mémorisé : %s", key, exc_info=True)

    def _repopulate_filters(self, choices: dict[str, Any] | None = None) -> None:
        if choices is None:
            try:
                choices = self.engine.candidate_choices()
            except Exception:  # noqa: BLE001
                choices = {"power": [], "state": [], "method": [], "activity": [], "bgs": [], "doing": []}
        wanted = self.pending_filter
        power_values = [(tr("toutes sauf la tienne"), NOT_MINE), *[(p, p) for p in choices.get("power", [])]]
        wanted_power = None
        if wanted is not None:
            wanted_power = NOT_MINE if wanted.power_not else wanted.power
        self._repopulate(self.power_filter, power_values, wanted_power)
        self._repopulate(
            self.state_filter,
            pp_state_choices(list(choices.get("state", []))),
            wanted.state if wanted else None,
        )
        term_tips(self.state_filter, "pp_state")
        self._repopulate(
            self.method_filter,
            [(present.method_name(m), m) for m in choices.get("method", [])],
            wanted.method if wanted else None,
        )
        self._repopulate(
            self.activity_filter,
            [(present.effect_word(a), a) for a in choices.get("activity", [])],
            wanted.activity if wanted else None,
        )
        term_tips(self.activity_filter, "effect")  # recharger la liste efface ses infobulles de termes
        self._repopulate(
            self.bgs_filter,
            # une entrée par état, sa clé pour donnée (toutes ses écritures rangées filtrent), dans l'ordre du libellé
            bgs_choices(list(choices.get("bgs", []))),
            state_key(wanted.bgs_state) if wanted else None,
        )
        term_tips(self.bgs_filter, "bgs_state")
        # l'activité en tête : chaque activité avec ce qu'elle rapporte et où elle est en tête, lu dans la même passe
        # que les listes (`views.candidate_choices`) ; une en tête sans chiffre (une table d'avant) y est aussi
        stats = dict(choices.get("lead") or {})
        for key in choices.get("doing") or []:
            stats.setdefault(key, {"median": None, "count": 0, "lead": 0, "rows": 1})
        self.doing_filter.set_items(present.lead_activity_items(stats))
        if wanted is not None:
            self.doing_filter.set_value(wanted.doing)
            self.pending_filter = None
            self.table_signature = None
        self._show_active()

    def _restore_filter(self, spec: present.CandidateFilter, *, combos: bool = True) -> None:
        widgets = (
            self.search_filter,
            self.status_filter,
            self.commodity_filter,
            self.distance_filter,
            self.res_filter,
            self.site_filter,
            self.hotspot_filter,
            self.overlap_filter,
            self.price_min,
            self.price_max,
            self.demand_filter,
            self.pad_filter,
            self.carrier_filter,
            *self.verif_buttons.values(),
            self.age_filter,
            self.front_filter,
            self.population_filter,
            self.ssp_filter,
            self.bfp_filter,
            self.vulnerable_filter,
        )
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.search_filter.setText(spec.search or "")
            index = self.status_filter.findData(present.status_filter_value(spec))
            self.status_filter.setCurrentIndex(max(index, 0))
            self.commodity_filter.setText(spec.commodity or "")
            self.distance_filter.setValue(_whole_ly(spec.max_distance))
            res_values = [value for _label, value in RES_FILTER_ITEMS]
            self.res_filter.setCurrentIndex(res_values.index(spec.res) if spec.res in res_values else 0)
            self.site_filter.setText(spec.site or "")
            self.hotspot_filter.setText(spec.hotspot or "")
            self.overlap_filter.setChecked(bool(spec.overlap))
            self.price_min.setValue(int(spec.price_min or 0))
            self.price_max.setValue(int(spec.price_max or 0))
            self.demand_filter.setValue(int(spec.demand_min or 0))
            self.pad_filter.setCurrentIndex(max(self.pad_filter.findData(spec.pad_min), 0) if spec.pad_min else 0)
            self.carrier_filter.setCurrentIndex(
                max(self.carrier_filter.findData(spec.carrier), 0) if spec.carrier else 0
            )
            letters = present.verif_letters(spec.verif)
            for letter, button in self.verif_buttons.items():
                button.setChecked(letter in letters)
            self.age_filter.setValue(float(spec.max_age_hours or 0))
            self.front_filter.setValue(_whole_ly(spec.max_front))
            self.population_filter.setValue(float(spec.max_population or 0) / 1_000_000)
            self.ssp_filter.setCurrentIndex(max(self.ssp_filter.findData(spec.ssp_max), 0) if spec.ssp_max else 0)
            self.bfp_filter.setCurrentIndex(max(self.bfp_filter.findData(spec.bfp_max), 0) if spec.bfp_max else 0)
            self.vulnerable_filter.setChecked(bool(spec.vulnerable))
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self.doing_filter.set_value(spec.doing)
        if combos:
            self._repopulate(self.power_filter, None, NOT_MINE if spec.power_not else spec.power, keep=False)
            self._repopulate(self.state_filter, None, spec.state, keep=False)
            self._repopulate(self.method_filter, None, spec.method, keep=False)
            self._repopulate(self.activity_filter, None, spec.activity, keep=False)
            self._repopulate(self.bgs_filter, None, state_key(spec.bgs_state) if spec.bgs_state else None, keep=False)
            if self._combo_value(self.power_filter) == NOT_MINE:
                self.power_filter.setItemText(self.power_filter.currentIndex(), tr("toutes sauf la tienne"))
            if spec.method:
                self.method_filter.setItemText(self.method_filter.currentIndex(), present.method_name(spec.method))
            for combo, family in (
                (self.state_filter, "pp_state"),
                (self.activity_filter, "effect"),
                (self.bgs_filter, "bgs_state"),
            ):
                term_tips(combo, family)
        self._show_active()

    def _ui_filter(self) -> present.CandidateFilter:
        """Ce que disent les contrôles de l'écran, filtres du minage compris quand il n'est pas pratiqué (masqués, ils
        gardent leur valeur et reviennent tels quels) : c'est ce qui se mémorise sous `ui:candidates_filter`."""
        choice = self.status_filter.currentData()
        power_value = self._combo_value(self.power_filter)
        population = self.population_filter.value()
        return present.CandidateFilter(
            status=choice if choice in present.STATUS_ORDER else None,
            hide_excluded=choice == present.NOT_EXCLUDED,
            commodity=self.commodity_filter.text(),
            max_distance=self.distance_filter.value() or None,
            power=None if power_value == NOT_MINE else power_value,
            power_not=self.engine.power if power_value == NOT_MINE else None,
            state=self._combo_value(self.state_filter),
            res=RES_FILTER_ITEMS[self.res_filter.currentIndex()][1],
            site=self.site_filter.text(),
            hotspot=self.hotspot_filter.text(),
            overlap=self.overlap_filter.isChecked(),
            vulnerable=self.vulnerable_filter.isChecked(),
            price_min=self.price_min.value() or None,
            price_max=self.price_max.value() or None,
            demand_min=self.demand_filter.value() or None,
            pad_min=self._combo_value(self.pad_filter),
            carrier=self._combo_value(self.carrier_filter),
            method=self._combo_value(self.method_filter),
            verif="".join(letter for letter, button in self.verif_buttons.items() if button.isChecked()),
            max_age_hours=self.age_filter.value() or None,
            activity=self._combo_value(self.activity_filter),
            max_front=self.front_filter.value() or None,
            max_population=int(round(population * 1_000_000)) if population else None,
            ssp_max=self._combo_value(self.ssp_filter),
            bfp_max=self._combo_value(self.bfp_filter),
            bgs_state=self._combo_value(self.bgs_filter),
            search=self.search_filter.text(),
            doing=self.doing_filter.value(),
        )

    def _mining(self) -> bool:
        return MINING_ACTIVITY in self.engine.activities

    def _current_filter(self) -> present.CandidateFilter:
        """Ce qui filtre la table : les contrôles, sans les filtres du minage quand il n'est pas pratiqué (ils ne
        filtreraient plus que sur des colonnes que plus aucun score n'alimente, relevé du 22/09/2026)."""
        return present.effective_filter(self._ui_filter(), mining=self._mining())

    def reset_filters(self) -> None:
        """« Tout effacer » : les filtres rapides et avancés reviennent à UI_DEFAULT_FILTER (500 AL, non écartés) et le
        tri au classement conseillé ; il ne reste aucune puce."""
        self.pending_filter = None
        self._invalidate_first_paint()
        if self.sort_spec != present.DEFAULT_SORT:
            self.sort_spec = present.DEFAULT_SORT
            self._persist("candidates_sort", present.encode_sort(self.sort_spec))
        self._restore_filter(present.UI_DEFAULT_FILTER)
        self.refresh_candidates_table()

    def reset_sort(self) -> None:
        self._invalidate_first_paint()
        self.sort_spec = present.DEFAULT_SORT
        self._persist("candidates_sort", present.encode_sort(self.sort_spec))
        self._show_active()
        self.refresh_candidates_table()

    def remove_filter(self, name: str) -> None:
        """Le ✕ d'une puce : ce filtre revient à sa valeur par défaut, les autres ne bougent pas."""
        spec = replace(self._ui_filter(), **{name: getattr(present.UI_DEFAULT_FILTER, name)})
        self._restore_filter(spec)
        self.refresh_candidates_table()

    def remove_sort_level(self, key: str) -> None:
        """Le ✕ d'une puce de tri : ce niveau quitte le tri (le dernier retiré : le classement conseillé)."""
        spec = present.toggle_sort(self.sort_spec, key, remove=True)
        if spec == self.sort_spec:
            return
        self.sort_spec = spec
        self._persist("candidates_sort", present.encode_sort(spec))
        self._show_active()
        self.refresh_candidates_table()

    def _show_filters_panel(self, shown: bool, *, persist: bool = True) -> None:
        """« Filtres (n) ▾ » : le panneau des filtres avancés, ouvert ou fermé, et mémorisé ; les puces restent."""
        if self.filters_button.isChecked() != shown:
            self.filters_button.blockSignals(True)
            self.filters_button.setChecked(shown)
            self.filters_button.blockSignals(False)
        self.filters_panel.setVisible(shown)
        if persist:
            self._persist(present.PANEL_KEY, "1" if shown else "0")
        self._show_filters_count()
        self._show_active()  # la mention des filtres de minage masqués : zone C panneau fermé, panneau ouvert sa note

    def _show_filters_count(self, count: int | None = None) -> None:
        if count is None:
            count = len(present.filter_chips(self._ui_filter(), mining=self._mining()))
        arrow = "▴" if self.filters_button.isChecked() else "▾"
        text = (
            tr("Filtres ({0})").format(present.integer_text(count) if type(count) is int else count)
            if count
            else tr("Filtres")
        )
        self.filters_button.setText(f"{text} {arrow}")

    def _show_active(self) -> None:
        """Zone C et le compte de « Filtres (n) » : les puces des filtres avancés qui filtrent, la mention des filtres
        de minage masqués (avec, en infobulle, les valeurs gardées ; panneau fermé seulement, sa note la porte quand il
        est ouvert), le tri en puces (celle d'une colonne masquée le dit) ; « Tout effacer » ne sert que s'il y a
        quelque chose à effacer ; « Vue : … ▾ » dit ta vue, « (modifiée) » quand tu l'as retouchée. Rien n'est refait
        tant que rien n'a changé (l'écran se relit toutes les 5 s)."""
        if getattr(self, "_building_candidates", False):
            return
        spec = self._ui_filter()
        mining = self._mining()
        suspended = self._legacy_mining_history()
        chips = present.filter_chips(replace(spec, doing=None) if suspended else spec, mining=mining)
        kept = present.hidden_mining_filters(spec, mining=mining)
        sort = self.sort_spec
        panel = not self.filters_panel.isHidden()  # ouvert par « Filtres », que l'écran soit affiché ou non
        shown = destinations_view.shown_columns(self.candidate_columns, mining=mining)
        masked = tuple(key for key, _descending in sort if key not in shown)  # un tri sur une colonne masquée reste
        signature = (
            tuple((c["text"], c["field"]) for c in chips),
            mining,
            tuple(kept),
            sort,
            masked,
            theme.is_dark(),
            panel,
            suspended,
        )
        self._show_filters_count(len(chips))
        self._show_view()
        self.clear_button.setEnabled(spec != present.UI_DEFAULT_FILTER or sort != present.DEFAULT_SORT)
        for each in getattr(self, "sheets", ()):
            each.retire_personal_powerplay_if_changed()
        if signature == self._active_signature:
            return
        self._active_signature = signature
        flow = self.active_flow
        while flow.count() > self._quick_count:  # les contrôles rapides restent, la zone C se refait
            flow.takeAt(self._quick_count)
        for widget in (*self.filter_chips, *self.sort_chips):
            widget.setParent(None)
            widget.deleteLater()
        self.filter_chips = [
            destinations_qt.chip(c["text"], c["tip"], lambda name=c["field"]: self.remove_filter(name)) for c in chips
        ]
        for widget in self.filter_chips:
            flow.addWidget(widget)
        # panneau ouvert, sa note le dit déjà : la mention ne se répète pas à 40 px d'écart
        self.mining_hidden.setVisible(not mining and not panel)
        self.mining_hidden.setStyleSheet(theme.muted_style())
        tip = tr("Coche « {0} » dans « Ce que j'évalue » pour les retrouver tels qu'ils étaient.").format(
            present.activity_box_label(MINING_ACTIVITY)
        )
        if kept:
            tip = tr("Gardés sans filtrer : {0}.").format(", ".join(kept)) + "\n" + tip
        self.mining_hidden.setToolTip(tip)
        flow.addWidget(self.mining_hidden)
        default = sort == present.DEFAULT_SORT
        self.sort_label.setText(
            tr("Tri suspendu : ordre alphabétique")
            if suspended
            else tr("Tri : classement conseillé")
            if default
            else tr("Tri :")
        )
        self.sort_box.setEnabled(not suspended)
        self.sort_chips = []
        if not default and not suspended:
            for level, (key, descending) in enumerate(sort, start=1):
                title = present.CANDIDATE_COLUMNS[present.COLUMN_INDEX[key]] or key
                text = f"{tr(title)} {'▼' if descending else '▲'}"
                tip = tr("Retirer ce niveau du tri : {0}").format(text)
                if key in masked:
                    text = tr(HIDDEN_SORT_WORDS).format(text)
                    tip += "\n" + tr(HIDDEN_SORT_TIP)
                self.sort_chips.append(
                    destinations_qt.chip(
                        text,
                        tip,
                        lambda key=key: self.remove_sort_level(key),
                        ink=theme.sort_color(level),
                    )
                )
        box = self.sort_box.layout()
        for index, widget in enumerate(self.sort_chips, start=1):  # entre « Tri : » et « Classement conseillé »
            box.insertWidget(index, widget)
        self.engine_order_button.setVisible(not default and not suspended)
        flow.addWidget(self.sort_box)
        parent_layout = flow.parent()
        if isinstance(parent_layout, QLayout):
            parent_layout.invalidate()
            parent_layout.activate()

    def _show_sort_hint(self) -> None:
        """L'avertissement du tri, seulement quand il sert : un niveau 2 que tu as posé et qui ne déplace presque rien
        (jamais pour le classement conseillé, dont le second niveau, le rang, ne fait que départager)."""
        rows = getattr(self, "visible_rows", None) or []
        hint = (
            present.sort_hint(self.sort_spec, rows)
            if self.sort_spec != present.DEFAULT_SORT and not self._legacy_mining_history()
            else None
        )
        self.sort_hint_label.setStyleSheet(f"color: {theme.color('warn')};")
        self.sort_hint_label.setText(hint or "")
        self.sort_hint_label.setVisible(bool(hint))

    def set_row_limit(self, limit: int) -> None:
        """Choose a bounded page size without changing the ranking itself."""
        if type(limit) is not int or not present.PAGE_SIZE_MIN <= limit <= present.PAGE_SIZE_MAX:
            return
        if limit == self.row_limit:
            self._persist(present.PAGE_SIZE_KEY, str(limit))
            return
        self._invalidate_first_paint()
        self.row_limit = limit
        if hasattr(self, "page_size_combo"):
            self._set_page_size_combo(limit)
        self.page_index = 0
        self._page_run_identity = None
        self._persist(present.PAGE_SIZE_KEY, str(limit))
        ranking_diagnostics.info("display_clear_trigger reason=page_size")
        self._clear_candidate_page()
        self.refresh_candidates_table()

    def _set_page_size_combo(self, value: int) -> None:
        combo = self.page_size_combo
        combo.blockSignals(True)
        try:
            index = combo.findData(value)
            if index < 0:
                combo.addItem(present.integer_text(value), value)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
        finally:
            combo.blockSignals(False)

    def _clear_candidate_page(self) -> None:
        """Retire row actions while a different page is awaiting admission."""
        count = len(self.visible_rows)
        ranking_diagnostics.info("display_clear rows=%d target_page=%d", count, self.page_index)
        if count and getattr(self, "_diagnostic_page_cleared_at", None) is None:
            self._diagnostic_page_cleared_at = time.monotonic()
        row = self.candidates_table.currentRow()
        selection = self.candidates_table.selectionModel()
        if selection is not None and selection.hasSelection():
            if not selection.isRowSelected(row):
                rows = selection.selectedRows()
                row = rows[0].row() if rows else -1
            if 0 <= row < len(self.visible_rows):
                self._page_selection_address = self.visible_rows[row].get("system_address")
        self._page_pending_previous = None
        self._page_context_pending = False
        self._page_context_original_page = None
        self.candidates_table.setEnabled(True)
        self.detail_panel.setEnabled(True)
        self.table_signature = None
        self._table_quick = None
        self.visible_rows = []
        self._table_displayed_destination = None
        self.candidates_table.setRowCount(0)
        self._show_candidate_detail()
        self._show_unknown_pages()
        self.rows_label.setText(tr("Chargement de la page…"))

    def _record_page_clear_result(self, *, failed: bool = False) -> None:
        started = getattr(self, "_diagnostic_page_cleared_at", None)
        if started is None:
            return
        rows = len(self.visible_rows)
        outcome = "error" if failed else "rows" if rows else "empty"
        ranking_diagnostics.info(
            "display_after_clear outcome=%s rows=%d seconds=%.3f", outcome, rows, max(0.0, time.monotonic() - started)
        )
        self._diagnostic_page_cleared_at = None

    def set_candidate_page(self, page: int) -> None:
        if (
            type(page) is not int
            or page < 0
            or self._page_pending_previous is not None
            or getattr(self, "_page_context_pending", False)
        ):
            return
        filtered = getattr(self, "_rows_filtered", 0)
        if page == self.page_index or page * self.row_limit >= filtered:
            return
        self._invalidate_first_paint()
        previous = self.page_index
        self.page_index = page
        self._page_pending_previous = previous
        self.candidates_table.setEnabled(False)
        self.detail_panel.setEnabled(False)
        self.previous_page_button.setEnabled(False)
        self.next_page_button.setEnabled(False)
        self.rows_label.setText(
            tr("Chargement de la page {0} · page {1} encore affichée").format(
                present.integer_text(page + 1), present.integer_text(previous + 1)
            )
        )
        self.refresh_candidates_table(navigation_only=True)

    def _show_rows_menu(self, filtered: int | None = None, *, lower_bound: bool = False) -> None:
        """Reflect navigation bounds for the last admitted filtered count."""
        if filtered is not None:
            self._rows_filtered = filtered
            self._rows_lower_bound = lower_bound
        filtered = getattr(self, "_rows_filtered", 0)
        pages = max(1, (filtered + self.row_limit - 1) // self.row_limit)
        pending = getattr(self, "_page_context_pending", False)
        self.previous_page_button.setEnabled(not pending and self.page_index > 0)
        self.next_page_button.setEnabled(not pending and self.page_index + 1 < pages)
        shown_page = getattr(self, "_page_context_original_page", None) if pending else None
        shown_page = self.page_index if shown_page is None else shown_page
        if getattr(self, "_rows_lower_bound", False):
            self.page_number_label.setText(tr("Page {0}").format(present.integer_text(shown_page + 1)))
        else:
            self.page_number_label.setText(
                tr("Page {0} sur {1}").format(present.integer_text(shown_page + 1), present.integer_text(pages))
            )

    def _show_unknown_pages(self) -> None:
        self._rows_filtered = 0
        self._rows_lower_bound = False
        self.previous_page_button.setEnabled(False)
        self.next_page_button.setEnabled(False)
        self.page_number_label.setText(tr("Page {0}").format(present.integer_text(self.page_index + 1)))

    def focus_screen_search(self) -> None:
        """Dispatch the existing Find shortcut to its visible screen."""
        if self.tabs.currentWidget() is self.rules_page:
            self._focus_rules_find()
        else:
            self.focus_destinations_search()

    def focus_destinations_search(self) -> None:
        """Ctrl+F sur l'écran Destinations : le champ de recherche, son texte sélectionné."""
        if self.tabs.currentWidget() is not self.candidates_page:
            return
        if self.destinations_stack.currentWidget() is self.mineral_search_panel:
            self.mineral_search_panel.center.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.mineral_search_panel.center.selectAll()
            return
        if self.destinations_stack.currentWidget() is self.rare_nearby_panel:
            self.rare_nearby_panel.center.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.rare_nearby_panel.center.selectAll()
            return
        self.search_filter.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_filter.selectAll()

    def _first_destination(self):
        if not self.engine.power:
            return "profile", None
        if (
            getattr(self, "_ranking_display_state", None) in ("current", "dated", "local_current", "local_dated")
            and not self._table_error
        ):
            rows = getattr(self, "visible_rows", ())
            for row in rows:
                if row.get("system_address") and present._ranked_activity(row):
                    return "open", row
            counts = getattr(self, "_empty_inputs", None) or {}
            if counts.get("total") and counts.get("filtered") == 0 and self.clear_button.isEnabled():
                return "filters", None
        return "collection", None

    def _show_first_destination(self):
        action, row = self._first_destination()
        if action == "profile":
            label = tr("Choisir ma puissance")
        elif action == "open":
            label = tr("Ouvrir la première destination · {0}").format(row["system_name"])
        elif action == "filters":
            label = tr("Effacer les filtres pour retrouver les destinations")
        else:
            label = tr("En attendant la première destination · voir la collecte")
        self.first_destination_button.setText(label)
        self.first_destination_button.show()

    def _use_first_destination(self):
        action, row = self._first_destination()
        if action == "profile":
            self.show_settings("profile")
        elif action == "open":
            self.open_system(row["system_address"], row["system_name"], facet=destinations_view.destination_facet(row))
            self._onboarding_destinations = False
            self.first_destination_button.hide()
        elif action == "filters":
            self.reset_filters()
        else:
            self.show_collection()

    def _fill_split_menu(self) -> None:
        menu = self.context_bar.split.menu()
        menu.clear()
        current = self.tabs.currentWidget()
        for index, key in enumerate(self.screen_keys):
            page = self.tabs.widget(index)
            if page is not current:
                action = menu.addAction(present.screen(key)[0])
                action.triggered.connect(lambda _checked=False, i=index: self._place_tab(i, 1))
        chips = self.pins.strip.chips
        if chips:
            menu.addSeparator()
        for chip in chips:
            context = chip.context()
            if context.address != self.pins.shown():
                action = menu.addAction(context.name.replace("&", "&&"))
                action.triggered.connect(lambda _checked=False, ctx=context: self._place_tab(ctx, 1))

    def _preview_tab_drop(self, entry, point) -> None:
        current = self.tabs.currentWidget()
        same = self.tabs.widget(entry) is current if isinstance(entry, int) else entry.address == self.pins.shown()
        self.tabs.show_drop(None if same and len(self.tabs.visible_pages()) == 1 else self.tabs.drop_side(point))

    def _drop_tab(self, entry, point) -> None:
        self.tabs.show_drop(None)
        side = self.tabs.drop_side(point)
        if side is not None:
            self._place_tab(entry, side)

    def _place_tab(self, entry, side: int) -> None:
        if isinstance(entry, int):
            self.tabs.place(self.tabs.widget(entry), side)
            return
        pin = self.pins._resolve_context(entry)
        if pin is None:
            return
        visible = self.tabs.visible_pages()
        keep = visible[1 - side] if len(visible) == 2 else visible[0]
        page = self._sheet_for_address(pin.address, keep)
        if not page.followed or page.followed[0] != pin.address:
            page.show_facet(pin.facet, quiet=True)
            page.consult(pin.address, pin.name)
        self.tabs.place(page, side)

    def _sheet_for_address(self, address: int, keep: QWidget | None) -> SystemSheet:
        for page in self.sheets[1:]:
            if page.followed and page.followed[0] == address:
                return page
        active = self.tabs.currentWidget()
        if active in self.sheets[1:] and active is not keep:
            return active
        for page in self.sheets[1:]:
            if page is not keep:
                return page
        self.side_sheet = SystemSheet(self, key="side")
        self.sheets = (*self.sheets, self.side_sheet)
        self.tabs.addTab(self.side_sheet, "")
        shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self.side_sheet)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self._escape)
        self.escape_shortcuts.append(shortcut)
        return self.side_sheet

    def _sync_split_sheets(self) -> None:
        self.pins.refresh()
        self._resize_split_sheets()

    def _resize_split_sheets(self) -> None:
        for page in self.tabs.visible_pages():
            if page in self.sheets:
                page._arrange_here()
                page._schedule_fit_tasks()

    def _explain_search(self) -> None:
        name = self.search_filter.text().strip()
        hit = self.context_bar.index.exact_hit(name)
        if not hit or hit[1] is None:
            self.search_explanation.setText(tr("Saisis le nom complet d’un système connu."))
            return
        filters = self._current_filter()
        local = self._local_mode
        local_request = self._local_request if local else None
        if local and local_request is None:
            self.search_explanation.setText(tr("Le classement local est indisponible."))
            return
        request = object()
        self._explanation_request = request
        self.search_explanation.setText(
            tr("Lecture du classement local…") if local else tr("Lecture du classement global…")
        )

        def receive(reply):
            if (
                not isinstance(reply, tuple)
                or reply[0] is not request
                or self._explanation_request is not request
                or name != self.search_filter.text().strip()
                or filters != self._current_filter()
                or local != self._local_mode
                or (local and local_request is not self._local_request)
            ):
                return
            data = reply[1]
            if not data:
                text = (
                    tr("Le classement local est indisponible.")
                    if local
                    else tr("Le classement global est indisponible.")
                )
            else:
                row = data["rows"][0]
                if "absent" in row:
                    text = (
                        (tr("Absent du classement local.") if local else tr("Absent du classement global."))
                        + " "
                        + row["absent"]
                    )
                elif row["filters"]:
                    text = tr("Masqué par les filtres · {0}").format(", ".join(row["filters"]))
                else:
                    text = (
                        tr("Ce système figure dans le classement local.")
                        if local
                        else tr("Ce système figure dans le classement global.")
                    )
            self.search_explanation.setText(f"{hit[0]} · {text}")

        self._request_view(
            "destination_explanation",
            lambda: (
                request,
                self.engine.inspect_destinations(((hit[1], hit[0]),), filters, local_request=local_request),
            ),
            receive,
        )

    def _show_empty(self) -> None:
        """La table, ou ce que dit l'écran à sa place (`present.destinations_empty`)."""
        inputs = self._empty_inputs
        view = None
        if inputs is not None and self._local_mode and inputs.get("ranking_state") in ("local_current", "local_dated"):
            if not inputs["total"]:
                view = {"title": tr("Aucun système candidat dans ce rayon."), "lines": [], "action": None}
            elif not inputs["filtered"]:
                view = {"title": tr("Aucun résultat ne correspond aux filtres."), "lines": [], "action": "clear"}
        elif inputs is not None and inputs.get("activity_preview") and not inputs["filtered"]:
            view = {
                "title": tr("Aucune ligne du classement précédent ne correspond à ta sélection."),
                "lines": [tr("Le nouveau calcul peut faire passer une autre activité en tête dans ces systèmes.")],
                "action": None,
            }
        elif inputs is not None and inputs.get("ranking_reason") == "historical_reference_unknown":
            view = {
                "title": tr("Départ du calcul précédent non conservé"),
                "lines": [tr("Retire le filtre et le tri de distance pour consulter ce résultat sans distances.")],
                "action": None,
            }
        elif inputs is not None:
            view = present.destinations_empty(
                run=inputs["run"],
                filtered=inputs["filtered"],
                total=inputs["total"],
                known_systems=inputs["known_systems"],
                running=self._ranking_running,
                jobs=self.engine.settings.jobs_enabled,
                ranking_state=inputs.get("ranking_state"),
                ranking_head_presence=inputs.get("ranking_head_presence"),
                job_state=self.engine.ranking_job_state() if inputs["run"] is None else None,
                read_error=bool(
                    self._table_error
                    or inputs.get("ranking_reason") == "read_failed"
                    or (inputs.get("ranking_state") == "unavailable" and _global_read_failed(self._global_admission))
                ),
            )
        state = inputs.get("ranking_state") if inputs else None
        if state not in ("current", "dated", "historical", "unavailable", "local_current", "local_dated"):
            state = "unknown"
        kind = (view or {}).get("kind") if view else "table"
        if kind not in (
            "table",
            "ranking_unavailable",
            "computing",
            "waiting",
            "scheduled",
            "calculation_failed",
            "almost_empty",
            "no_run",
            "no_result",
        ):
            kind = "other_empty"
        run = inputs.get("run") if inputs else None
        run_id = run.get("run_id") if isinstance(run, Mapping) else None
        run_id = run_id if type(run_id) is int else 0
        filtered = inputs.get("filtered") if inputs else None
        total = inputs.get("total") if inputs else None
        filtered = filtered if type(filtered) is int else -1
        total = total if type(total) is int else -1
        snapshot = (state, kind, run_id, filtered, total, bool(self._ranking_running))
        if snapshot != getattr(self, "_ranking_display_diagnostic", None):
            self._ranking_display_diagnostic = snapshot
            ranking_diagnostics.info(
                "display state=%s view=%s run=%d filtered=%d total=%d calculating=%s receipt=%d",
                *snapshot,
                getattr(self, "_ranking_display_receipt", 0),
            )
        if view is not None:
            self.destinations_empty.show_empty(view)
            if hasattr(self, "explain_button"):
                self.explain_button.setVisible(bool(self.search_filter.text().strip()))
            # rien à effacer (les filtres par défaut ne laissent rien passer) : la phrase dit d'élargir la distance
            self.destinations_empty.clear_button.setVisible(
                view.get("action") == "clear" and self.clear_button.isEnabled()
            )
        self._destinations_empty_holder.setVisible(view is not None)
        self.candidates_table.setVisible(view is None)
        # sous un écran vide, le pied de table ne dirait que « 0 affichée sur 0 » : il s'efface avec la table, et le
        # panneau de détail avec eux
        self.rows_footer.setVisible(view is None)
        self.detail_panel.setVisible(view is None)
        self.detail_split.setVisible(view is None)
        if getattr(self, "_onboarding_destinations", False):
            self._show_first_destination()
        self._trace_destination_content()

    def _trace_destination_content(self, watched: QObject | None = None) -> None:
        visit = self._navigation_visit
        if visit is None or visit.screen != "candidates" or not self._ranking_page_exposed():
            return
        display = getattr(self, "_ranking_display_diagnostic", None)
        if display is None:
            return
        previous = self._page_context_pending or self._page_pending_previous is not None
        if self.table_signature is None and not previous and not self._table_error:
            return
        widget = (
            self.destinations_empty if self._destinations_empty_holder.isVisible() else self.candidates_table.viewport()
        )
        if not widget.isVisible() or (watched is not None and watched is not widget):
            return
        state = "previous" if previous else display[0]
        if not self.visible_rows:
            state = "error" if self._table_error else "empty_" + state
        visit.content(
            state,
            (self.table_signature, display[:5]),
            getattr(self, "_ranking_trace_request", 0),
            painted=watched is not None,
            component="table",
        )

    @_observe_ui_work("header")
    def on_header_clicked(self, index: int, modifiers: Qt.KeyboardModifier | None = None) -> None:
        """Clic : tri sur la colonne, re-clic : sens inverse ; Maj : niveau suivant ; Ctrl : retire la colonne."""
        if self._legacy_mining_history():
            return
        if not 0 <= index < len(present.COLUMN_KEYS):
            return
        if modifiers is None:
            modifiers = QApplication.keyboardModifiers()
        extend = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        remove = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        spec = present.toggle_sort(self.sort_spec, present.COLUMN_KEYS[index], extend=extend, remove=remove)
        if spec == self.sort_spec:
            return
        self._invalidate_first_paint()
        self.sort_spec = spec
        self._persist("candidates_sort", present.encode_sort(spec))
        self.refresh_candidates_table()

    def _legacy_mining_history(self) -> bool:
        context = getattr(self, "_historical_context", None) or {}
        return (
            getattr(self, "_ranking_display_state", None) == "historical"
            and context.get("mining_policy_legacy") is True
        )

    def _apply_headers(self) -> None:
        table = self.candidates_table
        suspended = self._legacy_mining_history()
        table.horizontalHeader().setSectionsClickable(not suspended)
        self.doing_filter.setEnabled(not suspended)
        displayed_sort = () if suspended else self.sort_spec
        table.setHorizontalHeaderLabels(present.header_labels(displayed_sort))
        levels = present.sort_levels(displayed_sort)
        help_text = (
            present.historical_candidate_column_help(terms_code=terms.current())
            if getattr(self, "_ranking_display_state", None) == "historical"
            else present.candidate_column_help(self.rules)
        )
        for index, text in enumerate(help_text):
            item = table.horizontalHeaderItem(index)
            if item is None:
                continue
            item.setToolTip(text)
            if index in levels:
                background = QColor(theme.sort_color(levels[index]))
                item.setBackground(QBrush(background))
                item.setForeground(QBrush(QColor(theme.ink_on(background.name()))))
            else:
                item.setData(Qt.ItemDataRole.BackgroundRole, None)
                item.setData(Qt.ItemDataRole.ForegroundRole, None)
        self._show_active()  # le tri en puces, dans la zone C
        self._show_sort_hint()

    def _build_activity(self) -> None:
        page = QWidget()
        layout = QVBoxLayout(page)
        self._init_collection_health()
        self._init_collection_jobs()
        self._init_collection_log()
        health_scroll = QScrollArea()
        health_scroll.setWidgetResizable(True)
        health_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.collection_health_scroll = health_scroll
        health_body = WrappingWidget()
        health_layout = QVBoxLayout(health_body)
        self.collection_overview = QLabel("")
        self.collection_overview.setTextFormat(Qt.TextFormat.PlainText)
        self.collection_overview.setWordWrap(True)
        health_layout.addWidget(self.collection_overview)
        self.collection_health_panel = CollectionHealthPanel()
        health_layout.addWidget(self.collection_health_panel)
        self.collection_warnings = QLabel("")
        self.collection_warnings.setTextFormat(Qt.TextFormat.PlainText)
        self.collection_warnings.setWordWrap(True)
        health_layout.addWidget(self.collection_warnings)
        health_scroll.setWidget(health_body)
        layout.addWidget(health_scroll, 1)
        bar = QHBoxLayout()
        # seules les tâches locales ont un bouton : les tâches réseau tournent seules, derrière leur plancher, pour
        # qu'Emerit ne permette jamais de solliciter un service communautaire plus que prévu (décision D168)
        for label, name in (
            (tr("Recalculer les destinations"), "candidates"),
            (tr("Relire les journaux"), "rescan"),
        ):
            button = QPushButton(label)
            button.setToolTip(tr(present.JOB_HELP[name]))
            button.clicked.connect(lambda _checked=False, job=name: self.engine.request(job))
            bar.addWidget(button)
        note = QLabel(
            tr(
                "Les tâches réseau tournent seules : à intervalle, une heure après le tick du jeudi, au début d'une"
                " session de jeu ; un plancher sépare deux passages. Rien à lancer à la main."
            )
        )
        note.setWordWrap(True)
        note.setStyleSheet(theme.muted_style())
        bar.addWidget(note, 1)
        layout.addLayout(bar)
        self.jobs_table = CollectionJobsTable(self, language=self._collection_context().language)
        self.jobs_table.setMinimumHeight(4 * self.jobs_table.verticalHeader().defaultSectionSize())
        layout.addWidget(self.jobs_table, 1)
        self.collection_job_detail = CollectionJobDetail()
        layout.addWidget(self.collection_job_detail, 2)
        self.jobs_table.selectionModel().selectionChanged.connect(self._on_collection_job_selection)
        self.collection_log_panel = CollectionLogPanel()
        self.log_text = self.collection_log_panel.text
        theme.set_font(self.log_text, "body", monospace=True)
        layout.addWidget(self.collection_log_panel, 1)
        self.activity_page = page
        self.add_screen("activity", page)
        self._render_collection_health(initial=True)
        self._render_collection_job_detail(initial=True)
        self._render_collection_log(initial=True)

    def _build_rules(self) -> None:
        """Build the existing Rules reader without acquiring its document."""
        page = QWidget()
        layout = QVBoxLayout(page)
        bar = QHBoxLayout()
        self.rules_refresh = QPushButton(tr("Recalculer avec tes mesures"))
        self.rules_refresh.setToolTip(
            tr(
                "Recalcule le document des règles avec les règles déjà chargées"
                " et les mesures disponibles dans la base locale."
            )
        )
        self.rules_refresh.clicked.connect(self.refresh_rules)
        bar.addWidget(self.rules_refresh)
        bar.addStretch(1)
        layout.addLayout(bar)
        self.rules_status = WrapLabel()
        self.rules_status.setTextFormat(Qt.TextFormat.PlainText)
        self.rules_status.setStyleSheet(theme.muted_style())
        layout.addWidget(self.rules_status)
        self.rules_view = QTextBrowser()
        self.rules_view.setOpenExternalLinks(False)
        self.rules_view.setOpenLinks(False)
        self.rules_view.anchorClicked.connect(self._open_rules_document_link)
        install_text_tips(self.rules_view)  # les termes du jeu, au survol
        self.rules_outline = _RulesOutlineTree()
        self.rules_outline.setHeaderLabel(tr("Sommaire"))
        self.rules_outline.setAccessibleName(tr("Sommaire"))
        self.rules_outline.setWordWrap(True)
        self.rules_outline.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.rules_outline.setRootIsDecorated(False)
        self.rules_outline.setItemsExpandable(True)
        self.rules_outline.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.rules_outline.setMinimumWidth(170)
        self.rules_outline.setEnabled(False)
        self.rules_outline.itemClicked.connect(self._activate_rules_outline_item)
        self.rules_outline.itemActivated.connect(self._activate_rules_outline_item)
        self.rules_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.rules_splitter.setChildrenCollapsible(False)
        self.rules_splitter.addWidget(self.rules_outline)
        self.rules_splitter.addWidget(self._create_rules_find_reader())
        self.rules_splitter.setStretchFactor(0, 0)
        self.rules_splitter.setStretchFactor(1, 1)
        self.rules_splitter.setSizes([220, 760])
        self._add_rules_content(layout, self.rules_splitter)
        self.rules_page = page
        self._init_rules_document()
        page.installEventFilter(self)
        self.add_screen("rules", page)

    def _render_rules_outline(self, received: Any, guard: Callable[[], bool]) -> None:
        """Keep the outline paired with its base receipt; combat repaint leaves it intact."""
        if not guard():
            return
        self._sync_rules_find_presentation(received, guard)
        if not guard():
            return
        tree = self.rules_outline
        if received is self._rules_outline_received and (received is not None or tree.topLevelItemCount() == 0):
            return
        selected = tree.currentItem()
        selected_key = selected.data(0, Qt.ItemDataRole.UserRole + 1) if selected is not None else None
        position = tree.verticalScrollBar().value()
        old_root = tree.topLevelItem(0)
        expanded = {}
        if old_root is not None:
            for index in range(old_root.childCount()):
                group = old_root.child(index)
                if group.childCount():
                    expanded[group.data(0, Qt.ItemDataRole.UserRole + 1)] = group.isExpanded()
        self._rules_outline_received = None
        with QSignalBlocker(tree):
            tree.clear()
            if not guard():
                return
            tree.setEnabled(received is not None)
            if received is None or not guard():
                return
            document = received.document
            root = QTreeWidgetItem(tree, [document.title])
            root.setFlags(Qt.ItemFlag.ItemIsEnabled)
            parents = {}
            restored = None
            for prefix, label, default_expanded in _RULE_OUTLINE_GROUPS:
                keys = [key for key, _ in document.sections if key.startswith(prefix)]
                if keys:
                    group = QTreeWidgetItem(root, [received.request.context.language.tr(label)])
                    group.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    group_key = ":" + prefix
                    group.setData(0, Qt.ItemDataRole.UserRole + 1, group_key)
                    group.setExpanded(expanded.get(group_key, default_expanded))
                    parents.update(dict.fromkeys(keys, group))
                    if group_key == selected_key:
                        restored = group
            for key, title in document.sections:
                if not guard():
                    return
                item = QTreeWidgetItem(parents.get(key, root), [title])
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                item.setData(0, Qt.ItemDataRole.UserRole, received)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, key)
                if key == selected_key:
                    restored = item
            root.setExpanded(True)
            if not guard():
                return
            tree.reflow()
            if not guard():
                return
            tree.setCurrentItem(restored)
            tree.verticalScrollBar().setValue(min(position, tree.verticalScrollBar().maximum()))
            if guard():
                self._rules_outline_received = received

    def _open_rules_document_link(self, url: QUrl) -> None:
        """Follow only a section of the received local catalogue."""
        received = self._rules_outline_received
        if received is not None and received is self._rules_received and url.toString().startswith("#"):
            self._open_rules_outline_key(received, url.fragment())

    def _open_rules_outline_key(self, received: Any, key: str, *, anchor: str | None = None) -> None:
        root = self.rules_outline.topLevelItem(0)
        if root is None or received is not self._rules_outline_received:
            return
        iterator = QTreeWidgetItemIterator(root)
        while item := iterator.value():
            if item.data(0, Qt.ItemDataRole.UserRole + 1) == key and item.data(0, Qt.ItemDataRole.UserRole) is received:
                if not self._navigate_rules_section(received, key, anchor=anchor):
                    return
                item.parent().setExpanded(True)
                self.rules_outline.setCurrentItem(item)
                self.rules_view.setFocus(Qt.FocusReason.ShortcutFocusReason)
                return
            iterator += 1

    def _activate_rules_outline_item(self, item: QTreeWidgetItem, _column: int = 0) -> None:
        received = item.data(0, Qt.ItemDataRole.UserRole)
        key = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if received is not None:
            self._navigate_rules_section(received, key)

    def _place_rules_cursor(self, key: str) -> None:
        cursor = _named_anchor_cursor(self.rules_view, key)
        if cursor is not None:
            self.rules_view.setTextCursor(cursor)

    def _defer_rules_navigation(self, callback: Callable[[], None]) -> None:
        QTimer.singleShot(0, self.rules_view, callback)

    def _show_rules_combat(self, *, force: bool = False) -> None:
        """Read global Operations observations locally, only while Rules is visible."""
        if not tab_workspace.exposed(self.tabs, self.rules_page) or getattr(self, "_rules_combat_pending", False):
            return
        if not self._rules_interest[1]:
            return
        context = self._rules_context()
        if not self._rules_context_valid(context):
            return
        previous = getattr(self, "_rules_combat_requested_at", 0.0)
        if not force and not getattr(self, "_rules_combat_stale", True) and time.monotonic() - previous < 60:
            return
        self._rules_combat_pending = True
        self._rules_combat_stale = False
        self._rules_combat_requested_at = time.monotonic()
        self._rules_combat_seq = getattr(self, "_rules_combat_seq", 0) + 1
        owner = self.engine
        seq, power = self._rules_combat_seq, owner.power
        previous_context = self._rules_combat_context
        if previous_context is None or not self._rules_context_valid(previous_context):
            self._rules_combat_fragment = ""
        self._rules_combat_context = context
        self._rules_combat_notice = (
            "<p>" + html.escape(context.language.tr("Lecture locale des observations de combat…")) + "</p>"
        )
        self._render_rules_document()

        def compute() -> dict[str, Any]:
            result = {"seq": seq, "power": power, "context": context}
            if not self._rules_context_valid(context):
                return {**result, "retired": True}
            try:
                data = owner.combat()
            except Exception:  # noqa: BLE001 - no private diagnostic reaches the document
                return {**result, "error": True}
            return {**result, "data": data} if self._rules_context_valid(context) else {**result, "retired": True}

        def apply(result: Any) -> None:
            if (
                not isinstance(result, dict)
                or result.get("seq") != self._rules_combat_seq
                or result.get("context") is not context
            ):
                return
            self._rules_combat_pending = False
            if (
                result.get("power") != self.engine.power
                or not self._rules_context_valid(context)
                or result.get("retired")
            ):
                self._rules_combat_stale = True
                self._rules_combat_notice = ""
                self._render_rules_document()
                return
            if result.get("error"):
                self._rules_combat_stale = True
                content = (
                    "<p>"
                    + html.escape(
                        context.language.tr(
                            "Observations de combat indisponibles. Rouvre l'écran Règles pour réessayer."
                        )
                    )
                    + "</p>"
                )
            else:
                content = combat_present.render_summary_html(
                    result["data"], operations=True, colors=theme.html_colors()
                )
            self._rules_combat_power = power
            self._rules_combat_context = context
            self._rules_combat_fragment = content
            self._rules_combat_notice = ""
            self._render_rules_document()

        self._request_view("rules_combat", compute, apply)

    def install_update(self) -> None:
        """Un clic, et un seul (décision D170) : téléchargement vérifié, annulable tant qu'il dure, puis Emerit se
        ferme et l'installeur prend la suite, qui le relance."""
        release = self.engine.available_update
        if release is None or not update.installed_copy():
            return
        dialog = UpdateDialog(self.engine, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.path is None:
            return
        if release != self.engine.available_update:
            return
        try:
            update.launch_installer(dialog.path, sha256=release.sha256)
        except OSError as exc:
            log.error("Could not start the update helper: %s", exc)
            QMessageBox.critical(
                self,
                tr("Mise à jour"),
                tr("Lancement de l'installeur impossible ({0}). Il est téléchargé et vérifié ici : {1}").format(
                    exc, dialog.path
                ),
            )
            return
        log.info("Installer helper started for %s", dialog.path)
        self.pending_installer = dialog.path
        self.quit()

    def on_terms_changed(self) -> None:
        """Les termes d'affichage ont changé (évènement « terms ») : les listes de filtres se réétiquettent, leurs
        données restent les clés ; les écrans se redessinent par le chemin d'une fin de recalcul."""
        self._invalidate_first_paint()
        # l'ordre de la liste État BGS suit ses libellés : elle se retrie, sa sélection (une clé) gardée
        keys = [self.bgs_filter.itemData(i) for i in range(1, self.bgs_filter.count())]
        self._repopulate(self.bgs_filter, bgs_choices([k for k in keys if isinstance(k, str)]), None)
        for combo, family in (
            (self.state_filter, "pp_state"),
            (self.bgs_filter, "bgs_state"),
            (self.ssp_filter, "penalty_level"),
            (self.bfp_filter, "penalty_level"),
            *((each.ssp_box, "penalty_level") for each in self.sheets),
            *((each.bfp_box, "penalty_level") for each in self.sheets),
        ):
            term_tips(combo, family)
        # les niveaux de RES (filtre, note des fiches) par la forme courte de leur site ; les effets du filtre
        term_tips(self.res_filter, "site", short=True)
        for each in self.sheets:
            term_tips(each.res_level_box, "site", short=True)
            each._relabel_res_notes()
        term_tips(self.activity_filter, "effect")
        self._show_freshness()  # « classement calculé avec d'autres termes du jeu », le temps du recalcul
        for each in self.sheets:
            each._show_penalty_terms()
        self._show_filter_terms()
        self._apply_headers()  # les infobulles des colonnes nomment des termes
        self._schedule_column_fit()  # « Consolidé » et « Stronghold » n'ont pas la même largeur
        for each in self.sheets:
            each._penalties_key = None  # la liste « ? (~modérée) » se récrit au prochain affichage
        self._show_active()  # les puces des filtres posés disent leur valeur dans les nouveaux termes
        self.strategy_page.mark_stale()
        self.squad_page.mark_stale()
        for each in self.sheets:
            each._mark_here_stale()
            each.personal_powerplay_context_changed()
        self._invalidate_rules_document()
        self.pending.add("rules_document")
        # ce qui ne se redessine pas à une fin de recalcul : les cases de « Modifier ▾ », les listes d'avantages
        # d'escadron des Réglages, les sessions de minage du Bilan (`trials`, relues par `flush_pending`)
        self.profile_editor.relabel(self.rules)
        self._relabel_squadron()
        if hasattr(self, "session_configuration_box"):
            self._render_session_configuration()
        self.pending.update({"candidates", "guide", "activity", "context", "here", "strategy", "trials"})

    def show_about(self) -> None:
        AboutDialog(self, available=self.engine.available_update).exec()

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(make_icon(), self)
        menu = QMenu()
        show = QAction(tr("Afficher Emerit"), self)
        show.triggered.connect(self.show_window)
        about = QAction(tr("À propos d'Emerit…"), self)
        about.triggered.connect(self.show_about)
        quit_action = QAction(tr("Quitter (arrête la collecte)"), self)
        quit_action.triggered.connect(self.quit)
        menu.addAction(show)
        menu.addAction(about)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_window() if reason != QSystemTrayIcon.ActivationReason.Context else None
        )
        self.tray.setToolTip(tr("Emerit : collecte en cours"))
        self.tray.show()

    # --- événements du moteur ----------------------------------------------------------------------------

    def _deliver_view(self, name: str, result: object) -> None:
        """Fil des vues : le résultat repasse par le pont Qt pour être affiché dans le fil de l'interface."""
        self.bridge.event.emit(f"view:{name}", navigation_trace.for_bridge(result))

    def _request_public_preview(self, kind: str, read: Callable[[str], Any], show: Callable[[Any], None]) -> None:
        """Coalesce public previews and deliver only the result of the latest click."""
        click = object()
        self._public_preview_click = click
        engine = self.engine

        def compute() -> tuple[object, Any]:
            try:
                return click, read(kind)
            except Exception as exc:  # noqa: BLE001 - deliver the error to the requesting preview
                return click, exc

        def receive(reply: Any) -> None:
            if self._public_preview_click is not click or self.engine is not engine or self.quitting:
                return
            if not isinstance(reply, tuple) or len(reply) != 2 or reply[0] is not click:
                return
            self._public_preview_click = None
            data = reply[1]
            if not isinstance(data, Exception):
                scope = data.get("scope") if isinstance(data, dict) else None
                if not isinstance(scope, dict) or scope.get("kind") != kind:
                    self.statusBar().showMessage(tr("Le document reçu ne correspond pas au salon choisi."), 10000)
                    return
            show(data)

        self._request_view("public_preview", compute, receive)

    def _request_view(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Calcule une vue hors de l'interface (application) ou tout de suite (tests), puis l'affiche."""
        self._appliers[name] = apply
        worker = MainWindow._view_worker(self, name)
        visit = getattr(self, "_navigation_visit", None)
        if isinstance(visit, navigation_trace.Visit):
            owner, _, view = name.rpartition(":")
            trace_name = f"consulted:{view}" if owner == "side" else name
            component = view if visit.owns(trace_name) else None
            sheet_owner = None
            if component and visit.screen in ("guide", "consulted"):
                sheet_owner = getattr(self, {"side": "side_sheet", "consulted": "consulted"}.get(owner, "here"), None)
                if sheet_owner is None or sheet_owner._physical_target()[0] != visit.address:
                    component = None
            if name.startswith("bgs-goal:") and visit.screen in ("guide", "consulted"):
                system_sheet = self.tabs.currentWidget()
                panel = getattr(getattr(system_sheet, "powerplay_panel", None), "bgs_goal_panel", None)
                if panel is not None and panel._view_name == name and panel.address == visit.address:
                    component = "bgs_goal"
            if component is not None:
                cold_sheet = (
                    worker is not None
                    and visit.waiting_for_content
                    and visit.facet in ("todo", "mining", "powerplay", "rules")
                    and (component == "guide" or (component == "here_powerplay" and visit.facet == "powerplay"))
                    and sheet_owner is not None
                )
                dashboard = (
                    visit.is_strategy_board
                    and component == "strategy"
                    and self.tabs.currentWidget() is self.strategy_page
                )
                if worker is not None and (cold_sheet or dashboard):
                    visit.window_visible(self.isVisible() and not self.isMinimized())
                    compute = self.engine.prioritize_navigation_read(visit, compute)
                compute = navigation_trace.Read(visit, component, compute)
                compute.note("queue", "worker" if worker is not None else "inline")
        if worker is not None:
            if (
                name in ("guide", "consulted:guide", "side:guide")
                and getattr(self, "mining_guide_views", None) is not None
            ):
                other = self.guide_views if worker is self.mining_guide_views else self.mining_guide_views
                if other is not None:
                    other.discard(name)
            worker.request(name, compute)
            return
        try:
            result: Any = compute()
        except Exception as exc:  # noqa: BLE001 - l'interface doit rester vivante
            log.exception("vue %s impossible", name)
            result = exc
        if isinstance(compute, navigation_trace.Read):
            compute.note("receive", "inline", compute.finished)
            navigation_trace.apply(compute, apply, result)
        else:
            apply(result)

    def _view_worker(self, name: str) -> ViewWorker | None:
        """Keep the interactive page independent of other long-running readers."""
        if name == "table_first_paint":
            return self.local_ranking_views
        if name in ("choices", "destination_explanation") and self.views is not None:
            if self.filter_views is None:
                self.filter_views = ViewWorker(self._deliver_view, thread_name="emerit-destinations-filters")
            return self.filter_views
        if name == "table" and self.views is not None:
            if getattr(self, "table_views", None) is None:
                self.table_views = ViewWorker(self._deliver_view, thread_name="emerit-destinations-page")
            return self.table_views
        if self.views is not None and (
            name.startswith("bgs-goal:") or name in ("bgs_consignes", "consulted:bgs_consignes", "side:bgs_consignes")
        ):
            if getattr(self, "bgs_views", None) is None:
                self.bgs_views = ViewWorker(self._deliver_view, thread_name="emerit-sheet-bgs")
            return self.bgs_views
        if name in ("strategy", "strategy_instruction") and self.views is not None:
            if getattr(self, "strategy_views", None) is None:
                self.strategy_views = ViewWorker(self._deliver_view, thread_name="emerit-strategy")
            return self.strategy_views
        if name == "strategy_activity" and self.views is not None:
            return self.here_recap_views or self.views
        if name == "profile_roles" and self.views is not None:
            if getattr(self, "profile_views", None) is None:
                self.profile_views = ViewWorker(self._deliver_view, thread_name="emerit-profile")
            return self.profile_views
        if name in ("consulted:mining_inputs", "side:mining_inputs") and self.views is not None:
            if self.mining_guide_views is None:
                self.mining_guide_views = ViewWorker(self._deliver_view, thread_name="emerit-guide-local")
            return self.mining_guide_views
        if name in {
            "guide",
            "guide_origin",
            "consulted:guide",
            "consulted:guide_origin",
            "side:guide",
            "side:guide_origin",
        }:
            owner_key = name.rpartition(":")[0] or "here"
            owner = getattr(self, "side_sheet" if owner_key == "side" else owner_key, None)
            if (
                getattr(self, "guide_views", None) is not None
                and owner is not None
                and (name.endswith("guide_origin") or owner._guide_requested_without_history)
            ):
                if self.mining_guide_views is None:
                    self.mining_guide_views = ViewWorker(self._deliver_view, thread_name="emerit-guide-local")
                return self.mining_guide_views
            return getattr(self, "guide_views", None) or self.views
        return self.views

    def _request_here_recap(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Keep the local personal recap independent of a long-running guide."""
        if self._merits_stopping or self.quitting:
            return

        def receive(result: Any) -> None:
            if not self._merits_stopping and not self.quitting:
                apply(result)

        if self.here_recap_views is None:
            self._request_view(name, compute, receive)
            return
        self._appliers[name] = receive
        self.here_recap_views.request(name, compute)

    def _hurry_view(self, name: str) -> None:
        """Passe une vue demandée devant les autres au fil des vues (`ViewWorker.hurry`) ; sans fil (tests), la vue est
        déjà calculée."""
        worker = MainWindow._view_worker(self, name)
        if worker is not None:
            worker.hurry(name)

    def _request_rare_view(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Read rare-loop inputs independently of the general view queue."""
        if self._rare_stopping or self.quitting:
            return

        def receive(result: Any) -> None:
            if not self._rare_stopping and not self.quitting:
                apply(result)

        if self.rare_views is None:
            self._request_view(name, compute, receive)
            return
        self._appliers[name] = receive
        self.rare_views.request(name, compute)

    def _request_rare_sellers(self, owner: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Share one lazy local-reader worker across the two native system sheets."""
        if self._rare_stopping or self.quitting or owner not in {"here", "consulted", "side"}:
            return
        if self.rare_sellers_views is None:
            self.rare_sellers_views = ViewWorker(self._deliver_view, thread_name="emerit-rare-sellers")
        name = f"rare_sellers:{owner}"

        def receive(result: Any) -> None:
            if not self._rare_stopping and not self.quitting:
                apply(result)

        self._appliers[name] = receive
        self.rare_sellers_views.request(name, compute)

    def _request_markets_preload(self, owner: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Keep speculative local reads away from the visible view queue."""
        if self.quitting or self._markets_preload_stopped.is_set() or owner not in {"here", "consulted", "side"}:
            return
        if self.markets_preload_views is None:
            stopped, bridge = self._markets_preload_stopped, self.bridge

            def deliver(name: str, result: object) -> None:
                if not stopped.is_set():
                    bridge.event.emit(f"view:{name}", navigation_trace.for_bridge(result))

            self.markets_preload_views = ViewWorker(deliver, thread_name="emerit-markets-preload")
        name = f"markets_preload:{owner}"

        def receive(result: Any) -> None:
            if not self.quitting:
                apply(result)

        self._appliers[name] = receive
        visit = getattr(self, "_navigation_visit", None)
        if (
            isinstance(visit, navigation_trace.Visit)
            and visit.facet == "todo"
            and visit.screen == ("guide" if owner == "here" else "consulted")
            and getattr(self.tabs.currentWidget(), "key", None) == owner
        ):
            compute = navigation_trace.Read(visit, "markets_preload", compute)
            compute.note("queue", "worker")
        self.markets_preload_views.request(name, compute)

    def _request_once(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Une vue à usage unique (un envoi Discord, sous un nom à lui seul) : jamais regroupée avec une autre
        demande, livrée à celui qui l'a faite, puis oubliée."""

        def deliver(result: Any) -> None:
            self._appliers.pop(name, None)
            apply(result)

        self._request_view(name, compute, deliver)

    def _request_ground_once(self, name: str, compute: Callable[[], Any], apply: Callable[[Any], None]) -> None:
        """Read a local ground survey without waiting for unrelated sheet calculations."""
        if self.ground_views is None:
            self._request_once(name, compute, apply)
            return

        def deliver(result: Any) -> None:
            self._appliers.pop(name, None)
            apply(result)

        self._appliers[name] = deliver
        self.ground_views.request(name, compute)

    def _finish_local_worker(self) -> None:
        """Revoke and retire local results even if delivery to a closed window failed."""
        self.engine._local_ranking.begin_shutdown()
        self.engine._local_ranking.cleanup_retired()

    def stop_views(self) -> None:
        # Revoke immediately in RAM, before waiting on any worker. The Engine
        # owns the subsequent bounded cleanup even if a worker is still unwinding.
        self._local_stopping = True
        self._retire_ranking_choices()
        if visit := getattr(self, "_navigation_visit", None):
            visit.leave("shutdown")
            self._navigation_visit = None
        self.squad_page.cancel_pending_recap()
        self._local_scope = None
        self._local_mode = False
        self._local_request = None
        self.coalesce.stop()
        self.pending.clear()
        try:
            self.engine._local_ranking.issue_scope_receipt(self.engine._local_scope_authority)
        except ValueError:
            pass  # Engine already stopped; its shutdown owns the remaining resources.
        self._rare_stopping = True
        for each in self.sheets:
            each._cancel_mining_check()
            each.rare_circuit.stop()
        if self.rare_sellers_views is not None:
            self.rare_sellers_views.stop()
        self._markets_preload_stopped.set()
        if self.markets_preload_views is not None:
            self.markets_preload_views.stop(timeout=0)
        if hasattr(self, "rare_nearby_panel"):
            self.rare_nearby_panel.stop()
        self._stop_rules_document()
        self._collection_stopping = True
        self._stop_session_configuration()
        self._stop_language_confirmation()
        self._faction_preview_stopping = True
        self._sync_faction_preview(hidden=True)
        if self.faction_views is not None:
            self.faction_views.stop()
        self._data_locations_stopping = True
        self._journal_file_count_stopping = True
        self._database_file_size_stopping = True
        self._sync_database_file_size_visibility(hidden=True)
        self._sync_journal_file_count_visibility(hidden=True)
        self._recognised_commander_stopping = True
        self._sync_recognised_commander_visibility(hidden=True)
        self._merits_stopping = True
        self._cancel_merits_retry()
        for each in self.sheets:
            each.stop_guide_origin()
            each.stop_advice_fleet()
            each.stop_personal_powerplay()
        if self.ground_views is not None:
            self.ground_views.stop()
        if self.merits_views is not None:
            self.merits_views.stop()
        if self.here_recap_views is not None:
            self.here_recap_views.stop()
        if self.rare_views is not None:
            self.rare_views.stop()
        if self.local_ranking_views is not None:
            self.local_ranking_views.stop()
        if getattr(self, "bgs_views", None) is not None:
            self.bgs_views.stop()
        if getattr(self, "strategy_views", None) is not None:
            self.strategy_views.stop()
        if self.filter_views is not None:
            self.filter_views.stop()
        if self.table_views is not None:
            self.table_views.stop()
        if self.guide_views is not None:
            self.guide_views.stop()
        if getattr(self, "mining_guide_views", None) is not None:
            self.mining_guide_views.stop()
        if getattr(self, "profile_views", None) is not None:
            self.profile_views.stop()
        if self.views is not None:
            self.views.stop()

    def _receive_market_selection_stamp(self, stamp: object) -> bool:
        """Receive one ordered market choice and notify affected ground owners."""
        previous = getattr(self, "_market_selection_stamp", None)
        if not market_selection.accepts_stamp(stamp, previous):
            return False
        if stamp == previous:
            return True
        self._market_selection_stamp = stamp
        for each in getattr(self, "sheets", ()):
            each.ground_panel.projection_context_changed()
            each.projection_context_changed()
        panel = getattr(self, "rare_nearby_panel", None)
        notify = getattr(panel, "market_selection_changed", None)
        if callable(notify):
            notify()
        return True

    @_observe_ui_work("engine_event")
    def on_engine_event(self, kind: str, payload: object) -> None:
        """Les événements arrivent par rafales depuis les threads du moteur : on les regroupe."""
        if self._local_stopping:
            return
        if kind.startswith("view:"):
            apply = self._appliers.get(kind[5:])
            if isinstance(payload, navigation_trace.Reply):
                trace = payload.read
                trace.note(
                    "receive", "same_visit" if trace.visit is self._navigation_visit else "later_visit", trace.finished
                )
                if apply is not None:
                    navigation_trace.apply(trace, apply, payload.value)
                return
            if apply is not None:
                apply(payload)
            return
        if kind in {"strategy", "squadron", "terms", "reference"} or (
            kind == "profile" and (not isinstance(payload, dict) or set(payload.get("changed") or ()) != {"ship_roles"})
        ):
            self._powerplay_scope_revision += 1
            for each in self.sheets:
                each.powerplay_scope_changed()
        visit = getattr(self, "_navigation_visit", None)
        if visit is not None:
            if visit.screen == "guide" and kind == "live" and isinstance(payload, dict) and "system_address" in payload:
                visit = navigation_trace.select(visit, visit.screen, visit.facet, payload["system_address"])
                self._navigation_visit = visit
            if kind in {
                "derived",
                "candidates",
                "market_selection",
                "squadron",
                "bgs_goal",
                "ship_roles",
                "reference",
                "profile",
                "terms",
                "journal",
            }:
                visit.note("engine_event", kind, "received")
        if hasattr(self, "rare_nearby_panel"):
            self.rare_nearby_panel.check_generation()
        if self.squad_page.check_generation():
            if tab_workspace.exposed(self.tabs, self.squad_page) and self.squad_page.current_tab() in ("merits", "bgs"):
                self.pending.add("recap")
                if not self.coalesce.isActive():
                    self.coalesce.start(400)
        if kind == "recap_committed":
            return
        if kind == "webhook_write":
            self.receive_webhook_result(payload)
            return
        if kind == "merits_committed":
            if self._merits_stopping or self.quitting:
                return
            self.sheet_cache.invalidate(None, sections=("recap",))
            self._request_committed_merits()
            self._schedule_merits_retry()
            for each in self.sheets:
                previous = getattr(each, "_here_merits_eligible_at", None)
                boundary = self._merits_retry_after
                each._here_merits_eligible_at = max(previous, boundary) if previous is not None else boundary
                each._mark_here_stale()
            for current in tab_workspace.pages(self.tabs):
                if current in self.sheets and current._here_recap_target() is not None:
                    current._show_here_pending()
            self.pending.add("here_merits")
            self.squad_page.mark_stale()
            self.pending.add("recap")
            if not self.coalesce.isActive():
                self.coalesce.start(400)
            return
        data = payload if isinstance(payload, dict) else {}
        for each in self.sheets:
            if kind == "activities" or (kind == "profile" and "activities" in (data.get("changed") or ())):
                each.sync_mining_profile()
            each.sync_advice_fleet()
            each.rare_circuit.sync()
            role_changed = getattr(getattr(each, "markets_panel", None), "role_snapshot_changed", None)
            if callable(role_changed):
                role_changed()
        global_changes = {
            "started",
            "reference",
            "squadron",
            "terms",
            "profile",
            "methods",
            "capacity",
            "strategy",
            "focus",
        }
        relevant_job = (
            kind == "job"
            and not data.get("running")
            and data.get("name")
            in {
                "history",
                "factions",
                "enrich",
                "rings",
                "markets",
                "powerplay",
                "seed",
                "prune",
                "candidates",
                "rescan",
            }
        ) or (kind == "job" and not data.get("running") and data.get("name") == "derive" and data.get("status") != "ok")
        if kind in {"journal", "derived", "started", "candidates", "profile", "methods", "capacity"} or relevant_job:
            # Journal notifications carry a count, not a reliable measure-event classification.
            self._invalidate_rules_document()
            self.pending.add("rules_document")
        changes: tuple[tuple[int | None, tuple[str, ...] | None], ...] = ()
        if kind in ("journal", "derived"):
            hint = data.get("cache_changes")
            domains = set(CACHE_JOURNAL_DOMAINS) | {"powerplay", "markets:here", "markets:around", "ground:survey"}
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
            changes = tuple((item[0], tuple(item[1])) for item in hint) if valid else ((None, None),)
        elif kind == "live":
            # A live repaint cannot change a received quote or ground observation.
            changes = ((None, CACHE_JOURNAL_DOMAINS),)
        elif kind == "candidates" or (kind == "job" and not data.get("running") and data.get("name") == "candidates"):
            changes = ((None, (*CACHE_JOURNAL_DOMAINS, "powerplay")),)
        elif kind == "estimate_ship":
            changes = ((None, ("guide", "combat")),)
        elif kind == "profile" and set(data.get("changed") or ()) <= {"ship_roles"}:
            changes = ()
        elif kind in global_changes or relevant_job:
            changes = ((None, None),)
        elif kind in ("ground", "bgs_goal"):
            address = data.get("system_address", data.get("address"))
            affected = (
                ("guide", "ground:survey", "recap", "markets:here") if kind == "ground" else ("guide", "powerplay")
            )
            changes = ((address if type(address) is int and address > 0 else None, affected),)
        for address, sections in changes:
            self.sheet_cache.invalidate(address, sections=sections)
            for each in self.sheets:
                each.invalidate_cache(address, sections=sections, invalidate_shared=False)
        if changes:
            for each in self.sheets:
                each.retire_personal_powerplay_if_changed()
        if kind in ("journal", "live"):
            for each in self.sheets:
                current = each._panel_cache_projection_key()
                for panel in (each.markets_panel, each.ground_panel):
                    if panel._cache_key is not None and panel._cache_key != current:
                        panel.invalidate_commands()
        if kind in ("journal", "live", "started", "terms"):
            self.pending.add("observed")
        if kind == "bgs_goal":
            self.bgs_goal_ui.invalidate(data.get("address"))
            return
        if kind in ("journal", "derived", "started") or (
            kind == "job" and not data.get("running") and data.get("name") in ("history", "factions", "enrich")
        ):
            self.bgs_goal_ui.invalidate()
        if kind in ("journal", "derived", "ground", "methods", "capacity", "started") or (
            kind == "profile" and set(data.get("changed") or ()) - {"ship_roles"}
        ):
            self.mineral_search_panel.mark_stale()
        elif kind == "ship_roles" and set(data.get("assignments") or ()) & {"ring_mining", "planetary_mining"}:
            self.mineral_search_panel.mark_stale()
        elif kind == "job" and not data.get("running") and data.get("name") in ("rings", "enrich", "history", "seed"):
            self.mineral_search_panel.mark_stale()
        if kind == "terms":
            self.mineral_search_panel.retranslate()
            self.rare_nearby_panel.invalidate()
            self.rare_nearby_panel.retranslate()
            for each in self.sheets:
                if each.powerplay_panel.bgs_goal_panel is not None:
                    each.powerplay_panel.bgs_goal_panel.language_changed()
        if self._opening_open and kind in ("journal", "live", "journal_seen"):
            # un lot de journaux (rattrapage du démarrage, jeu lancé après Emerit) : l'écran d'ouverture se réévalue
            # quand la rafale s'arrête
            self._opening_settle.start(OPENING_SETTLE_MS)
        if kind == "journal_seen":
            return  # des lignes non retenues : elles ne datent que la session
        if kind == "health":
            self._show_health()  # une erreur d'écriture résolue, un dossier des journaux choisi
            return
        if kind == "write_error":
            self._show_health()  # The persistent indicator owns this failure until the next successful write.
            # un ciblage non écrit : les cases et les boutons des encadrés des jours reviennent à ce que dit la base
            for each in self.sheets:
                each.here_focus_box.restore()
                each.powerplay_panel.focus_box.restore()
            return
        if kind == "reference" or (kind == "profile" and "reference" in (data.get("changed") or ())):
            self._invalidate_periodic_candidates()
            self._periodic_last_location = object()
            if self._periodic_ranking_visible():
                self.pending.add("candidates")
        if kind == "live":
            if self._periodic_ranking_visible():
                self._periodic_live_hint(data)
            else:
                self._invalidate_periodic_candidates()
            scope = self._local_scope
            if (
                scope is not None
                and scope.departure_revision is not None
                and (scope.departure_revision != self.engine.live._departure_revision)
            ):
                self._leave_changed_local_ranking(tr("Le point de départ a changé. Calcule à nouveau pour ce rayon."))
            self.pending.update({"guide", "context"})  # ta position a changé : le bandeau la suit
        elif kind in ("derived", "candidates", "started"):
            self.pending.update({"candidates", "guide", "activity", "context"})
            if kind == "candidates":
                if self._nearby_preview and data.get("run_id") and data.get("ranking_epoch"):
                    self._return_to_global()
                self.strategy_page.mark_stale()
                self.pending.add("strategy")
                for each in self.sheets:
                    each.powerplay_stale()
                    each.dashboard_stale()
            if kind == "derived":
                self.squad_page.sessions.mark_stale()  # tes sessions et tes ventes viennent de la dérivation
            if kind == "started":
                self.pending.add("names")
                self._show_health()
                if data.get("took_over"):  # en retrait au lancement, la fenêtre collecte : la bannière s'en va
                    self.statusBar().showMessage(
                        tr("l'autre Emerit s'est arrêté : cette fenêtre reprend la collecte"), 10000
                    )
            if data.get("reranked"):  # pas de recalcul : la table portait déjà ce que vaut chaque activité
                self.statusBar().showMessage(tr("classement mis à jour pour ces activités"), 8000)
        elif kind == "job":
            name = data.get("name")
            known_job = name if type(name) is str and name in present.JOB_NAMES else None
            with navigation_trace.job_delivery(visit, known_job, bool(data.get("running"))):
                if data.get("name") == "candidates":  # la pastille de « Ce que j'évalue » dit le recalcul en cours
                    self._ranking_running = bool(data.get("running"))
                    if self._ranking_running:
                        self._maybe_start_nearby_preview()
                    self._show_freshness()
                    self._show_empty()  # « Premier classement en calcul… » tant qu'il n'y a pas de table
                self._show_health()  # la tâche en cours, sa réussite ou son erreur : la santé et la bannière suivent
                if not data.get("running"):
                    if data.get("name") in CONTEXT_JOBS:
                        self.pending.add("context")
                    if data.get("name") in NAMES_JOBS:
                        self.pending.add("names")
                if data.get("running"):
                    # message sans limite de temps : il reste jusqu'à ce que la tâche rende la main
                    self.statusBar().showMessage(tr("{0} en cours…").format(present.job_name(data)))
                    return
                self.pending.add("activity")
                if data.get("name") in ("powerplay", "history", "candidates"):
                    self.strategy_page.mark_stale()  # nouvelles données : recalcul au prochain passage sur l'onglet
                    for each in self.sheets:
                        each.powerplay_stale()  # la facette « Powerplay et BGS » aussi
                        if data.get("name") in ("powerplay", "history"):
                            each.dashboard_stale()  # et les consignes de « Quoi faire », une fois
                self._deferred_settings.add("squadron")
                quiet = False
                if data.get("name") == "discord":
                    self._deferred_settings.add("discord")
                    # un passage sans envoi, tous les quarts d'heure, ne s'annonce pas
                    quiet = data.get("status") == "ok" and data.get("summary") in alerts.QUIET_SUMMARIES
                self._sync_deferred_settings()
                if not quiet:
                    status = data.get("status")
                    summary = data.get("summary") or ""
                    if isinstance(summary, str) and summary.startswith("DerivationSnapshotChanged:"):
                        summary = tr(frame_view.BANNER_DERIVATION_JOB)
                    name = present.job_name(data)
                    state = tr(present.JOB_STATUSES[status]) if status in present.JOB_STATUSES else status
                    message = (
                        tr("tâche {0} : {1} ({2})").format(name, state, summary)
                        if summary
                        else tr("tâche {0} : {1}").format(name, state)
                    )
                    self.statusBar().showMessage(message, 15000)
        elif kind == "journal":
            self.squad_page.mark_stale()  # un saut, des mérites : l'écran Bilan se recalcule à son prochain passage
            for each in self.sheets:
                each._mark_here_stale()
                each.combat_stale()
            self._rules_combat_stale = True
            # le centre est ta position (ou le profil, faute d'elle) : la phrase du périmètre suit tes sauts
            origin = (self._auto_scope or {}).get("origin")
            following = origin in (profile.DEPARTURE_COMMANDER, profile.DEPARTURE_PROFILE)
            if following:
                self._sync_deferred_settings(scope=True)
            self.pending.add("context")  # des mérites, un saut : le bandeau les relit, hors du fil de l'interface
            self.statusBar().showMessage(tr("journaux : lot de {0} événement(s)").format(data.get("rows")), 5000)
        elif kind == "squadron":
            self.refresh_squadron()
            self.squad_page.mark_stale()
            self.strategy_page.mark_stale()
            self.pending.update({"activity", "strategy", "guide", "context"})
        elif kind == "strategy":
            # une cible posée ou retirée : la marque de l'écran Ici et celle du bandeau suivent
            self.pending.update({"strategy", "guide", "context"})
            for each in self.sheets:
                each.powerplay_stale()
        elif kind == "auto_share":
            # des réglages Discord enregistrés : la phrase du périmètre et la tuile Cycle de Stratégie suivent
            self._deferred_settings.add("discord")
            self._sync_deferred_settings()
            self.pending.add("activity")
            self.strategy_page.mark_stale()
        elif kind == "focus":
            # un jour ciblé relevé, confirmé ou refusé : ta part, la fiche du système et les jours se recalculent
            self.squad_page.mark_stale()
            self.strategy_page.focus_changed(data.get("system_address"))
            for each in self.sheets:
                each.powerplay_stale()
            self.pending.update({"guide", "here", "context"})
        elif kind == "ground":
            # un emplacement d'extraction au sol noté ou retiré (D215) : la facette « Au sol » de son système suit ;
            # un lot de journaux qui touche le sol (D229), une fois écrit
            if data.get("journal") and data.get("system_address") is not None:
                self._ground_due.add(int(data["system_address"]))
                self._ground_settle.start(GROUND_SETTLE_MS)
            else:
                market_context_only = data.get("market_context_only") is True and set(data) == {
                    "system_address",
                    "market_context_only",
                }
                context_only = market_context_only or (
                    data.get("rig_recovery") is True and set(data) == {"system_address", "rig_recovery"}
                )
                for each in self.sheets:
                    each.ground_changed(
                        data.get("system_address"), revoke_form=not context_only, defer_read=market_context_only
                    )
                    if data.get("rig_recovery"):
                        each._refresh_rigs()
                if data.get("rig_recovery"):
                    self.guide.on_event(data)
        elif kind == "market_selection":
            facts = data.get("selection") or {}
            if not market_selection.accepts_stamp(facts.get("stamp"), getattr(self, "_market_selection_stamp", None)):
                return
            for each in self.sheets:
                each.invalidate_cache()
            self._receive_market_selection_stamp(facts.get("stamp"))
            self.strategy_page.market_selection_changed(facts)
            self._table_quick = None
            self.pending.update({"candidates", "strategy"})
            self._show_freshness()
            for each in self.sheets:
                each.dashboard_stale()
                each.market_selection_changed(facts)
                each.powerplay_stale()
        elif kind == "guide":
            self.guide.on_event(data)  # l'itinéraire du guidage au sol a changé (D220) : toutes ses pièces suivent
        elif kind == "ship_roles":
            if (
                getattr(self, "_profile_roles_open", False)
                and not self._profile_roles_inflight
                and (
                    not self.profile_editor._roles_received
                    or self.profile_editor._roles_context is not None
                    and self.profile_editor._roles_context.get("fleet_status", "received") != "received"
                )
                and self.engine.role_editor_generation() != self._profile_roles_attempted_generation
            ):
                self._request_profile_roles()
            self._show_profile()
            self._show_freshness()
            if data.get("assignments"):
                self.pending.update({"role_guide", "candidates"})
                for each in self.sheets:
                    each.dashboard_stale()
            elif any(getattr(each, "role_receipt_needed", lambda: False)() for each in self.sheets):
                self.pending.add("role_guide")
        elif kind == "estimate_ship":
            for each in self.sheets:
                each._invalidate_changed_scenarios()
                each.personal_powerplay_context_changed()
                if each.facet() == "powerplay" and tab_workspace.exposed(self.tabs, each):
                    each._show_powerplay()
            self.pending.add("guide")
        elif kind == "update_history":
            show_update_history(self.update_history_label, self.engine.update_history)
        elif kind == "update_preparation":
            self._show_update_preparation()
        elif kind == "update":
            self._show_update(data.get("version"), data.get("notes"))
            self._show_health()  # la bannière l'annonce aussi
        elif kind == "strategy_instruction":
            self.strategy_page.refresh_instruction()
        elif kind in ("tracked_outing", "outing_error"):
            context = self._context or {}
            if data.get("owner") == context.get("tracking_owner") and (
                kind == "outing_error" or data["revision"] == self.engine.outing_revision
            ):
                self._outing_pending_owner = None
                if kind == "outing_error":
                    self._outing_message = data["reason"]
                else:
                    self._context = {**context, "active_outing": data["plan"], "outing_revision": data["revision"]}
                    self._outing_message = ""
                    if not data["plan"]:
                        self.statusBar().showMessage(tr("Suivi terminé."), 5000)
                self._show_outing_state()
            if kind == "tracked_outing":
                self.pending.update({"context", "trials"})
        elif kind == "manual_update_check":
            self._finish_update_check(data)
        elif kind == "terms":
            self.on_terms_changed()  # « Termes du jeu » changé dans Réglages : appliqué sans redémarrage
        if self.pending and not self.coalesce.isActive():
            self.coalesce.start(400)

    def _flush_ground(self) -> None:
        """Les systèmes dont un lot de journaux a touché le sol : leur facette « Au sol » se refait (montrée), ou à son
        affichage."""
        due, self._ground_due = self._ground_due, set()
        for address in due:
            for each in self.sheets:
                each.ground_changed(address)

    @_observe_ui_work("flush")
    def flush_pending(self) -> None:
        if self._local_stopping:
            self.pending.clear()
            return
        pending, self.pending = self.pending, set()
        if "rules_document" in pending:
            self._sync_rules_document()
        if "observed" in pending:
            for current in tab_workspace.pages(self.tabs):
                if current in self.sheets:
                    current.refresh_observed_banner()
        # la fiche de l'écran Ici d'abord : le fil des vues sert les demandes dans leur ordre, et le bandeau peut
        # attendre (brièvement) que l'écrivain valide le lot de journaux qui l'a fait relire
        if "guide" in pending or "role_guide" in pending:
            for each in self.sheets:
                if "guide" in pending or not each.guide_reads_latest_fleet():
                    each._guide_event()
                each._show_combat()
            if tab_workspace.exposed(self.tabs, self.rules_page):
                self._show_rules_combat()
        if "context" in pending or "names" in pending:
            self.refresh_context(names="names" in pending)
        if "candidates" in pending:
            self._ranking_choices_due = True
            if self._ranking_page_exposed():
                self.refresh_candidates()
        if "here" in pending:
            for each in self.sheets:
                if each.guide_address is not None or each is self.here:
                    each.refresh_here(force=True)
        if "here_merits" in pending:
            for current in tab_workspace.pages(self.tabs):
                target = current._here_recap_target() if current in self.sheets else None
                if target is not None:
                    current.refresh_here(force=True, recap_only=True, target_address=target)
        if "activity" in pending and tab_workspace.exposed(self.tabs, self.activity_page):
            self.refresh_activity()
        if "strategy" in pending and tab_workspace.exposed(self.tabs, self.strategy_page):
            self.strategy_page.refresh(force=True)
        if "trials" in pending:  # les termes du jeu ont changé : ses marchandises, sites et outils en sont
            self.squad_page.sessions.mark_stale()
            if tab_workspace.exposed(self.tabs, self.squad_page) and self.squad_page.current_tab() == "sessions":
                self.squad_page.sessions.refresh(force=True)
        if "recap" in pending and tab_workspace.exposed(self.tabs, self.squad_page):
            if self.squad_page.current_tab() in ("merits", "bgs"):
                self.squad_page.refresh(force=True)

    def _invalidate_periodic_candidates(self) -> None:
        """Revoke periodic reuse without acknowledging an in-flight table read."""
        self._periodic_candidates_generation = getattr(self, "_periodic_candidates_generation", 0) + 1
        self._periodic_candidates_receipt = None

    def _periodic_candidates_due(self) -> bool:
        """Wait on a received page until its context changes or its fallback becomes due."""
        receipt = getattr(self, "_periodic_candidates_receipt", None)
        admission = self._global_admission or {}
        spec = self._current_filter()
        if getattr(self, "_page_table_inflight", None) is not None and getattr(
            self, "_periodic_candidates_followup", False
        ):
            return False  # The single dirty follow-up is already owned by this in-flight read.
        if getattr(self, "_page_context_pending", False):
            return getattr(self, "_page_table_inflight", None) is None
        if (
            receipt is None
            or self._local_mode
            or self._table_error
            or self._table_force
            or admission.get("state") not in ("current", "dated", "historical")
            or (admission.get("read_failed") or admission.get("state") == "historical")
            and not admission.get("previous_context_page")
            or spec.max_age_hours is not None
            or getattr(self, "_page_first_paint_inflight", None) is not None
            or getattr(self, "_page_pending_previous", None) is not None
            or "candidates" in self.pending
        ):
            return True
        if type(receipt) is not tuple or len(receipt) != 7 or receipt[4] != admission.get("state"):
            return True
        if receipt[4] == "dated":
            if not self.engine.ranking_dated_owner_matches(receipt[5]):
                return True
        else:
            try:
                role_stamp, prose_key, departure_revision = receipt[6]
                if (
                    not self.engine.ranking_epoch_matches(receipt[5])
                    or self.engine.departure() != (receipt[1], receipt[2])
                    or self.engine.role_context_stamp() != role_stamp
                    or self.engine.ranking_prose().key != prose_key
                    or (departure_revision is not None and self.engine.live.departure_revision() != departure_revision)
                ):
                    return True
            except Exception:  # noqa: BLE001 - an unreadable RAM context must be refreshed
                return True
        query = (
            json.dumps(spec.as_dict(), ensure_ascii=False, sort_keys=True),
            present.encode_sort(self.sort_spec),
            self.row_limit,
            getattr(self, "page_index", 0) * self.row_limit,
            destinations_view.shown_columns(self.candidate_columns, mining=self._mining()),
        )
        if receipt[3] != query:
            return True
        if getattr(self, "_page_table_inflight", None) is not None:
            return False  # One normal read is already in progress; dirty events still request a follow-up.
        elapsed = self._periodic_candidates_clock() - receipt[0]
        return elapsed < 0 or elapsed >= 30.0

    @staticmethod
    def _periodic_candidates_clock() -> float:
        return time.monotonic()

    def _periodic_candidates_received(self, payload: Mapping[str, Any]) -> None:
        """Arm periodic reuse only for a complete page received for this request."""
        page, info = payload.get("page") or {}, payload.get("reference_info")
        historical = _previous_context_page(payload)
        if historical:
            # Track the request's live context for invalidation. The displayed rows keep their stored context.
            info = {"name": payload.get("reference"), "mode": payload.get("departure_mode_at_request")}
        rows = payload.get("rows")
        page_rows, filtered, total = page.get("rows"), page.get("filtered"), page.get("total")
        offset, limit = payload.get("offset", 0), payload.get("limit")
        complete = (
            type(rows) is list
            and type(page_rows) is list
            and rows == page_rows
            and type(filtered) is int
            and type(total) is int
            and 0 <= filtered <= total
            and type(offset) is int
            and offset >= 0
            and type(limit) is int
            and limit > 0
            and len(rows) == min(limit, max(0, filtered - offset))
            and (bool(rows) or (filtered == 0 and offset == 0))
        )
        generation = getattr(self, "_periodic_candidates_generation", 0)
        if payload.get("periodic_generation") != generation:
            return
        if (
            payload.get("prelude") is not None
            or payload.get("local_request") is not None
            or payload.get("error")
            or (payload.get("read_failure") or page.get("ranking_state") not in ("current", "dated"))
            and not historical
            or not complete
            or not isinstance(info, dict)
            or info.get("mode") not in ("choisi", "commandant", "profil")
            or not isinstance(info.get("name"), str)
            or info.get("name") != payload.get("reference")
        ):
            self._periodic_candidates_receipt = None
            return
        owner = payload.get("ranking_dated_owner") if page["ranking_state"] == "dated" else payload.get("ranking_epoch")
        if page["ranking_state"] == "dated":
            if (
                owner is None
                or owner is not page.get("ranking_dated_owner")
                or not self.engine.ranking_dated_owner_matches(owner)
            ):
                self._periodic_candidates_receipt = None
                return
        elif not self.engine.ranking_epoch_matches(owner):
            self._periodic_candidates_receipt = None
            return
        current_context = None
        if page["ranking_state"] != "dated":
            role_stamp = payload.get("ship_role_context_stamp")
            prose = payload.get("prose_context")
            prose_key = getattr(prose, "key", None)
            try:
                if (
                    role_stamp is None
                    or prose_key is None
                    or payload.get("departure_mode_at_request") != info["mode"]
                    or self.engine.departure() != (info["name"], info["mode"])
                    or self.engine.role_context_stamp() != role_stamp
                    or self.engine.ranking_prose().key != prose_key
                ):
                    self._periodic_candidates_receipt = None
                    return
                departure_revision = payload.get("departure_revision_at_request") if info["mode"] != "choisi" else None
                if info["mode"] != "choisi" and (
                    type(departure_revision) is not int or departure_revision != self.engine.live.departure_revision()
                ):
                    self._periodic_candidates_receipt = None
                    return
            except Exception:  # noqa: BLE001 - an unreadable RAM context cannot arm reuse
                self._periodic_candidates_receipt = None
                return
            current_context = (role_stamp, prose_key, departure_revision)
        self._periodic_candidates_reference = (info["name"], info["mode"])
        self._periodic_last_location = info["name"] if info["mode"] == "commandant" else None
        query = (
            payload["encoded_filter"],
            present.encode_sort(payload["sort"]),
            payload["limit"],
            payload.get("offset", 0),
            payload.get("columns"),
        )
        self._periodic_candidates_receipt = (
            self._periodic_candidates_clock(),
            info["name"],
            info["mode"],
            query,
            page["ranking_state"],
            owner,
            current_context,
        )

    def _periodic_live_hint(self, data: Mapping[str, Any]) -> None:
        """Use an emitted location only as a reason to reread the real context."""
        reference = getattr(self, "_periodic_candidates_reference", None)
        receipt = getattr(self, "_periodic_candidates_receipt", None)
        name = data.get("star_system")
        invalid = "star_system" not in data or (name is not None and (not isinstance(name, str) or not name.strip()))
        previous = getattr(self, "_periodic_last_location", object())
        self._periodic_last_location = name if not invalid else object()
        if not invalid and previous == name:
            return
        if reference is None or reference[1] == "choisi":
            if receipt is None:
                self._periodic_candidates_dirty()
            return
        changed = (
            invalid
            or (reference[1] == "commandant" and name != reference[0])
            or (reference[1] == "profil" and name is not None)
        )
        if changed or getattr(self, "_page_table_inflight", None) is not None:
            self._periodic_candidates_dirty()

    def _periodic_candidates_dirty(self) -> None:
        if getattr(self, "_page_table_inflight", None) is not None:
            if not getattr(self, "_periodic_candidates_followup", False):
                self._invalidate_periodic_candidates()
                self._periodic_candidates_followup = True
        elif "candidates" not in self.pending:
            self._invalidate_periodic_candidates()
            self.pending.add("candidates")

    def _ranking_page_exposed(self) -> bool:
        return (
            self.isVisible()
            and not self.isMinimized()
            and tab_workspace.exposed(self.tabs, self.candidates_page)
            and self.destinations_stack.currentWidget() is self.candidates_rank_page
        )

    def _refresh_returned_ranking(self) -> None:
        """Consume changes accumulated during absence, including the pending notification timer."""
        if self._ranking_choices_due or "candidates" in self.pending:
            self.refresh_candidates()
        elif not self._ranking_choices_pending:
            self.refresh_candidates_table()
        self._maybe_start_nearby_preview()

    def _periodic_ranking_visible(self) -> bool:
        return (
            not self._local_mode
            and tab_workspace.exposed(self.tabs, self.candidates_page)
            and self.destinations_stack.currentWidget() is self.candidates_rank_page
        )

    def _refresh_sheet_clock(self, current: SystemSheet) -> None:
        current.refresh_observed_banner()
        target = current._here_recap_target()
        if target is not None and (
            (current._here_stale and getattr(current, "_here_merits_eligible_at", None) is not None)
            or current.here_period_changed(target)
        ):
            current.refresh_here(recap_only=True, target_address=target)
        if current._guide_stale:
            current.refresh_guide()
        elif time.monotonic() - current._guide_requested_at >= GUIDE_CLOCK_SECONDS:
            current.refresh_clock_guide()
        if current.facet() == "powerplay":
            current._show_powerplay(poll=True)
        elif current.facet() == "measures":
            current._show_combat(poll=True)

    def refresh_periodic(self) -> None:
        self.refresh_frame()
        take_changes = getattr(self.engine, "take_body_changes", None)
        changed = take_changes() if take_changes is not None and not self._sheet_reads_suspended else set()
        if changed is None or changed:
            addresses = self.sheet_cache.addresses() | {
                sheet.ground_panel.address for sheet in self.sheets if sheet.ground_panel.address is not None
            }
            for address in addresses if changed is None else addresses & changed:
                panels = [sheet.ground_panel for sheet in self.sheets if sheet.ground_panel.address == address]
                if not panels:
                    self.sheet_cache.invalidate(address, sections=("ground:survey",))
                for panel in panels:
                    panel.invalidate_commands()
                    panel.mark_stale(revoke_form=False)
                    panel.defer_stale_read()
        for current in tab_workspace.pages(self.tabs):
            if current in self.sheets:
                if self._sheet_reads_suspended:
                    current._window_reads_due.add("clock")
                else:
                    self._refresh_sheet_clock(current)
            elif current is self.rules_page:
                self._sync_rules_document()
                self._show_rules_combat()
            elif current is self.candidates_page:
                if (
                    self._ranking_page_exposed()
                    and not self._ranking_choices_pending
                    and self._page_table_inflight is None
                    and (self._ranking_choices_due or self._periodic_candidates_due())
                ):
                    self._refresh_returned_ranking()
            elif current is self.activity_page:
                self.refresh_activity()
            elif current is self.strategy_page:
                self.strategy_page.refresh_if_stale()  # une à deux secondes de calcul : au plus une fois par minute
            elif current is self.squad_page:
                self.squad_page.refresh_if_stale()

    def _sheet_bgs_advice(self, address: int, *, first: bool = False) -> None:
        """A first panel read can arrive during a cold guide's own verified BGS read."""
        sections = ("guide", "powerplay")
        invalidate = not first or self.sheet_cache.has_section(address, sections)
        if invalidate:
            self.sheet_cache.invalidate(address, sections=sections)
        visit = self._navigation_visit
        if visit is not None and visit.address == address:
            visit.note("bgs_advice", "bgs_goal", "loaded" if first else "changed")
        for system_sheet in self.sheets:
            system_sheet._bgs_consignes_changed(address, invalidate=invalidate, shared=False)

    def _trace_screen_selection(self) -> None:
        current = self.tabs.currentWidget()
        if current in self.sheets:
            address = current._physical_target()[0]
            self._navigation_visit = navigation_trace.select(
                self._navigation_visit, "guide" if current is self.here else "consulted", current.facet(), address
            )
        elif current is self.candidates_page:
            detail = self.destinations_stack.currentWidget()
            facet = (
                "mineral_search"
                if detail is self.mineral_search_panel
                else "rare_nearby"
                if detail is self.rare_nearby_panel
                else "ranking"
            )
            self._navigation_visit = navigation_trace.select(self._navigation_visit, "candidates", facet)
        elif current is getattr(self, "strategy_page", None) and current is not None:
            facet = current.table_kind or current.current_key()
            self._navigation_visit = navigation_trace.select(self._navigation_visit, "strategy", facet)
        elif 0 <= self.tabs.currentIndex() < len(self.screen_keys):
            self._navigation_visit = navigation_trace.select(
                self._navigation_visit, self.screen_keys[self.tabs.currentIndex()]
            )
        if self._navigation_visit is not None:
            self._navigation_visit.window_visible(self.isVisible() and not self.isMinimized())

    def on_tab_changed(self, _index: int) -> None:
        self._activity_return = None
        visible = self.tabs.visible_pages()
        for previous in self._previous_pages:
            if previous not in visible and previous in self.sheets:
                previous._cache_save_reading()
                if previous.facet() == "powerplay":
                    previous.leave_powerplay()
        self._previous_pages = visible
        if self.tabs.keeping_page:
            self._trace_screen_selection()
            self._show_back_buttons()
            self._sync_powerplay_interest()
            self._sync_rules_interest()
            if self.squad_page not in visible:
                self.squad_page.cancel_pending_recap()
            if self.candidates_page not in visible:
                self._retire_ranking_choices()
            self.search_shortcut.setEnabled(self.tabs.currentWidget() in (self.candidates_page, self.rules_page))
            return
        self._invalidate_first_paint()
        self._invalidate_periodic_candidates()
        if not self._navigating and self.history:
            # un saut (la barre de navigation, un raccourci, le bandeau de contexte, une bannière) : l'historique de
            # retour ne vaut plus
            self.history.clear()
            self._show_back_buttons()
        self.search_shortcut.setEnabled(self.tabs.currentWidget() in (self.candidates_page, self.rules_page))
        self.context_bar.hide_message()  # le message sous la recherche ne suit pas d'un écran à l'autre
        current = self.tabs.currentWidget()
        self._trace_screen_selection()
        if current is self.candidates_page:
            self._trace_destination_content()
        elif not tab_workspace.exposed(self.tabs, self.candidates_page):
            self._retire_ranking_choices()
        if not tab_workspace.exposed(self.tabs, self.squad_page):
            self.squad_page.cancel_pending_recap()
        if current is self.candidates_page and hasattr(self, "pending_filter"):
            if self.destinations_stack.currentWidget() is self.candidates_rank_page:
                self._request_first_paint()
                if self.isVisible() and not self.isMinimized():
                    self._refresh_returned_ranking()
                else:
                    self._resume_destinations = True
        self._sync_rules_interest()
        if current in self.sheets and current._window_reads_due and not self._sheet_reads_suspended:
            QTimer.singleShot(0, self, self._resume_window_sheet)
        self._sync_powerplay_interest()
        if current in self.sheets:
            current._trace_content()
            current.refresh_observed_banner()
            target = current._here_recap_target()
            if (
                target is not None
                and current._here_stale
                and getattr(current, "_here_merits_eligible_at", None) is not None
            ):
                current._show_here_pending()
                self.pending.add("here_merits")
                if not self.coalesce.isActive():
                    self.coalesce.start(400)
            elif target is not None and current.here_period_changed(target):
                current.refresh_here(recap_only=True, target_address=target)
        if current is self.candidates_page and self._columns_news:
            self._say_columns_news()  # « Nouveau : choisis tes colonnes », une fois
        if current in self.sheets and (current._guide_stale or not current._guide_requested_at):
            if not current._try_cached_guide():
                current.refresh_guide()  # missing values still use the native, correlated reader
        elif self.tabs.currentWidget() is self.strategy_page:
            self.strategy_page.trace_visible_board()
            self.strategy_page.refresh_if_stale()
        elif self.tabs.currentWidget() is self.squad_page:
            self.squad_page.refresh_if_stale()
        elif self.tabs.currentWidget() is self.settings_page:
            self._sync_deferred_settings(scope=True)
        if current in self.sheets and current.facet() == "powerplay":
            current._show_powerplay()
        elif current in self.sheets and current.facet() == "measures":
            current._show_combat()
        elif current is self.rules_page:
            self._show_rules_combat()
        self._sync_recognised_commander_visibility()
        self._sync_database_file_size_visibility()
        self._sync_journal_file_count_visibility()
        self._render_data_locations()
        self._sync_faction_preview()

        self._sync_language_confirmation()
        self._sync_session_configuration()

    def _sync_powerplay_interest(self) -> None:
        """Prefer the focused sheet while retaining a visible sheet beside another screen."""
        current = self.tabs.currentWidget()
        page = (
            current
            if isinstance(current, SystemSheet)
            else next((p for p in tab_workspace.pages(self.tabs) if isinstance(p, SystemSheet)), None)
        )
        target = page._guide_target() if page is not None else None
        self.engine.set_powerplay_interest(target[0] if target is not None else None)

    # --- navigation : ouvrir un système, revenir ----------------------------------------------

    def open_system(
        self,
        address: int,
        name: str | None,
        *,
        facet: str | None = None,
        allow_enrichment: bool = True,
        ground_body: str | None = None,
    ) -> None:
        """Ouvre la fiche d'un système, depuis toute liste et tout bouton : le seul chemin (proposition 3.5), la fiche
        consultée. Avant d'ouvrir, l'endroit où tu es s'empile dans l'historique de la fenêtre : le retour de la fiche y
        ramène et le nomme. `facet` : ce que la fiche montre d'abord (« todo », « mining », « powerplay »,
        « measures ») ; « Quoi faire » sans elle."""
        origin = self._location()
        if self.tabs.split_active:
            visible_sheet = self.pins.displayed_sheet(int(address))
            if visible_sheet is not None:
                self.tabs.setCurrentWidget(visible_sheet)
        navigation.push(self.history, origin)
        self._open_consulted(
            int(address), name, facet or "todo", allow_enrichment=allow_enrichment, ground_body=ground_body
        )
        self._show_back_buttons()

    def _open_consulted(
        self,
        address: int,
        name: str | None,
        facet: str,
        *,
        allow_enrichment: bool = True,
        ground_body: str | None = None,
    ) -> None:
        """La fiche consultée sur ce système et cette facette, à l'écran ; sa facette se pose avant le système, pour
        ne rien calculer de l'ancien."""
        self._navigation_visit = navigation_trace.select(
            self._navigation_visit, "consulted", facet if facet in present.SHEET_FACETS else "-", address
        )
        self._navigating = True
        try:
            active = self.tabs.currentWidget()
            keep = next((p for p in self.tabs.visible_pages() if p is not active), None)
            page = self._sheet_for_address(address, keep)
            page.show_facet(facet, quiet=True)
            page.consult(address, name, allow_enrichment=allow_enrichment, ground_body=ground_body)
            self.tabs.setCurrentWidget(page)
            self.tabs.captions()
            self._sync_powerplay_interest()
        finally:
            self._navigating = False

    def _activity_rule_location(self, source: SystemSheet, receipt: Any) -> navigation.Location:
        return replace(
            self._location(),
            address=receipt.address,
            name=receipt.system_name,
            facet="todo",
            activity_anchor=source.activity_rule_origin(receipt),
            allow_enrichment=False,
        )

    def open_activity_reading(self, source: SystemSheet, key: str, anchor: str) -> None:
        """Keep the originating row in navigation while consulting its local explanation."""
        navigation.push(
            self.history,
            replace(
                self._location(),
                address=source.guide_address,
                name=source.guide_system_name,
                facet="todo",
                activity_anchor=anchor,
                allow_enrichment=False,
            ),
        )
        source.read_activity(key)
        self._show_back_buttons()

    def restore_activity_rule_origin(self, source: SystemSheet) -> None:
        """Restore the clicked row as soon as its own sheet has painted it."""
        pending = self._activity_return
        if pending is None or source is not pending[0]:
            return
        _, address, anchor, generation = pending

        def current() -> bool:
            return (
                self._activity_return is pending
                and self.tabs.currentWidget() is source
                and source._document_navigation == generation
                and source.facet() == "todo"
                and source._physical_target()[0] == address
            )

        if not current():
            self._activity_return = None
            return
        if source.guide_address != address:
            return
        view = source.facet_texts["todo"]
        cursor = _named_anchor_cursor(view, anchor)
        if cursor is None:
            return
        document = view.document()
        revision = document.revision()
        view.setFocus(Qt.FocusReason.ShortcutFocusReason)

        def restore() -> bool:
            if not current() or view.document() is not document or document.revision() != revision:
                return False
            view.setTextCursor(cursor)
            view.ensureCursorVisible()
            scroll = source._guide_scroll
            point = view.viewport().mapTo(scroll.widget(), view.cursorRect().center())
            scroll.ensureVisible(point.x(), point.y(), 0, view.fontMetrics().height())
            return True

        restore()

        def finish() -> None:
            if restore() and self._activity_return is pending:
                self._activity_return = None

        QTimer.singleShot(0, view, finish)

    def _location(self) -> navigation.Location:
        """Où tu es : l'écran affiché, sa page, sa ligne choisie ou son système, son défilement."""
        page = self.tabs.currentWidget()
        if page is self.here:
            return navigation.Location("guide")
        if page in self.sheets[1:]:
            sheet = page
            address, name = sheet.followed or (sheet.guide_address, sheet.guide_system_name)
            return navigation.Location(
                "guide",
                "consulted",
                address=address,
                name=name or (sheet.guide_system_name if sheet.guide_address == address else None),
                facet=sheet.facet(),
                allow_enrichment=sheet.guide_allows_enrichment(),
                ground_body=sheet.ground_panel.body if sheet.facet() == "ground" else None,
            )
        if page is self.candidates_page:
            row = self.candidates_table.currentRow()
            chosen = self.visible_rows[row] if 0 <= row < len(self.visible_rows) else {}
            address = chosen.get("system_address")
            return navigation.Location(
                "candidates",
                address=int(address) if address is not None else None,
                name=chosen.get("system_name"),
                scroll=self.candidates_table.verticalScrollBar().value(),
            )
        if page is self.strategy_page:
            return self.strategy_page.location()
        if page is self.squad_page:
            return self.squad_page.location()
        index = self.tabs.indexOf(page)
        return navigation.Location(self.screen_keys[index] if 0 <= index < len(self.screen_keys) else "")

    def go_back(self) -> None:
        """Le retour d'une fiche : l'endroit d'où tu l'as ouverte, tel que tu l'as laissé (écran, page, ligne choisie,
        défilement, facette). Sans endroit noté, la fiche consultée ramène à Ici, ta position."""
        leaving = self._location()
        if not self.history:
            if leaving.page == "consulted":
                self.show_here_followed()
            self._show_back_buttons()
            return
        target = self.history.pop()
        self._navigating = True
        try:
            self._restore(target)
        finally:
            self._navigating = False
        self._show_back_buttons()

    def _restore(self, target: navigation.Location) -> None:
        """Remet la fenêtre à un endroit de l'historique."""
        if target.screen == "guide":
            followed_moved = target.activity_anchor and self.here._physical_target()[0] != target.address
            if (target.page == "consulted" or followed_moved) and target.address is not None:
                self._open_consulted(
                    int(target.address),
                    target.name,
                    target.facet or "todo",
                    allow_enrichment=target.allow_enrichment,
                    ground_body=target.ground_body,
                )
            else:
                self.tabs.setCurrentWidget(self.here)
                if target.activity_anchor:
                    self.here.show_facet("todo")
            if target.activity_anchor:
                source = self.tabs.currentWidget()
                if source in self.sheets and source._physical_target()[0] == target.address:
                    self._activity_return = (
                        source,
                        target.address,
                        target.activity_anchor,
                        source._document_navigation,
                    )
                    self.restore_activity_rule_origin(source)
            return
        if target.screen == "candidates":
            self.tabs.setCurrentWidget(self.candidates_page)
            self._reselect_candidate(target.address, target.scroll)
            return
        if target.screen == "strategy":
            self.tabs.setCurrentWidget(self.strategy_page)
            self.strategy_page.restore(target)
            return
        if target.screen == "squad":
            self.tabs.setCurrentWidget(self.squad_page)
            self.squad_page.restore(target)
            return
        if target.screen in self.screen_keys:
            self.tabs.setCurrentIndex(self.screen_keys.index(target.screen))

    def go_back_key(self) -> None:
        """Return from a system sheet or the glossary; a Strategy subpage keeps its own back action."""
        here = self._location()
        activity_return = (
            self.tabs.currentWidget() is self.here
            and self.here.facet() == "rules"
            and self.history
            and self.history[-1].activity_anchor
        )
        if here.sheet or (here.screen == "rules" and self.history) or activity_return:
            self.go_back()
        elif here.screen == "strategy" and here.page:
            self.strategy_page.back()

    def _escape(self) -> None:
        """Échap dans une fiche : son retour ; ailleurs dans l'écran, rien."""
        if self._location().sheet:
            self.go_back()

    def _show_back_buttons(self) -> None:
        """Le retour de la fiche consultée dit où il mène : le dernier endroit de l'historique ; rien quand elle a été
        ouverte d'Ici même, ou sans endroit noté (« Revenir à ma position » ramène à Ici)."""
        if not hasattr(self, "nav"):
            return  # pendant la construction des écrans
        target = self.history[-1] if self.history else None
        key = target.screen if target is not None else "guide"
        name = present.screen(key)[0] if key in self.screen_keys else key
        active = self.tabs.currentWidget()
        origin = target is not None and not (target.screen == "guide" and not target.page)
        for page in self.sheets[1:]:
            address = page.followed[0] if page.followed is not None else None
            text, tip = navigation.back_text(target, name, current=address)
            show = origin and (page is active or not self.tabs.split_active)
            nav_qt.set_back_text(page.here_origin, text if show else "", tip if show else "")
            page.here_origin.setVisible(show)

    def show_strategy_badge(self, view: Mapping[str, Any] | None = None) -> None:
        """La pastille « Stratégie •N » de la barre de navigation : les systèmes de « À défendre avant le tick » (la
        seule section qui alerte) du dernier tableau de bord, s'il est de ce cycle ; rien à 0, ni avant le premier
        calcul, ni passé le tick (le compte d'un autre cycle ne vaut plus)."""
        if not hasattr(self, "nav"):
            return
        view = view if view is not None else self.strategy_page.view
        cycle = (view or {}).get("cycle") or {}
        if not view or cycle.get("cycle") != cycle_id(self.engine.clock()):
            self.nav.set_badge("strategy", None)
            return
        cards = next((s.get("cards") or [] for s in view.get("sections") or [] if s.get("key") == "defend_now"), [])
        count = len(cards)
        words = i18n.interface().ntr(*STRATEGY_BADGE_TIP, count)
        clock = strategy_qt._clock(view.get("generated_at"), local=True)
        tip = words.format(present.integer_text(count), clock)
        self.nav.set_badge("strategy", len(cards), tip)

    def _on_nav_jump(self, _index: int) -> None:
        """Un écran choisi dans la barre de navigation : un saut, l'historique de retour s'oublie."""
        if self.tabs.currentWidget() is self.rules_page:
            self._pending_glossary = None
            self._rules_navigation_serial += 1
            if self._activity_link is not None:
                self._activity_link = None
                self._render_rules_document()
        self._activity_return = None
        self.history.clear()
        self._show_back_buttons()

    def _jump_to(self, index: int) -> None:
        """Ctrl+1 à Ctrl+9 : l'écran de ce rang dans la barre de navigation, comme un clic sur son bouton."""
        if 0 <= index < self.tabs.count():
            self.nav._clicked(index)

    def refresh_current(self) -> None:
        """F5 : relit l'écran affiché, comme son bouton « Rafraîchir ». Les Destinations relisent leur table ; leur
        classement ne se refait jamais au clavier, seulement par « Recalculer » (un calcul de plusieurs minutes)."""
        page = self.tabs.currentWidget()
        if page in self.sheets:
            page.powerplay_stale()
            page.refresh_guide()
            page.refresh_here(force=True)
        elif page is self.candidates_page:
            if self.destinations_stack.currentWidget() is self.mineral_search_panel:
                self.mineral_search_panel.start()
                return
            if self.destinations_stack.currentWidget() is self.rare_nearby_panel:
                self.rare_nearby_panel.start()
                return
            self._table_quick = None  # relue même si rien n'a changé
            self.refresh_candidates_table()
        elif page is self.strategy_page:
            self.strategy_page.refresh(force=True)
        elif page is self.squad_page:
            self.squad_page.refresh(force=True)  # l'onglet affiché, mérites ou sessions
        elif page is self.activity_page:
            self.refresh_activity()

    def _show_reference(self, info: dict[str, Any] | None = None) -> None:
        """D'où partent les distances : dans la ligne de résumé de « Ce que j'évalue » (`present.profile_summary`),
        l'avertissement en tête quand les coordonnées du départ sont inconnues."""
        try:
            info = info or self.engine.reference_info()
        except Exception:  # noqa: BLE001
            return
        self._show_profile(info)

    def show_here_followed(self) -> None:
        """Le système du bandeau de contexte, « Revenir à ma position » : l'écran Ici, qui suit toujours ta
        position."""
        self.history.clear()
        self.tabs.setCurrentWidget(self.here)
        self._show_back_buttons()

    def open_searched_system(self, text: str | None = None, address: int | None = None) -> None:
        """La recherche du bandeau de contexte : la ligne surlignée de la liste (Entrée, clic), par son adresse, ou,
        liste fermée, ce qui est saisi, ouvre la fiche du système dans l'écran Ici, en système consulté. Ce qui est
        saisi : le nom exact, sans égard à la casse ni aux accents (entre homonymes, celui dont l'état Powerplay est
        connu, puis le dernier vu), sinon le seul système qui corresponde ; un nom arrivé en base depuis la dernière
        lecture de la liste se résout aussi. Plusieurs systèmes : la liste revient. Inconnu : un message en ligne sous
        le champ, sans boîte modale ni renvoi à une commande (G-E-13, DBX-I-01)."""
        bar = self.context_bar
        typed = " ".join(str(bar.search.text() if text is None else text).split())
        if address is not None:
            bar.clear_search()
            # la ligne choisie : ce système-là, pas un homonyme
            self.open_system(int(address), typed or None, facet="todo")
            return
        if not typed:
            return
        found = frame_view.search(bar.index, typed)
        if found.get("address") is not None:
            bar.clear_search()
            self.open_system(int(found["address"]), found["name"], facet="todo")
            return
        resolved = self.engine.resolve(found["name"]) if found["name"] else None
        if resolved is None:
            resolved = self.engine.resolve(typed)
        if resolved is None:
            # plusieurs systèmes correspondent : la liste revient, il reste à y choisir ; aucun : le message en ligne
            if not (found.get("several") and bar.show_suggestions(typed)):
                bar.show_message(found["message"] or tr(frame_view.SEARCH_UNKNOWN).format(typed))
            return
        bar.clear_search()
        self.open_system(int(resolved[0]), resolved[1], facet="todo")

    def focus_search(self) -> None:
        """Ctrl+K, « Chercher un système » : le curseur dans la recherche du bandeau, depuis tout écran."""
        self.context_bar.focus_search()

    # --- cadre commun : bandeau de contexte, bannière, santé ----------------------------------------------------

    def refresh_context(self, names: bool = False) -> None:
        """Relit en base, hors du fil de l'interface, ce que le bandeau de contexte montre (`AppEngine.context`) ;
        `names` : aussi la liste des systèmes connus, pour la complétion de la recherche. Demandé par un lot de
        journaux, une tâche finie, une cible ou un ciblage changé ; l'horloge ne le demande qu'en passant le tick ou
        le jour du jeu (`refresh_frame`)."""
        now = self.engine.clock()
        self._context_asked = (cycle_id(now), self.rules.focus.day(now))
        if self._merits_retry_cycle is not None and self._merits_retry_cycle != cycle_id(now):
            self._cancel_merits_retry()
        received = self._committed_merits
        if (
            received is None
            or received["cycle"] != cycle_id(now)
            or received["revision"] != self.engine.merits_revision
        ):
            self._request_committed_merits()
        self._request_view("context", self.engine.context, self._apply_context)
        if names:
            self._request_view(
                "system_names", lambda: frame_view.SystemIndex(self.engine.system_names()), self._apply_names
            )

    def _request_committed_merits(self) -> None:
        """Keep one independent, coalesced read of the committed personal counter."""
        if self._merits_stopping or self.quitting:
            return
        self._appliers["committed_merits"] = self._apply_committed_merits
        if self.merits_views is not None:
            self.merits_views.request("committed_merits", self.engine.committed_merits)
            return
        try:
            result: Any = self.engine.committed_merits()
        except Exception:  # noqa: BLE001 - keep the last valid count after a local read failure
            log.warning("Committed merits could not be read", exc_info=True)
            return
        self._apply_committed_merits(result)

    def _schedule_merits_retry(self) -> None:
        """Catch up once when gains in the current second become canonically eligible."""
        if self._merits_stopping or self.quitting:
            return
        now = self.engine.clock()
        boundary = now.replace(microsecond=0) + timedelta(seconds=1)
        self._merits_retry_after = boundary
        if not self._merits_retry.isActive():
            self._arm_merits_retry(boundary, now)

    def _arm_merits_retry(self, boundary: datetime, now: datetime) -> None:
        self._merits_retry_armed_for = boundary
        self._merits_retry_cycle = cycle_id(now)
        self._merits_retry.start(max(1, int((boundary - now).total_seconds() * 1000) + 1))

    def _cancel_merits_retry(self) -> None:
        self._merits_retry.stop()
        self._merits_retry_armed_for = self._merits_retry_after = None
        self._merits_retry_cycle = None

    def _retry_committed_merits(self) -> None:
        armed, latest = self._merits_retry_armed_for, self._merits_retry_after
        self._cancel_merits_retry()
        now = self.engine.clock()
        if self._merits_stopping or self.quitting or armed is None or now < armed:
            return  # A frozen or reversed business clock never causes a polling loop.
        self._request_committed_merits()
        self.pending.add("here_merits")
        if not self.coalesce.isActive():
            self.coalesce.start(400)
        if latest is not None and latest > now:
            # Only another COMMIT can ask for a later boundary; the active timer was not restarted.
            self._merits_retry_after = latest
            self._arm_merits_retry(latest, now)

    @staticmethod
    def _merit_counter_stamp(data: Any) -> tuple[int, datetime] | None:
        if not isinstance(data, dict):
            return None
        revision = data.get("revision", data.get("merits_revision"))
        at = data.get("merits_at", data.get("at"))
        if type(revision) is not int or revision < 0 or not isinstance(at, str):
            return None
        try:
            return revision, parse_timestamp(at)
        except ValueError:
            return None

    def _apply_committed_merits(self, data: Any) -> None:
        """Admit only the latest revision and cycle, including legitimate corrections."""
        stamp = self._merit_counter_stamp(data)
        previous = self._merit_counter_stamp(self._committed_merits)
        now = self.engine.clock()
        if (
            self._merits_stopping
            or self.quitting
            or not isinstance(data, dict)
            or stamp is None
            or stamp[0] != self.engine.merits_revision
            or stamp[1] > now
            or previous is not None
            and stamp < previous
            or type(data.get("cycle")) is not int
            or data["cycle"] != cycle_id(now)
            or type(data.get("merits")) is not int
            or data["merits"] < 0
        ):
            return
        self._committed_merits = dict(data)
        self._show_context()

    def _apply_context(self, data: Any) -> None:
        if not isinstance(data, dict):
            return  # lecture impossible : le bandeau garde ce qu'il disait
        stamp = self._merit_counter_stamp(data)
        previous_stamp = self._merit_counter_stamp(self._context)
        if stamp is not None and (
            stamp[0] != self.engine.merits_revision or previous_stamp is not None and stamp < previous_stamp
        ):
            previous = self._context or {}
            data = {
                **data,
                "cycle": previous.get("cycle"),
                "merits": previous.get("merits"),
                "merits_revision": previous.get("merits_revision"),
                "merits_at": previous.get("merits_at", previous.get("at")),
            }
        previous = self._context or {}
        owner_changed = previous.get("tracking_owner") != data.get("tracking_owner")
        if owner_changed:
            self._outing_pending_owner = None
            self._outing_message = ""
        if data.get("outing_revision") != self.engine.outing_revision:
            data = {**data, "active_outing": None if owner_changed else previous.get("active_outing")}
        self._context = data
        system = data.get("system") or {}
        if (
            owner_changed
            or previous.get("active_outing") != data.get("active_outing")
            or data.get("active_outing")
            and system.get("address") != (previous.get("system") or {}).get("address")
        ):
            self._show_outing_state()
        if getattr(self, "_onboarding_power", False) and self.engine.power:
            self._onboarding_power = False
            self.here.welcome_power.hide()
        if getattr(self.strategy_page, "_instruction_owner", None) != data.get("tracking_owner"):
            self.strategy_page.instruction_label.hide()
            self.strategy_page.instruction_end.hide()
            if tab_workspace.exposed(self.tabs, self.strategy_page):
                self.strategy_page.refresh_instruction()
        # le système où tu viens d'arriver se cherche sans relire la liste
        self.context_bar.index.add(system.get("name"), system.get("address"), system.get("state"), system.get("owner"))
        self._show_context()
        self.pins.show_position(system.get("address"))  # le point « tu y es » d'une pastille (D221)
        for each in self.sheets:
            each._show_consulted()  # « tu es à … » de la bande de la fiche consultée

    def _apply_names(self, index: Any) -> None:
        if isinstance(index, frame_view.SystemIndex):
            system = (self._context or {}).get("system") or {}
            index.add(system.get("name"), system.get("address"), system.get("state"), system.get("owner"))
            self.context_bar.set_index(index)

    def _show_context(self) -> None:
        """Les textes du bandeau, de ce qui est déjà lu et de l'horloge : aucune lecture de la base."""
        now = self.engine.clock()
        context = self._context
        received = self._committed_merits
        stamp = self._merit_counter_stamp(received)
        if received is not None and received["cycle"] == cycle_id(now) and stamp is not None and stamp[1] <= now:
            previous = self._merit_counter_stamp(context)
            if previous is None or previous <= stamp:
                context = {**(context or {}), "cycle": received["cycle"], "merits": received["merits"]}
        if context is not None and context.get("focus_day") != self.rules.focus.day(now):
            # le jour du jeu a changé : la cible Powerplay d'hier ne vaut plus, en attendant la relecture
            system = context.get("system")
            if isinstance(system, dict) and system.get("focused"):
                context = {**context, "system": {**system, "focused": False}}
        period = self.squad_page.period() if hasattr(self, "squad_page") else "tick"
        other = tr(contribution.PERIODS[period]) if period != "tick" and period in contribution.PERIODS else None
        self.context_bar.power = self.engine.power  # les homonymes de la recherche se disent par rapport à elle
        self.context_bar.show_context(
            frame_view.context_view(context, now, power=self.engine.power, recap_period=other)
        )

    def _show_health(self) -> None:
        """La santé et la bannière, de ce que le moteur tient en mémoire (`AppEngine.health`)."""
        owner = self.engine
        context = self._data_locations_current_context()
        collection_stamp = self._capture_collection_health()
        health = owner.health()
        self.health.show_health(frame_view.health_view(health, self.engine.clock()))
        self._receive_collection_health(health, collection_stamp)
        self.banner.show_banners(
            frame_view.banners(
                health,
                job_targets=True,
                journal_choice_allowed=getattr(self, "_journal_choice_allowed", None) is not False,
            ),
            job_routes=self._collection_job_routes(collection_stamp),
        )
        self._receive_data_locations_health(health, owner=owner, context=context)

    @_observe_ui_work("frame")
    def refresh_frame(self) -> None:
        """À l'horloge : le tick, les âges et la santé se redisent de ce qui est en mémoire, sans lire la base. Le
        bandeau n'est relu en base que la première fois, puis quand l'horloge passe le tick ou le jour du jeu (tes
        mérites du cycle repartent de zéro, la cible Powerplay de ta puissance change) : une fois par limite."""
        started = time.perf_counter()
        owner = self.engine
        clock = owner.clock
        age_cadence = self._capture_rules_age_cadence(owner, clock)
        now = clock()
        self._receive_rules_age_cadence(age_cadence, now)
        key = (cycle_id(now), self.rules.focus.day(now))
        if self._context_asked != key:
            self.refresh_context(names=self._context_asked is None)
        self._show_context()
        self._show_health()
        self.show_strategy_badge()  # passé le tick, le compte du cycle fini s'efface
        self.frame_refresh_ms = (time.perf_counter() - started) * 1000.0

    def show_tick_page(self) -> None:
        """Le tick du bandeau : la page du tick de l'écran Stratégie (ce qui changerait jeudi au rythme actuel)."""
        self.tabs.setCurrentWidget(self.strategy_page)
        self.strategy_page.open_table("tick")

    def show_recap(self, tab: str = "merits") -> None:
        """Les mérites du bandeau, la tuile « Bilan » de Stratégie : l'écran Bilan, sur ses mérites (ou `tab`), qui
        garde sa période (décision 7)."""
        self.squad_page.show_tab(tab)
        self.tabs.setCurrentWidget(self.squad_page)

    def show_targeting(self) -> None:
        """« Cibler un système » (un escadron sans cible, décision 15) : Stratégie › Maintenant et son dialogue
        « + Cible… », le curseur dans son champ."""
        self.tabs.setCurrentWidget(self.strategy_page)
        self.strategy_page.show_dashboard()
        self.strategy_page.open_add_target()

    def show_collection(self) -> None:
        """La santé de la barre d'état, une bannière d'erreur : l'écran Collecte."""
        self.tabs.setCurrentWidget(self.activity_page)
        self.refresh_activity()

    def on_banner_action(self, action: str) -> None:
        """Le bouton d'une bannière : le réglage ou l'écran qui remédie à l'avertissement."""
        if action == frame_view.ACTION_JOURNAL:
            self.show_journal_setting()
        elif action == frame_view.ACTION_UPDATE:
            self.show_settings("application", "update")
        elif action == frame_view.ACTION_COLLECT:
            self.show_collection()

    # --- candidats ---------------------------------------------------------------------------------------

    def _sync_activity_widgets(self) -> None:
        """Minage non pratiqué : les colonnes qui ne servent qu'au minage se cachent, et les filtres qui ne parlent que
        de ce qui se vend se masquent champ par champ (`present.shown_fields` : tout le groupe Site ; marchandise, prix
        et demande de Vente ; pad ; vulnérabilité au minage), avec la mention « filtres de minage masqués (minage non
        pratiqué) ». Ils gardent leur valeur sans filtrer (`present.effective_filter`) et reviennent tels qu'ils
        étaient avec le minage : les laisser filtrer viderait la table sur des colonnes que plus aucun score n'alimente
        (relevé par l'utilisateur le 22/09/2026). L'âge des prix et l'état BGS filtrent toujours : ils restent à
        l'écran, groupe Vente compris. Les méthodes et la soute sont dans l'éditeur de « Ce que j'évalue », qui les
        grise de lui-même."""
        mining = self._mining()
        # les colonnes de vente (marchandise, prix, demande, station, site, hotspots, BGS, mérites/t)
        # laisseraient croire qu'elles comptent : sans minage coché, elles disparaissent (22/09/2026) ; ce masquage
        # s'ajoute à ton choix de colonnes, qui reste
        self._show_candidate_columns()
        if not mining and any(key in present.MINING_COLUMNS for key, _order in self.sort_spec):
            self.sort_spec = present.DEFAULT_SORT  # trier sur une colonne cachée n'aurait pas de sens
            self._persist("candidates_sort", present.encode_sort(self.sort_spec))
            if self.isVisible():  # à la construction, la table se remplira de toute façon juste après
                self.refresh_candidates_table()
        for key, names in present.ADVANCED_GROUPS:
            group = self.filter_groups[key]
            shown = set(present.shown_fields(key, mining=mining))
            for name in names:
                group.set_field_visible(self._filter_fields[name], name in shown)
            group.setVisible(group.shown_count() > 0)
        self.mining_note.setVisible(not mining)
        self._pad_pair.setVisible(mining)
        self._show_active()

    def _show_filter_terms(self) -> None:
        """Les infobulles des filtres qui nomment des termes du jeu (SSP, BFP, porte-vaisseaux de forteresse), dans les
        termes affichés : posées à la création, récrites quand les termes changent."""
        undermining = terms.term("effect", "undermining")
        if hasattr(self, "mining_activities_button"):  # construit après les filtres : posée aussi à sa création
            self._show_mining_note_terms()
        scope = tr(
            "Hors {0} (système de ta puissance ou inoccupé), la ligne est conservée : la pénalité y est sans objet."
        ).format(undermining)
        self.activity_filter.setToolTip(
            tr("Effet Powerplay de ton action : {0}").format(
                ", ".join(terms.term("effect", key) for key in ("undermining", "reinforcement", "acquisition"))
            )
        )
        self.ssp_filter.setToolTip(
            tr("Niveau maximal de SSP relevé ; non relevé = conservé.")
            + " "
            + scope
            + "\n"
            + present.ssp_definition(self.rules)
        )
        self.bfp_filter.setToolTip(
            tr("Niveau maximal de BFP relevé ; non relevé = conservé.")
            + " "
            + scope
            + "\n"
            + present.bfp_definition(self.rules)
        )
        carrier = terms.term("item", "stronghold_carrier")
        other = terms.tip("item", "stronghold_carrier")
        self.carrier_filter.setToolTip(
            tr("{0} : absent (vérifié), sans objet (hors {1}), inconnu, présent, ou non présent").format(
                carrier, terms.term("pp_state", "Stronghold")
            )
            + (f"\n{other}" if other else "")
        )

    def _show_mining_note_terms(self) -> None:
        """L'infobulle de « Modifier mes activités » (note des filtres du minage masqués) : elle nomme la case du
        minage telle que l'encart l'écrit, dans les termes affichés."""
        self.mining_activities_button.setToolTip(
            tr("« Ce que j'évalue » : coche « {0} » pour retrouver ces filtres tels qu'ils étaient").format(
                present.activity_box_label(MINING_ACTIVITY)
            )
        )

    def copy_selected_candidate(self) -> None:
        if not self._local_action_ready():
            return
        row = self.candidates_table.currentRow()
        if 0 <= row < len(self.visible_rows):
            self._copy_name(self.visible_rows[row].get("system_name"))
        else:
            self.statusBar().showMessage(tr("sélectionne d'abord une ligne"), 4000)

    def _copy_name(self, name: str | None) -> None:
        if not name:
            self.statusBar().showMessage(tr("aucun système à copier"), 4000)
            return
        QApplication.clipboard().setText(name)
        self.statusBar().showMessage(tr("« {0} » copié dans le presse-papiers").format(name), 4000)

    def _invalidate_first_paint(self) -> None:
        """Revoke an opening/context token without acknowledging a normal read."""
        self._first_paint_token = getattr(self, "_first_paint_token", 0) + 1
        self._page_first_paint_inflight = None

    def _pagination_context(self, spec: Any, sort: Any, limit: int, reference: Any, local: Any, epoch: Any) -> None:
        """Hold age filters at the first page's instant until this query or its source changes."""
        query = (
            json.dumps(spec.as_dict(), ensure_ascii=False, sort_keys=True),
            present.encode_sort(sort),
            limit,
            reference,
            local,
            epoch,
            frozenset(getattr(self.engine, "activities", ())),
        )
        old = getattr(self, "_page_query_context", None)
        now = self.engine.clock()
        previous_time = getattr(self, "_page_filter_time", None)
        expired = (
            spec.max_age_hours is not None
            and previous_time is not None
            and getattr(self, "_page_pending_previous", None) is None
            and getattr(self, "_page_table_inflight", None) is None
            and getattr(self, "_page_first_paint_inflight", None) is None
            and (now < previous_time or now - previous_time >= PAGE_AGE_FILTER_REFRESH)
        )
        if old != query:
            if old is not None:
                fields = ("filter", "sort", "limit", "reference", "local", "epoch", "activities")
                changed = (
                    ",".join(name for name, before, after in zip(fields, old, query, strict=True) if before != after)
                    if isinstance(old, tuple) and len(old) == len(query)
                    else "unknown"
                )
                ranking_diagnostics.info("display_context_changed fields=%s", changed)
                keep_previous = (
                    changed == "epoch"
                    and local is None
                    and getattr(self, "_page_pending_previous", None) is None
                    and bool(getattr(self, "visible_rows", None))
                )
                if keep_previous:
                    if not getattr(self, "_page_context_pending", False):
                        self._page_context_original_page = self.page_index
                    self._page_context_pending = True
                    self._page_run_identity = None
                    self.table_signature = None
                    self._table_quick = None
                    self.candidates_table.setEnabled(False)
                    self.detail_panel.setEnabled(False)
                    self.previous_page_button.setEnabled(False)
                    self.next_page_button.setEnabled(False)
                    self.rows_label.setText(
                        tr("Actualisation de la page {0} · résultat précédent affiché").format(
                            present.integer_text(self._page_context_original_page + 1)
                        )
                    )
                    ranking_diagnostics.info("display_retained reason=epoch rows=%d", len(self.visible_rows))
                else:
                    self.page_index = 0
                    self._page_run_identity = None
                    self._clear_candidate_page()
            self._page_query_context = query
            self._page_filter_time = now
        elif expired:
            # Keep this page and identify the previous result while its age filter is renewed.
            if getattr(self, "visible_rows", None) and not getattr(self, "_page_context_pending", False):
                self._page_pending_previous = self.page_index
                self.candidates_table.setEnabled(False)
                self.detail_panel.setEnabled(False)
                self.previous_page_button.setEnabled(False)
                self.next_page_button.setEnabled(False)
                self.rows_label.setText(
                    tr("Actualisation de la page {0} · résultat précédent affiché").format(
                        present.integer_text(self.page_index + 1)
                    )
                )
            self._page_filter_time = now

    def _request_first_paint(self) -> None:
        """Read one previous page without waiting for choices or the general worker."""
        if (
            self._local_stopping
            or self.quitting
            or self.engine.stop_event.is_set()
            or self._local_mode
            or self._local_running
            or not tab_workspace.exposed(self.tabs, self.candidates_page)
            or self._global_admission is not None
            or self._table_error
        ):
            return
        spec = self._current_filter()
        sort, limit = tuple(self.sort_spec), self.row_limit
        columns = destinations_view.shown_columns(self.candidate_columns, mining=self._mining())
        prose = self.engine.ranking_prose()
        encoded = json.dumps(spec.as_dict(), ensure_ascii=False, sort_keys=True)
        reference = self.engine.reference_system
        selection = getattr(self, "_market_selection_stamp", None)
        role = self.engine.role_context_stamp()
        epoch = self.engine.ranking_epoch()
        self._pagination_context(spec, sort, limit, reference, None, epoch)
        offset = getattr(self, "page_index", 0) * limit
        filter_at = self._page_filter_time
        settings = self.engine.settings
        departure_revision = self.engine.live._departure_revision
        context = (
            encoded,
            sort,
            limit,
            columns,
            prose.key,
            reference,
            departure_revision,
            selection,
            role,
            epoch,
            id(settings),
            settings.db_path,
            offset,
            filter_at,
        )
        if context != self._first_paint_context:
            self._invalidate_first_paint()
            self._first_paint_context = context
        if self._first_paint_attempted == self._first_paint_token:
            return
        self._first_paint_attempted = self._first_paint_token
        self._table_request_seq = getattr(self, "_table_request_seq", 0) + 1
        capture = _TablePrelude(
            spec=spec,
            sort=sort,
            limit=limit,
            columns=columns,
            prose=prose,
            receipt=self._table_request_seq,
            encoded_filter=encoded,
            reference=reference,
            departure_revision=departure_revision,
            selection_stamp=selection,
            role_stamp=role,
            ranking_epoch=epoch,
            settings=settings,
            database=settings.db_path,
            opening_token=self._first_paint_token,
            normal_admissions=self._table_normal_admissions,
            offset=offset,
            filter_at=filter_at,
        )

        def compute() -> dict[str, Any]:
            try:
                return self._compute_table(
                    capture.spec,
                    capture.sort,
                    capture.limit,
                    False,
                    capture.columns,
                    prose=capture.prose,
                    receipt=capture.receipt,
                    role_stamp=capture.role_stamp,
                    prelude=capture,
                    offset=capture.offset,
                    filter_at=capture.filter_at,
                )
            except Exception:  # noqa: BLE001 - retire this exact optional opening read
                log.exception("destination first-paint read failed")
                return {
                    "prelude": capture,
                    "request_receipt": capture.receipt,
                    "offset": capture.offset,
                    "filter_at": capture.filter_at,
                }

        self._page_first_paint_inflight = capture.receipt
        self._request_view("table_first_paint", compute, self._apply_table)

    def _retire_ranking_choices(self) -> None:
        """A different exposure owns its own menus, including a return to the same page."""
        if self._ranking_choices_pending is not None:
            self._ranking_choices_pending.set()
            self._ranking_choices_pending = None
            self._ranking_choices_due = True
            if self.filter_views is not None:
                self.filter_views.discard("choices")

    def refresh_candidates(self) -> None:
        """Nouvelle table : relit les valeurs des listes de filtres (hors de l'interface), puis la page affichée."""
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        if "candidates" in self.pending:
            self.pending.discard("candidates")
            self._ranking_choices_due = True
        if self._local_mode:
            self._ranking_choices_due = False
            request = self._local_request
            if request is None or not self.engine._local_ranking.is_request_current(request):
                self._return_to_global()
                return
            # Choices belong to this immutable completed result and were received
            # together with it. Source notifications cannot change them.
            self.refresh_candidates_table()
            return
        exposed = self._ranking_page_exposed()
        if exposed and self._global_admission is not None:
            # Retire actions from a different publication as soon as the player returns.
            self._pagination_context(
                self._current_filter(),
                self.sort_spec,
                self.row_limit,
                self.engine.departure()[0],
                None,
                self.engine.ranking_epoch(),
            )
        if self._ranking_choices_pending:
            return
        self._request_first_paint()
        self._ranking_choices_due = False
        self._ranking_choices_pending = owner = threading.Event()

        def compute() -> tuple[threading.Event, Any]:
            try:
                with optional_ranking_read(timeout=0.2, cancelled=owner):
                    choices = self.engine.candidate_choices()
            except RankingReadBusy as exc:
                navigation_trace.refused("writer_busy")
                return owner, exc
            except navigation_trace.ReadCancelled as exc:
                navigation_trace.refused("screen_left")
                return owner, exc
            except Exception as exc:  # noqa: BLE001 - every outcome belongs to its original visit
                return owner, exc
            return owner, choices

        def received(reply: tuple[threading.Event, Any]) -> None:
            if not isinstance(reply, tuple) or len(reply) != 2 or reply[0] is not self._ranking_choices_pending:
                return
            self._ranking_choices_pending = None
            choices = reply[1]
            if isinstance(choices, (RankingReadBusy, navigation_trace.ReadCancelled)) or (
                exposed and not self._ranking_page_exposed()
            ):
                self._ranking_choices_due = True
                return
            if self._ranking_choices_due and self._ranking_page_exposed():
                self.refresh_candidates()
                return
            self._apply_choices(choices)

        self._request_view("choices", compute, received)

    def _apply_choices(self, choices: Any) -> None:
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        if self._local_mode:
            return
        if isinstance(choices, Exception):
            self._invalidate_first_paint()
            self._first_paint_attempted = self._first_paint_token
            self._table_error = str(choices)  # la pastille de « Ce que j'évalue » le dit
            self._show_freshness()
            self.refresh_candidates_table(force=True, historical_reason=("choices", _table_read_reason(choices)))
            return
        dated_owner = choices.get("ranking_dated_owner")
        if choices.get("_ranking_state") == "dated":
            if dated_owner is None or not present.valid_snapshot_time(choices.get("_ranking_snapshot_at")):
                return
            admitted = self.engine.ranking_dated_owner_matches(dated_owner)
        elif dated_owner is not None:
            return
        else:
            admitted = self.engine.ranking_epoch_matches(choices.get("_ranking_epoch"))
        if not admitted:
            self.pending.add("candidates")
            if not self.coalesce.isActive():
                self.coalesce.start(400)
            return
        self._repopulate_filters(choices)
        self.refresh_candidates_table(force=True)

    def refresh_candidates_table(
        self,
        force: bool = False,
        *,
        historical_reason: tuple[str, str] | None = None,
        navigation_only: bool = False,
    ) -> None:
        """Relit la page depuis la base (filtres, tri et limite en SQL) et ne redessine que si elle a changé.

        La relecture passe par le fil des vues : 0,1 à 0,8 s selon tes filtres sur une base réelle (distances
        recalculées depuis ton départ). Le rafraîchissement périodique ne relit rien tant que la table, les filtres,
        le tri, la limite et le lieu de départ n'ont pas bougé. Filtre, tri et limite sont lus ici, dans le fil de
        l'interface, et voyagent avec la page : une page ne s'affiche qu'avec ce qui l'a produite."""
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        if self.isVisible() and not self.isMinimized():
            self._resume_destinations = False
        if self._local_mode and (
            self._local_request is None or not self.engine._local_ranking.is_request_current(self._local_request)
        ):
            self._leave_changed_local_ranking(tr("Le contexte a changé. Calcule à nouveau pour ce rayon."))
            return
        spec = self._current_filter()
        sort = self.sort_spec
        limit = self.row_limit
        self._table_force = self._table_force or force
        forced = self._table_force
        columns = destinations_view.shown_columns(self.candidate_columns, mining=self._mining())
        prose = self.engine.ranking_prose()
        self._table_request_seq = getattr(self, "_table_request_seq", 0) + 1
        receipt = self._table_request_seq
        stamp = getattr(self, "_market_selection_stamp", None)
        departure_revision = self.engine.live.departure_revision()
        reference, departure_mode = self.engine.departure()
        role_stamp = self.engine.role_context_stamp()
        ranking_epoch = self.engine.ranking_epoch()
        local_request = self._local_request if self._local_mode else None
        self._pagination_context(spec, sort, limit, reference, local_request, ranking_epoch)
        offset = getattr(self, "page_index", 0) * limit
        filter_at = self._page_filter_time
        filter_data = spec.as_dict()
        active_filters = [
            name
            for name in present.CandidateFilter.__dataclass_fields__
            if (value := filter_data.get(name)) is not None and value is not False and value != ""
        ]
        ranking_diagnostics.info(
            "display_request receipt=%d filters=%s offset=%d forced=%s local=%s",
            receipt,
            ",".join(active_filters) or "none",
            offset,
            bool(forced),
            local_request is not None,
        )
        encoded_filter = json.dumps(filter_data, ensure_ascii=False, sort_keys=True)
        periodic_generation = getattr(self, "_periodic_candidates_generation", 0)

        def compute() -> dict[str, Any]:
            try:
                return self._compute_table(
                    spec,
                    sort,
                    limit,
                    forced,
                    columns,
                    prose=prose,
                    receipt=receipt,
                    role_stamp=role_stamp,
                    local_request=local_request,
                    historical_reason=historical_reason,
                    offset=offset,
                    navigation_only=navigation_only,
                    filter_at=filter_at,
                )
            except Exception as exc:  # noqa: BLE001 - preserve the actual owner of an asynchronous read failure
                reason = ("table", _table_read_reason(exc))
                if local_request is None and historical_reason is None:
                    try:
                        return self._compute_table(
                            spec,
                            sort,
                            limit,
                            forced,
                            columns,
                            prose=prose,
                            receipt=receipt,
                            role_stamp=role_stamp,
                            historical_reason=reason,
                            offset=offset,
                            navigation_only=navigation_only,
                            filter_at=filter_at,
                        )
                    except Exception:  # noqa: BLE001 - a failed historical read stays unavailable
                        pass
                return {
                    "read_failure": {"stage": reason[0], "reason": reason[1], "fallback": "failed"},
                    "error": str(exc) if local_request is None else "local_read_failed",
                    "columns": columns,
                    "prose_context": prose,
                    "request_receipt": receipt,
                    "market_selection_stamp": stamp,
                    "ship_role_context_stamp": role_stamp,
                    "ranking_epoch": ranking_epoch,
                    "encoded_filter": encoded_filter,
                    "sort": sort,
                    "limit": limit,
                    "reference": reference,
                    "local_request": local_request,
                    "offset": offset,
                    "navigation_only": navigation_only,
                    "filter_at": filter_at,
                }

        def guarded_compute() -> dict[str, Any]:
            try:
                result = compute()
                result["periodic_generation"] = periodic_generation
                result["departure_revision_at_request"] = departure_revision
                result["departure_mode_at_request"] = departure_mode
                return result
            except Exception:  # noqa: BLE001 - retain this request's identity even if its error path fails
                log.exception("destination page failed outside its normal error handler")
                return {
                    "read_failure": {"stage": "table", "reason": "unexpected", "fallback": "failed"},
                    "error": tr("Lecture impossible"),
                    "columns": columns,
                    "prose_context": prose,
                    "request_receipt": receipt,
                    "market_selection_stamp": stamp,
                    "ship_role_context_stamp": role_stamp,
                    "ranking_epoch": ranking_epoch,
                    "encoded_filter": encoded_filter,
                    "sort": sort,
                    "limit": limit,
                    "reference": reference,
                    "local_request": local_request,
                    "offset": offset,
                    "filter_at": filter_at,
                    "navigation_only": navigation_only,
                    "departure_revision_at_request": departure_revision,
                    "departure_mode_at_request": departure_mode,
                }

        self._page_table_inflight = receipt
        self._request_view("table", guarded_compute, self._apply_table)

    def _compute_table(
        self,
        spec: Any,
        sort: Any,
        limit: int,
        forced: bool,
        columns: frozenset[str] | None = None,
        *,
        prose: rank_prose.RankProseContext | None = None,
        receipt: int = 0,
        role_stamp: tuple[Any, ...] | None = None,
        local_request: Any = None,
        historical_reason: tuple[str, str] | None = None,
        prelude: _TablePrelude | None = None,
        offset: int = 0,
        navigation_only: bool = False,
        filter_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Page de candidats et tout ce que le tableau en affiche, calculés sans toucher aux widgets."""
        encoded_filter = (
            prelude.encoded_filter if prelude else json.dumps(spec.as_dict(), ensure_ascii=False, sort_keys=True)
        )
        context = prose or rank_prose.RankProseContext(i18n.interface(), terms.current())
        reference = prelude.reference if prelude else self.engine.reference_system
        selection_stamp = (
            prelude.selection_stamp
            if prelude
            else self.engine.market_selection_stamp()
            if historical_reason is None
            else getattr(self, "_market_selection_stamp", None)
        )
        role_stamp = (
            prelude.role_stamp
            if prelude
            else role_stamp
            if role_stamp is not None
            else self.engine.role_context_stamp()
        )
        ranking_epoch = prelude.ranking_epoch if prelude else self.engine.ranking_epoch()
        columns = columns if columns is not None else frozenset(present.COLUMN_KEYS)
        quick = (
            None,  # Global admission is performed once below, not again for a quick key.
            encoded_filter,
            present.encode_sort(sort),
            limit,
            reference,
            selection_stamp,
            columns,
            context.key,
            role_stamp,
            ranking_epoch if local_request is None else None,
            local_request,
            offset,
            filter_at,
        )
        payload: dict[str, Any] = {
            "sort": sort,
            "limit": limit,
            "encoded_filter": encoded_filter,
            "reference": reference,
            "quick": quick,
            "forced": forced,
            "columns": columns,
            "prose_context": context,
            "request_receipt": receipt,
            "market_selection_stamp": selection_stamp,
            "ship_role_context_stamp": role_stamp,
            "ranking_epoch": ranking_epoch,
            "local_request": local_request,
            "offset": offset,
            "navigation_only": navigation_only,
            "filter_at": filter_at,
        }
        if prelude is not None:
            payload["prelude"] = prelude
        ranking_busy = False
        if local_request is not None and quick == self._table_quick and not forced and spec.max_age_hours is None:
            payload["local_source_state"] = self.engine._local_ranking.requalify(local_request)
            payload["moment"] = self.engine.clock()
            payload["unchanged"] = True
            return payload
        if local_request is not None:
            page = self.engine._local_ranking.page(local_request, spec, sort, limit, offset=offset, filter_at=filter_at)
            page["ranking_state"] = "local_" + page["local_source_state"]
            page["ranking_snapshot_at"] = (page.get("run") or {}).get("generated_at")
        else:
            if historical_reason is None and prelude is None:
                try:
                    # A short filter or admission read can finish before we switch to saved values.
                    with optional_ranking_read(timeout=0.2):
                        page = (
                            self.engine.candidates_page(
                                spec, sort, limit, prose=context, offset=offset, filter_at=filter_at
                            )
                            if prose is not None
                            else self.engine.candidates_page(spec, sort, limit, offset=offset, filter_at=filter_at)
                        )
                except RankingReadBusy:
                    ranking_busy = True
                    payload["ranking_busy"] = True
                else:
                    if page.get("ranking_state") == "unavailable" and page.get("ranking_head_presence") != "absent":
                        historical_reason = ("admission", _table_read_reason(page.get("ranking_reason", "unqualified")))
            if historical_reason is not None or prelude is not None or ranking_busy:
                try:
                    page = self.engine.historical_candidates_page(
                        spec, sort, limit, prose=context, offset=offset, filter_at=filter_at
                    )
                except Exception as exc:  # noqa: BLE001 - one historical attempt owns its failure
                    if prelude is not None:
                        return payload
                    stage, reason = historical_reason or ("table", _table_read_reason(exc))
                    payload.update(
                        error=str(exc),
                        read_failure={
                            "stage": stage,
                            "reason": reason,
                            "fallback": "failed",
                        },
                    )
                    return payload
                if historical_reason is not None:
                    payload["read_failure"] = {
                        "stage": historical_reason[0],
                        "reason": historical_reason[1],
                        "fallback": "received" if page.get("ranking_state") == "historical" else "refused",
                    }
                elif ranking_busy and page.get("ranking_reason") == "read_failed":
                    payload["read_failure"] = {"stage": "table", "reason": "read_error", "fallback": "failed"}
                    payload["error"] = tr("Lecture impossible")
                    return payload
        if page.get("ranking_state") in ("current", "dated", "historical"):
            if not present.valid_snapshot_time(page.get("ranking_snapshot_at")):
                page = {
                    **page,
                    "ranking_state": "unavailable",
                    "ranking_dated_owner": None,
                    "run": None,
                    "rows": [],
                    "filtered": 0,
                    "total": 0,
                }
        if page.get("ranking_state") == "dated":
            payload["ranking_dated_owner"] = page.get("ranking_dated_owner")
        moment = self.engine.clock()
        rows = list(page.get("rows") or [])
        if historical_reason is not None or prelude is not None or ranking_busy:
            payload.update(
                page=page,
                rows=rows,
                moment=moment,
                projection_pending=True,
                historical_projection=True,
                reference_info=None,
                known_systems=None,
            )
            return payload
        if prose is not None:
            # Only the UI receiver owns global interface and game-term helpers.
            payload.update(
                page=page,
                rows=rows,
                moment=moment,
                projection_pending=True,
                reference_info=self.engine.reference_info(),
                known_systems=None if rows else self.engine.known_systems(),
            )
        else:
            payload.update(
                page=page,
                rows=rows,
                cells=[
                    present.candidate_row(
                        r, moment, visible_columns=columns, lang=context.lang, terms_code=context.terms_code
                    )
                    for r in rows
                ],
                tooltips=[
                    present.candidate_tooltips(r, self.rules, moment, lang=context.lang, terms_code=context.terms_code)
                    for r in rows
                ],
                reference_info=self.engine.reference_info(),
                # une table vide : ce qu'Emerit connaît, pour dire « base presque vide » plutôt qu'« aucun résultat »
                known_systems=None if rows else self.engine.known_systems(),
            )
        return payload

    def _record_table_read_outcome(self, payload: Mapping[str, Any]) -> None:
        """Log each allowed outcome once until a current or dated result is received."""
        page = payload.get("page") or {}
        seen = getattr(self, "_ranking_read_diagnostics", set())
        failure = payload.get("read_failure")
        if failure:
            stage = failure.get("stage")
            stage = stage if stage in ("choices", "table", "admission") else "table"
            reason = _table_read_reason(failure.get("reason"))
            fallback = failure.get("fallback")
            fallback = fallback if fallback in ("received", "refused", "failed") else "failed"
            key = stage, reason, fallback
            if key not in seen:
                seen.add(key)
                log.warning("Destinations read failed: stage=%s reason=%s historical=%s", *key)
            self._ranking_read_diagnostics = seen
        elif page.get("ranking_state") in ("current", "dated") and seen:
            log.info("Destinations read recovered: state=%s", page["ranking_state"])
            self._ranking_read_diagnostics = set()

    def _apply_table(self, payload: Any) -> None:
        if self._local_stopping or self.quitting or self.engine.stop_event.is_set():
            return
        if isinstance(payload, Exception):
            # A bare exception carries no query identity and cannot safely own this page.
            return
        receipt = payload.get("request_receipt")
        if payload.get("prelude") is not None:
            if receipt == getattr(self, "_page_first_paint_inflight", None):
                self._page_first_paint_inflight = None
        elif receipt == getattr(self, "_page_table_inflight", None):
            self._page_table_inflight = None
            if getattr(self, "_periodic_candidates_followup", False):
                self._periodic_candidates_followup = False
                if self._periodic_ranking_visible():
                    self.pending.add("candidates")
                    if not self.coalesce.isActive():
                        self.coalesce.start(400)
        if payload.get("offset", 0) != getattr(self, "page_index", 0) * self.row_limit or payload.get(
            "filter_at"
        ) != getattr(self, "_page_filter_time", None):
            ranking_diagnostics.info("display_reply_rejected reason=page_or_age_changed")
            return
        prelude = payload.get("prelude")
        if prelude is not None and (
            prelude.opening_token != self._first_paint_token
            or prelude.normal_admissions != self._table_normal_admissions
            or self._local_running
            or not tab_workspace.exposed(self.tabs, self.candidates_page)
            or self.engine.settings is not prelude.settings
            or self.engine.settings.db_path != prelude.database
            or self.engine.live._departure_revision != prelude.departure_revision
            or (payload.get("page") or {}).get("ranking_state") != "historical"
        ):
            return
        local_request = payload.get("local_request")
        if self._local_mode != (local_request is not None):
            return
        if local_request is not None:
            if local_request is not self._local_request:
                return
            if not self.engine._local_ranking.is_request_current(local_request):
                self._leave_changed_local_ranking(tr("Le contexte a changé. Calcule à nouveau pour ce rayon."))
                return
        page = payload.get("page") or {}
        dated = local_request is None and prelude is None and page.get("ranking_state") == "dated"
        dated_owner = payload.get("ranking_dated_owner")
        if dated:
            if (
                dated_owner is None
                or dated_owner is not page.get("ranking_dated_owner")
                or not present.valid_snapshot_time(page.get("ranking_snapshot_at"))
            ):
                return
            epoch_admitted = self.engine.ranking_dated_owner_matches(dated_owner)
        elif dated_owner is not None or page.get("ranking_dated_owner") is not None:
            return
        else:
            epoch_admitted = local_request is not None or self.engine.ranking_epoch_matches(
                payload.get("ranking_epoch")
            )
        if not epoch_admitted:
            ranking_diagnostics.info("display_reply_rejected reason=ranking_owner_changed")
            self.pending.add("candidates")
            if not self.coalesce.isActive():
                self.coalesce.start(400)
            return
        # Admit before mutating force, quick, errors, run metadata or cells.
        role_stamp = payload.get("ship_role_context_stamp")
        if role_stamp is not None and role_stamp != self.engine.role_context_stamp():
            ranking_diagnostics.info("display_reply_rejected reason=ship_context_changed")
            self.pending.add("candidates")
            if not self.coalesce.isActive():
                self.coalesce.start(400)
            return
        departure_mode = payload.get("departure_mode_at_request")
        if local_request is None and prelude is None and not payload.get("error") and departure_mode is not None:
            try:
                current_mode = self.engine.departure()[1]
                revision = payload.get("departure_revision_at_request")
                departure_changed = current_mode != departure_mode or (
                    departure_mode != "choisi"
                    and (type(revision) is not int or revision != self.engine.live.departure_revision())
                )
            except Exception:  # noqa: BLE001 - a missing departure cannot admit this reply
                departure_changed = True
            if departure_changed:
                ranking_diagnostics.info("display_reply_rejected reason=departure_changed")
                self.pending.add("candidates")
                if not self.coalesce.isActive():
                    self.coalesce.start(400)
                return
        columns = destinations_view.shown_columns(self.candidate_columns, mining=self._mining())
        if payload.get("columns", columns) != columns:
            ranking_diagnostics.info("display_reply_rejected reason=columns_changed")
            self.refresh_candidates_table(force=True)
            return
        if (
            page
            and local_request is None
            and (
                page.get("ranking_state") not in ("current", "dated", "historical", "unavailable")
                or (not dated and page.get("ranking_epoch") != payload.get("ranking_epoch"))
                or (
                    page.get("ranking_state") in ("current", "dated", "historical")
                    and not present.valid_snapshot_time(page.get("ranking_snapshot_at"))
                )
            )
        ):
            return
        if (
            local_request is not None
            and not payload.get("error")
            and not payload.get("unchanged")
            and (
                not page
                or page.get("ranking_state") not in ("local_current", "local_dated")
                or not present.valid_snapshot_time(page.get("ranking_snapshot_at"))
            )
        ):
            return
        stamp = page.get("market_selection_stamp", payload.get("market_selection_stamp"))
        current_selection = getattr(self, "_market_selection_stamp", None)
        if current_selection is not None and stamp != current_selection:
            self.pending.add("candidates")
            if not self.coalesce.isActive():
                self.coalesce.start(400)
            return
        context = payload.get("prose_context")
        current_context = rank_prose.RankProseContext(i18n.interface(), terms.current())
        if context is not None and context.key != current_context.key:
            self.pending.add("candidates")
            if not self.coalesce.isActive():
                self.coalesce.start(400)
            return
        receipt = int(payload.get("request_receipt") or 0)
        if not receipt:
            return
        if receipt and (
            payload["encoded_filter"]
            != json.dumps(self._current_filter().as_dict(), ensure_ascii=False, sort_keys=True)
            or payload["sort"] != self.sort_spec
            or payload["limit"] != self.row_limit
            or payload["reference"] != self.engine.reference_system
            or payload.get("offset", 0) != getattr(self, "page_index", 0) * self.row_limit
        ):
            return
        destination = (
            current_context.key,
            payload.get("encoded_filter"),
            present.encode_sort(payload.get("sort") or ()),
            payload.get("limit"),
            payload.get("reference"),
            stamp,
            columns,
            role_stamp,
            payload.get("ranking_epoch"),
            local_request,
            payload.get("offset", 0),
            payload.get("filter_at"),
        )
        run = page.get("run")
        order = receipt
        # A dated owner can outlive a broad epoch without changing this UI scope.
        # Keep display identity intact, but order every normal global response
        # together; a per-acquisition owner must never split the receipt history.
        order_key = (
            (*destination[:8], None, *destination[9:]) if local_request is None and prelude is None else destination
        )
        admissions = getattr(self, "_table_admissions", {})
        remembered = admissions.get(order_key)
        evicted = getattr(self, "_table_evicted_receipt", 0)
        if (remembered is not None and order < remembered) or (remembered is None and order <= evicted):
            return
        if (
            page
            and page.get("ranking_state") in ("current", "dated", "historical", "local_current", "local_dated")
            and not payload.get("error")
            and not payload.get("unchanged")
        ):
            filtered = int(page.get("filtered", 0) or 0)
            offset = payload.get("offset", 0)
            current_run = page.get("run") or {}
            identity = (
                current_run.get("run_id"),
                current_run.get("generated_at"),
                page.get("ranking_snapshot_at"),
                page.get("ranking_state"),
            )
            previous_identity = getattr(self, "_page_run_identity", None)
            saved = page.get("historical_context") or {}
            if (
                payload.get("ranking_busy")
                and identity[3] == "historical"
                and previous_identity is not None
                and previous_identity[:3] == identity[:3]
                and previous_identity[3] in ("current", "dated")
                and not saved.get("mining_policy_legacy")
                and (previous_identity[3] == "dated" or saved.get("reference_system") == payload.get("reference"))
            ):
                # The publication and its page order still match. Only its freshness badge is temporarily historical.
                identity = previous_identity
            if previous_identity is not None and identity != previous_identity and offset:
                self.page_index = 0
                self._page_run_identity = None
                if not getattr(self, "_page_context_pending", False):
                    ranking_diagnostics.info("display_clear_trigger reason=run_identity")
                    self._clear_candidate_page()
                else:
                    ranking_diagnostics.info("display_retained reason=run_identity rows=%d", len(self.visible_rows))
                failure = payload.get("read_failure") or {}
                if prelude is not None:
                    self._invalidate_first_paint()
                    self._request_first_paint()
                else:
                    reason = (failure.get("stage"), failure.get("reason")) if failure else None
                    self.refresh_candidates_table(
                        force=True,
                        historical_reason=reason,
                        navigation_only=payload.get("navigation_only", False),
                    )
                return
            if offset and offset >= filtered:
                self.page_index = max(0, (filtered - 1) // self.row_limit)
                if not getattr(self, "_page_context_pending", False):
                    ranking_diagnostics.info("display_clear_trigger reason=page_bounds")
                    self._clear_candidate_page()
                else:
                    ranking_diagnostics.info("display_retained reason=page_bounds rows=%d", len(self.visible_rows))
                failure = payload.get("read_failure") or {}
                if prelude is not None:
                    self._invalidate_first_paint()
                    self._request_first_paint()
                else:
                    reason = (failure.get("stage"), failure.get("reason")) if failure else None
                    self.refresh_candidates_table(
                        force=True,
                        historical_reason=reason,
                        navigation_only=payload.get("navigation_only", False),
                    )
                return
            self._page_run_identity = identity
        if payload.get("projection_pending") and not payload.get("error"):
            try:
                moment = payload["moment"]
                if payload.get("historical_projection"):
                    saved = page.get("historical_context") or {}
                    cells = [
                        present.historical_candidate_row(row, terms_code=saved.get("terms")) for row in payload["rows"]
                    ]
                    tips = [tr("Valeur conservée du calcul précédent ; réglages actuels non vérifiés.")] * len(
                        present.COLUMN_KEYS
                    )
                    if saved.get("distance_origin"):
                        tips[present.COLUMN_KEYS.index("distance")] = tr("Distance depuis {0}.").format(
                            saved["distance_origin"]
                        )
                    tooltips = [tips.copy() for _row in payload["rows"]]
                else:
                    cells = [
                        present.candidate_row(
                            row,
                            moment,
                            visible_columns=columns,
                            lang=current_context.lang,
                            terms_code=current_context.terms_code,
                        )
                        for row in payload["rows"]
                    ]
                    tooltips = [
                        present.candidate_tooltips(
                            row, self.rules, moment, lang=current_context.lang, terms_code=current_context.terms_code
                        )
                        for row in payload["rows"]
                    ]
                payload = {**payload, "cells": cells, "tooltips": tooltips, "projection_pending": False}
            except Exception as exc:  # noqa: BLE001 - correlate a local projection failure without admitting it
                MainWindow._invalidate_first_paint(self)
                self._first_paint_attempted = self._first_paint_token
                self._table_error = str(exc)
                if getattr(self, "_page_context_pending", False):
                    self.rows_label.setText(tr("Actualisation indisponible · résultat précédent conservé"))
                MainWindow._record_page_clear_result(self, failed=True)
                self._show_freshness()
                return
        # Keep normal request receipts through A/B/A and cap destination history.
        # A preliminary paint must not reject a useful normal read already in flight.
        if prelude is None:
            admissions.pop(order_key, None)
            admissions[order_key] = order
            while len(admissions) > 32:
                evicted = max(evicted, admissions.pop(next(iter(admissions))))
            self._table_admissions = admissions
            self._table_evicted_receipt = evicted
        self._table_admitted_destination, self._table_admitted_order = destination, order
        self._ranking_display_receipt = receipt if type(receipt) is int else 0
        self._ranking_trace_request = navigation_trace.admitted("table")
        if local_request is None and prelude is None:
            self._table_normal_admissions = getattr(self, "_table_normal_admissions", 0) + 1
        if local_request is None:
            MainWindow._record_table_read_outcome(self, payload)
        if local_request is None:
            previous = self._global_admission
            previous_snapshot = (
                previous.get("previous_snapshot_at") or previous.get("snapshot_at") if previous else None
            )
            if payload.get("error"):
                self._global_admission = {
                    "state": previous.get("state") if previous else None,
                    "snapshot_at": previous.get("snapshot_at") if previous else None,
                    "previous_snapshot_at": previous_snapshot,
                    "read_failed": True,
                }
            elif page and page.get("ranking_state") in ("current", "dated", "historical", "unavailable"):
                snapshot = (
                    page.get("ranking_snapshot_at")
                    if page["ranking_state"] in ("current", "dated", "historical")
                    else None
                )
                failure = payload.get("read_failure") or {}
                self._global_admission = {
                    "admission_only": (
                        failure.get("stage") == "admission"
                        and failure.get("reason") not in ("read_error", "read_failed")
                        and failure.get("fallback") != "failed"
                        and page.get("ranking_reason") != "read_failed"
                    ),
                    "state": page["ranking_state"],
                    "head_presence": page.get("ranking_head_presence"),
                    "epoch": page.get("ranking_epoch"),
                    "snapshot_at": snapshot,
                    "previous_snapshot_at": snapshot or previous_snapshot,
                    "read_failed": bool(failure) or page.get("ranking_reason") == "read_failed",
                    "previous_context_page": _previous_context_page(payload),
                }
        previous_page = getattr(self, "_page_pending_previous", None)
        if getattr(self, "_page_context_pending", False) and not payload.get("error"):
            if page.get("ranking_state") == "unavailable":
                payload = {**payload, "error": tr("Lecture impossible")}
            elif payload.get("unchanged") or page.get("ranking_state") not in ("current", "dated", "historical"):
                self.pending.add("candidates")
                if not self.coalesce.isActive():
                    self.coalesce.start(400)
                return
        if previous_page is not None and not payload.get("error") and page.get("ranking_state") == "unavailable":
            payload = {**payload, "error": tr("Lecture impossible")}
        if payload.get("error"):
            MainWindow._record_page_clear_result(self, failed=True)
            self._page_selection_address = None
            if getattr(self, "_page_context_pending", False):
                self._table_error = payload["error"]
                self._table_quick = None
                self.rows_label.setText(tr("Actualisation indisponible · résultat précédent conservé"))
                self._show_rows_menu()
                self._show_freshness()
                return
            if previous_page is not None:
                requested_page = self.page_index
                self.page_index = previous_page
                self._page_pending_previous = None
                self.candidates_table.setEnabled(True)
                self.detail_panel.setEnabled(True)
                self._table_error = payload["error"]
                self._table_quick = None
                if requested_page == previous_page:
                    self.rows_label.setText(tr("Actualisation indisponible · résultat précédent conservé"))
                else:
                    self.rows_label.setText(
                        tr("Page {0} indisponible · page {1} conservée").format(
                            present.integer_text(requested_page + 1), present.integer_text(previous_page + 1)
                        )
                    )
                self._show_rows_menu()
                self._show_freshness()
                return
            if local_request is not None:
                self.local_ranking_status.setText(tr("La lecture du classement local a échoué. Réessaie."))
                self.local_ranking_status.setVisible(True)
            self._table_error = tr("Lecture impossible") if local_request is not None else payload["error"]
            if (
                getattr(self, "_ranking_display_state", None) in ("current", "dated", "historical")
                and getattr(self, "_table_displayed_destination", None) == destination
            ):
                if self._ranking_display_state != "historical":
                    self._ranking_display_state = "dated"
                self._table_quick = None
                self._show_freshness()
                return
            self._ranking_display_state = "unavailable"
            self._ranking_snapshot_at = None
            self._last_run = None
            self._table_quick = None
            self.table_signature = None
            self.visible_rows = []
            self.candidates_table.setRowCount(0)
            self.rows_label.setText("")
            self._show_unknown_pages()
            self.table_hint.setText("")
            self._empty_inputs = {
                "run": None,
                "filtered": 0,
                "total": 0,
                "known_systems": None,
                "ranking_state": "unavailable",
            }
            self._show_candidate_detail()
            self._show_empty()
            self._show_freshness()
            return
        if payload["forced"]:
            self._table_force = False
        if getattr(self, "_page_context_pending", False):
            self._page_context_pending = False
            self._page_context_original_page = None
            self.candidates_table.setEnabled(True)
            self.detail_panel.setEnabled(True)
        if payload.get("unchanged"):
            if local_request is not None:
                freshness = payload.get("local_source_state")
                if freshness not in ("current", "dated"):
                    return
                self._ranking_display_state = "local_" + freshness
                self._table_error = None
                changed = tr("données modifiées depuis le calcul")
                if freshness == "dated" and changed not in self.local_ranking_status.text():
                    head, separator, tail = self.local_ranking_status.text().partition("\n")
                    self.local_ranking_status.setText(head + " · " + changed + separator + tail)
                self._refresh_local_ages(payload["moment"], current_context)
            self._show_freshness()  # la même table, un peu plus vieille : la pastille suit l'heure
            return
        if page.get("market_selection_stamp") is not None:
            self._receive_market_selection_stamp(page["market_selection_stamp"])
        if previous_page is not None:
            self._page_pending_previous = None
            self.candidates_table.setEnabled(True)
            self.detail_panel.setEnabled(True)
        sort, limit, encoded_filter = payload["sort"], payload["limit"], payload["encoded_filter"]
        run = page.get("run")
        run_signature = (run.get("run_id"), run.get("generated_at")) if run else None
        self._table_quick = payload["quick"]
        signature = (
            run_signature,
            encoded_filter,
            present.encode_sort(sort),
            limit,
            payload.get("offset", 0),
            payload.get("filter_at"),
            payload["reference"],
            page.get("market_selection_stamp"),
            columns,
            current_context.key,
            role_stamp,
            page.get("ranking_epoch"),
            page.get("ranking_state"),
            page.get("ranking_snapshot_at"),
            (page.get("historical_context") or {}).get("mining_policy_legacy"),
            (page.get("filtered"), tuple(row.get("system_address") for row in payload["rows"]))
            if local_request is not None
            else None,
        )
        if signature == self.table_signature and not payload["forced"]:
            self._last_run = run or None
            self._ranking_display_state = page.get("ranking_state")
            self._ranking_snapshot_at = page.get("ranking_snapshot_at")
            self._historical_context = page.get("historical_context")
            self._table_error = None
            if local_request is not None:
                self._refresh_local_ages(payload["moment"], current_context)
            elif page.get("ranking_state") in ("current", "dated") and any(
                (row.get("evidence") or {}).get("quote_age_limits") for row in getattr(self, "visible_rows", ())
            ):
                self._refresh_local_ages(
                    payload.get("moment") or self.engine.clock(), current_context, prepared=payload
                )
            self._periodic_candidates_received(payload)
            self._show_freshness()
            return
        self.table_signature = signature
        self._table_displayed_destination = destination
        self.candidates_signature = run_signature
        # les termes du jeu en sont : « Fortified » n'a pas la largeur de « Consolidé »
        self._fit_table = (run_signature, encoded_filter, limit, payload.get("offset", 0), terms.current())
        # ce que disent les contrôles, filtres du minage masqués compris : ils reviennent tels quels au lancement
        # suivant
        if prelude is None and not payload.get("navigation_only"):
            remembered = replace(self._ui_filter(), search="")  # la recherche, elle, ne se mémorise pas
            # An untouched filter is implicit, including when a local or global result arrives.
            if remembered != present.UI_DEFAULT_FILTER or "candidates_filter" in self._persisted:
                self._persist("candidates_filter", json.dumps(remembered.as_dict(), ensure_ascii=False, sort_keys=True))
        # de quand date le classement et avec quoi il a été calculé : la pastille de « Ce que j'évalue »
        self._last_run = run or None
        self._ranking_display_state = page.get("ranking_state")
        self._ranking_snapshot_at = page.get("ranking_snapshot_at")
        self._historical_context = page.get("historical_context")
        self._table_error = None
        self._show_freshness()
        mining = self._mining()
        # pied de table : ce que la table sait faire, et le taux de référence (le plus haut possible, le même pour
        # toute la table) ; les filtres de minage masqués sont dits dans la zone C
        historical = page.get("ranking_state") == "historical"
        reference = (
            present.rate_reference_line(payload["rows"][0]) if payload["rows"] and mining and not historical else None
        )
        parts = [tr("clic : le détail de la ligne"), tr("double-clic : ouvrir la fiche")] if payload["rows"] else []
        if self._current_filter().max_age_hours is not None and payload.get("filter_at") is not None:
            filter_time = payload["filter_at"].astimezone(UTC)
            parts.append(
                tr("Filtre d’âge au {0} UTC").format(f"{i18n.interface().date(filter_time)} {filter_time:%H:%M:%S}")
            )
        if reference:
            parts.append(tr("taux {0}").format(reference))
        self.table_hint.setText(" · ".join(parts))
        self.table_hint.setToolTip(" · ".join(parts))
        self.table_hint.setStyleSheet(theme.muted_style())
        if not historical and not payload.get("historical_projection") and not payload.get("read_failure"):
            self._show_reference(payload["reference_info"])  # current calculation intent is separate from history
        table = self.candidates_table
        # la ligne choisie se retrouve par son adresse (elle a pu changer de rang), le défilement reste où il était
        if page.get("ranking_state") == "unavailable":
            self._page_selection_address = None
        chosen = self._selected_candidate()
        address = chosen.get("system_address") if chosen else getattr(self, "_page_selection_address", None)
        self._page_selection_address = None
        scroll = table.verticalScrollBar().value()
        self.visible_rows = payload["rows"]
        self._table_cells = payload["cells"]
        self._table_tips = payload["tooltips"]
        # An error can advance admission metadata while retaining these rows.
        self._table_score_context = current_context.key
        # la teinte des colonnes de ton tri ; le classement conseillé n'en pose pas (son en-tête garde sa couleur et ses
        # marques) : sans les notes, la colonne Statut prend la place qui reste, et devenait une bande de couleur
        self._table_tints = {}
        tint_sort = sort if sort != present.DEFAULT_SORT and not self._legacy_mining_history() else ()
        for index, level in present.sort_levels(tint_sort).items():
            color = QColor(theme.sort_color(level))
            color.setAlpha(60 if level == 1 else 40)
            self._table_tints[index] = color
        self._filling_candidates = True
        paint_started, old_row_count = time.monotonic(), table.rowCount()
        try:
            table.setRowCount(0)  # les cellules d'une colonne masquée ne gardent rien de la page d'avant
            table.setRowCount(len(self.visible_rows))
            self._filled_columns = set()
            # seules les colonnes montrées se remplissent (cellules, infobulles, ⧉) : une colonne qui se montre
            # ensuite se remplit à son tour (`_show_candidate_columns`)
            self._fill_candidate_columns([c for c in range(table.columnCount()) if not table.isColumnHidden(c)])
            if address is not None:
                row = next((r for r, c in enumerate(self.visible_rows) if c.get("system_address") == address), -1)
                if row >= 0:
                    table.selectRow(row)
            table.verticalScrollBar().setValue(min(scroll, table.verticalScrollBar().maximum()))
        finally:
            self._filling_candidates = False
            ranking_diagnostics.info(
                "display_refill before=%d after=%d seconds=%.3f",
                old_row_count,
                table.rowCount(),
                max(0.0, time.monotonic() - paint_started),
            )
        self._show_candidate_detail()
        self._apply_headers()  # d'abord : les marques de tri comptent dans la largeur des en-têtes
        self._fit_candidate_columns(payload["cells"])
        filtered, total = int(page.get("filtered", 0) or 0), int(page.get("total", 0) or 0)
        if page.get("ranking_state") == "unavailable":
            self.rows_label.setText("")
            self._show_unknown_pages()
        elif page.get("filtered_lower_bound"):
            start = payload.get("offset", 0)
            self.rows_label.setText(
                tr("Aperçu · lignes {0}–{1}").format(
                    present.integer_text(start + 1), present.integer_text(start + len(self.visible_rows))
                )
            )
        else:
            self.rows_label.setText(
                present.candidate_page_footer(payload.get("offset", 0), len(self.visible_rows), filtered, total)
            )
        if local_request is not None:
            parameters = (run or {}).get("parameters") or {}
            unknown = int(parameters.get("unknown_positions") or 0)
            self.local_ranking_status.setText(
                (
                    tr(
                        "Destinations dans un rayon de {1} AL autour de {0} · "
                        "Le classement global s’affichera automatiquement."
                    )
                    if self._nearby_preview
                    else tr("Classement local partiel · {0} · {1} AL · Calcul terminé")
                ).format(
                    local_request.center_name, present.amount_text(local_request.radius_ly, lang=current_context.lang)
                )
                + (" · " + tr("données modifiées depuis le calcul") if page["ranking_state"] == "local_dated" else "")
                + "\n"
                + tr(
                    "Capture des données : {0} UTC · évalués : {1} · après filtres : {2} · sur cette page : {3} · "
                    "exclus (coordonnées absentes ou invalides) : {4}"
                ).format(
                    current_context.lang.date_time(
                        parse_timestamp(str(page["ranking_snapshot_at"])), year=True, seconds=True
                    ),
                    present.integer_text(total, lang=current_context.lang),
                    present.integer_text(filtered, lang=current_context.lang),
                    present.integer_text(len(self.visible_rows), lang=current_context.lang),
                    present.integer_text(unknown, lang=current_context.lang),
                )
            )
            self.local_ranking_status.setVisible(True)
        if page.get("ranking_state") != "unavailable":
            self._show_rows_menu(filtered, lower_bound=page.get("filtered_lower_bound", False))
        self._empty_inputs = {
            "run": run,
            "filtered": filtered,
            "total": total,
            "activity_preview": bool((page.get("historical_context") or {}).get("activity_preview")),
            "known_systems": payload.get("known_systems"),
            "ranking_state": page.get("ranking_state"),
            "ranking_head_presence": page.get("ranking_head_presence"),
            "ranking_reason": page.get("ranking_reason"),
        }
        self._show_empty()
        MainWindow._record_page_clear_result(self)
        self._periodic_candidates_received(payload)

        if page.get("ranking_head_presence") == "absent":
            self._maybe_start_nearby_preview()

    def _refresh_local_ages(
        self, moment: datetime, context: rank_prose.RankProseContext, *, prepared: Mapping[str, Any] | None = None
    ) -> None:
        """Refresh dated cells in bounded batches. Durable pages already carry their new labels and tips."""
        age_column = present.COLUMN_INDEX["observed"]
        tip_columns = [present.COLUMN_INDEX[key] for key in ("station", "price", "demand", "observed", "penalties")]
        minute = int(moment.timestamp() // 60)
        update_tips = minute != getattr(self, "_local_age_minute", None)
        rows = self.visible_rows
        request = self._local_request
        shown = destinations_view.shown_columns(self.candidate_columns, mining=self._mining())
        age_owner = present.quote_age_column(shown)
        owner_column = present.COLUMN_INDEX[age_owner] if age_owner else None
        if prepared is not None and not update_tips:
            return
        revision = getattr(self, "_local_age_revision", 0) + 1
        self._local_age_revision = revision

        def refresh_batch(start: int) -> None:
            if (
                self._local_stopping
                or request is not self._local_request
                or rows is not self.visible_rows
                or revision != self._local_age_revision
                or (
                    prepared is None
                    and (
                        not self._local_mode
                        or request is None
                        or not self.engine._local_ranking.is_request_current(request)
                    )
                )
                or (
                    prepared is not None
                    and (self._local_mode or self._ranking_display_state not in ("current", "dated"))
                )
            ):
                return
            end = min(start + 100, len(rows))
            try:
                for row_number in range(start, end):
                    row = rows[row_number]
                    band, age = present.candidate_quote_age(row, moment, lang=context.lang)
                    changed = self._table_cells[row_number][age_column] != age
                    self._table_cells[row_number][age_column] = age
                    age_item = self.candidates_table.item(row_number, age_column)
                    if age_item is not None and age_item.text() != age:
                        age_item.setText(age)
                    if band and owner_column is not None:
                        item = self.candidates_table.item(row_number, owner_column)
                        if item is not None:
                            item.setForeground(QColor(theme.quote_age(band)))
                        if changed and owner_column != age_column:
                            cells = (
                                prepared["cells"][row_number]
                                if prepared
                                else present.candidate_row(
                                    row, moment, visible_columns=shown, lang=context.lang, terms_code=context.terms_code
                                )
                            )
                            self._table_cells[row_number][owner_column] = cells[owner_column]
                            if item is not None:
                                item.setText(cells[owner_column])
                    if update_tips:
                        tips = (
                            prepared["tooltips"][row_number]
                            if prepared
                            else present.candidate_tooltips(
                                row, self.rules, moment, lang=context.lang, terms_code=context.terms_code
                            )
                        )
                        for column in tip_columns:
                            tip = tips[column]
                            self._table_tips[row_number][column] = tip
                            item = self.candidates_table.item(row_number, column)
                            if item is not None and item.toolTip() != (tip or ""):
                                item.setToolTip(tip or "")
            except Exception:  # noqa: BLE001 - a later refresh may retry the incomplete batch
                log.warning("Market quote ages could not be refreshed")
                return
            if end < len(rows):
                QTimer.singleShot(0, lambda: refresh_batch(end))
            else:
                self._local_age_minute = minute
                self._local_age_completed_revision = revision

        refresh_batch(0)

    def _fill_candidate_columns(self, columns: Sequence[int]) -> None:
        """Remplit ces colonnes de la page en mémoire : chaque cellule, son infobulle, la couleur du statut et la teinte
        des colonnes du tri ; ⧉ est un signe dans sa cellule (`destinations_qt.CopyDelegate`), son infobulle le nom
        qu'il copie. Le mode ResizeToContents recalculait toute la colonne à chaque cellule insérée : les mises à jour
        sont suspendues pendant le remplissage."""
        table = self.candidates_table
        cells, tips, rows = self._table_cells, self._table_tips, self.visible_rows
        copy, status = present.COPY_COLUMN, present.STATUS_COLUMN
        shown = {key for i, key in enumerate(present.COLUMN_KEYS) if not table.isColumnHidden(i)}
        age_owner = present.quote_age_column(shown)
        age_column = present.COLUMN_INDEX[age_owner] if age_owner else None
        moment = self.engine.clock()
        if getattr(self, "_ranking_display_state", None) == "historical":
            stamp = getattr(self, "_ranking_snapshot_at", None)
            age_column = age_column if present.valid_snapshot_time(stamp) else None
            if age_column is not None:
                moment = parse_timestamp(stamp)
        updates = table.updatesEnabled()
        table.setUpdatesEnabled(False)
        try:
            for column in columns:
                tint = self._table_tints.get(column)
                for row, values in enumerate(cells):
                    if column == copy:
                        item = QTableWidgetItem("⧉")
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        item.setToolTip(tr("Copier « {0} »").format(rows[row].get("system_name")))
                    else:
                        item = QTableWidgetItem(values[column] if column < len(values) else "")
                        key = rows[row].get("status")
                        if column == status and key in theme.STATUS:
                            item.setForeground(QColor(theme.status(key)))
                        elif column == age_column:
                            band, _age = present.candidate_quote_age(rows[row], moment)
                            if band:
                                item.setForeground(QColor(theme.quote_age(band)))
                        tip = tips[row][column] if row < len(tips) and column < len(tips[row]) else None
                        if tip:
                            item.setToolTip(tip)
                    if tint is not None:
                        item.setBackground(QBrush(tint))
                    table.setItem(row, column, item)
                self._filled_columns.add(column)
        finally:
            table.setUpdatesEnabled(updates)

    def _show_candidate_columns(self) -> None:
        """Les colonnes à l'écran : ton choix (`candidate_columns`), sans celles du minage quand il n'est pas
        pratiqué ; une colonne qui se montre se remplit de la page affichée, et les largeurs se refont."""
        shown = destinations_view.shown_columns(self.candidate_columns, mining=self._mining())
        table = self.candidates_table
        previous = {key for i, key in enumerate(present.COLUMN_KEYS) if not table.isColumnHidden(i)}
        newly = []
        self._restoring_widths = True
        try:
            for column, key in enumerate(present.COLUMN_KEYS):
                hidden = key not in shown
                if table.isColumnHidden(column) != hidden:
                    table.setColumnHidden(column, hidden)
                if not hidden and column not in self._filled_columns:
                    newly.append(column)
        finally:
            self._restoring_widths = False
        age_owner = present.quote_age_column(shown)
        former_owner = present.quote_age_column(previous)
        if (
            self.visible_rows
            and age_owner != former_owner
            and getattr(self, "_ranking_display_state", None) != "historical"
        ):
            context = MainWindow._candidate_rows_context(self)
            moment = self.engine.clock()
            self._table_cells = [
                present.candidate_row(
                    row,
                    moment,
                    visible_columns=shown,
                    lang=context.lang,
                    terms_code=context.terms_code,
                )
                for row in self.visible_rows
            ]
            newly.extend(present.COLUMN_INDEX[key] for key in (age_owner, former_owner) if key in shown)
            if former_owner and former_owner not in shown:
                self._filled_columns.discard(present.COLUMN_INDEX[former_owner])
        if newly and self.visible_rows:
            self._fill_candidate_columns(list(dict.fromkeys(newly)))
        self._schedule_column_fit()  # d'autres colonnes à l'écran : les largeurs se refont pour elles

    def set_columns(self, keys: Iterable[str], *, persist: bool = True) -> None:
        """« Colonnes ▾ », un préréglage, une vue : ces colonnes-là se montrent (le système toujours), gardées sous
        `ui:candidates_columns` ; un tri sur une colonne masquée reste, sa puce le dit."""
        chosen = frozenset(keys) | destinations_view.ALWAYS_SHOWN
        if chosen != self.candidate_columns:
            self._invalidate_first_paint()
        self.candidate_columns = chosen
        if persist:
            self._columns_news = self._columns_unsaved = False  # tu as choisi : la nouvelle n'a plus à se dire
            self._persist(destinations_view.COLUMNS_KEY, destinations_view.write_columns(self.candidate_columns))
        self._show_candidate_columns()
        self._show_active()

    def open_columns_menu(self) -> None:
        """« Colonnes ▾ » : le sélecteur sous le bouton, sans bloquer la fenêtre."""
        self.columns_menu.popup(self.columns_button.mapToGlobal(QPoint(0, self.columns_button.height())))

    def _load_columns_picker(self) -> None:
        """Le sélecteur, à chaque ouverture (sous le bouton ou au clic droit d'un en-tête) : ton choix, le minage
        pratiqué ou non, l'aide de chaque colonne (celle de son en-tête)."""
        helps = present.candidate_column_help(self.rules)
        self.columns_menu.picker.load(
            self.candidate_columns,
            mining=self._mining(),
            helps={key: helps[index] for index, key in enumerate(present.COLUMN_KEYS)},
        )

    def _say_columns_news(self) -> None:
        """Une base qui avait déjà ses Destinations garde ses 30 colonnes au premier lancement de la tranche 8 : la
        barre d'état le dit une fois, au premier affichage de l'écran, et ce choix se garde."""
        self._columns_news = False
        self._persist(destinations_view.COLUMNS_KEY, destinations_view.write_columns(self.candidate_columns))
        self.statusBar().showMessage(tr(destinations_view.COLUMNS_NEWS), 20000)

    # --- le panneau de détail ---------------------------------------------------------------

    def _selected_candidate(self) -> dict[str, Any] | None:
        """La destination de la ligne choisie, ou None sans ligne choisie."""
        if not self._local_action_ready():
            return None
        table = self.candidates_table
        model = table.selectionModel()
        if model is None or not model.hasSelection():
            return None
        row = table.currentRow()
        if not model.isRowSelected(row):
            rows = model.selectedRows()
            row = rows[0].row() if rows else -1
        return self.visible_rows[row] if 0 <= row < len(self.visible_rows) else None

    def _on_candidate_selected(self) -> None:
        """Une autre ligne choisie (un clic, les flèches) : le détail suit ; pendant un remplissage, rien."""
        if not self._filling_candidates:
            self._show_candidate_detail()

    def _candidate_rows_context(self) -> rank_prose.RankProseContext:
        """Read the context of the displayed rows, including after a failed replacement."""
        key = getattr(self, "_table_score_context", None)
        return (
            rank_prose.RankProseContext(i18n.lang(key[0]), key[1], key[2])
            if key is not None
            else rank_prose.RankProseContext(i18n.interface(), terms.current())
        )

    def _show_candidate_detail(self) -> None:
        """Le détail de la ligne choisie, fait de la ligne en mémoire (`destinations_view.candidate_detail`), jamais
        de `engine.guide()` ; replié, seule sa ligne de tête suit, le détail se fera au dépli."""
        candidate = self._selected_candidate()
        panel = self.detail_panel
        if hasattr(panel, "follow_button") and not panel.follow_button.isHidden():
            self._show_outing_choice(candidate)
        if candidate is None:
            panel.show_detail(None, "")
            return
        name = str(candidate.get("system_name") or "")
        if panel.folded:
            panel.show_detail(name, "")
            return
        if getattr(self, "_ranking_display_state", None) == "historical":
            text = tr("Résultat précédent : les réglages actuels n'ont pas été vérifiés.")
            context_text = present.historical_ranking_context(getattr(self, "_historical_context", None))
            panel.show_detail(name, "<p>" + html.escape(text) + "</p><p>" + html.escape(context_text) + "</p>")
            return
        context = MainWindow._candidate_rows_context(self)
        detail = destinations_view.candidate_detail(
            candidate,
            self.rules,
            self.engine.clock(),
            mining=self._mining(),
            lang=context.lang,
            terms_code=context.terms_code,
        )
        panel.show_detail(name, destinations_view.detail_html(detail, theme.html_colors()))  # la palette du moment

    def _show_outing_choice(self, row) -> None:
        button = self.detail_panel.follow_button
        active = (self._context or {}).get("active_outing")
        eligible = bool(
            row
            and self._ranking_display_state in ("current", "dated", "local_current", "local_dated")
            and present._ranked_activity(row)
        )
        selected = bool(
            active
            and eligible
            and active["address"] == row.get("system_address")
            and self._candidate_outing(row, active["selected"]) == active
        )
        if selected:
            button.setText(tr("Sortie suivie"))
        elif active:
            button.setText(tr("Remplacer la sortie suivie"))
        else:
            button.setText(tr("Suivre cette sortie"))
        button.setEnabled(eligible and not self._outing_pending_owner and not selected)

    def _show_outing_state(self) -> None:
        context = self._context or {}
        plan = context.get("active_outing")
        address = (context.get("system") or {}).get("address")
        on_site = bool(plan and address in {plan["address"], plan["extraction_address"]})
        self.here.show_outing(plan, on_site=on_site, message=self._outing_message if plan else "")
        self.here.outing_end.setEnabled(not self._outing_pending_owner)
        lines = []
        if plan:
            lines.append(tr("Sortie suivie · {0}").format(plan["name"]) + " · " + plan["summary"][0])
        if self._outing_message:
            lines.append(self._outing_message)
        self.outing_status.setText("\n".join(lines))
        self.outing_bar.setVisible(bool(lines))
        self.outing_stop.setVisible(bool(plan))
        self.outing_stop.setEnabled(not self._outing_pending_owner)
        self._show_outing_choice(self._selected_candidate())

    def _request_outing(self, plan) -> None:
        if self._outing_pending_owner:
            return
        owner = (self._context or {}).get("tracking_owner")
        if not owner:
            self._outing_message = tr("Emerit doit d’abord identifier ton commandant dans les journaux du jeu.")
            self._show_outing_state()
            return
        self._outing_pending_owner = owner
        self._outing_message = tr("Enregistrement du suivi…")
        self._show_outing_state()
        try:
            self.engine.follow_outing(plan, owner)
        except (RuntimeError, ValueError, sqlite3.Error) as exc:
            self._outing_pending_owner = None
            self._outing_message = (
                i18n.reason(exc) if isinstance(exc, i18n.Refusal) else tr("Impossible d’enregistrer le suivi.")
            )
            self._show_outing_state()

    def _candidate_outing(self, row, selected: str) -> dict | None:
        generated = self._ranking_snapshot_at or (self._last_run or {}).get("generated_at")
        if not present.valid_snapshot_time(generated):
            return None
        context = self._candidate_rows_context()
        summary = present.destination_score_summary(row, lang=context.lang, terms_code=context.terms_code)
        return outings.capture(row, generated, selected, summary)

    def _follow_selected_outing(self) -> None:
        row = self._selected_candidate()
        if not row or self._ranking_display_state not in ("current", "dated", "local_current", "local_dated"):
            self._outing_message = tr("Le classement a changé. Sélectionne à nouveau une destination.")
            self._show_outing_state()
            return
        plan = self._candidate_outing(row, iso_utc(self.engine.clock()))
        if plan:
            self._request_outing(plan)
            return
        self._outing_message = tr("Cette estimation n’a pas de date exploitable pour le suivi.")
        self._show_outing_state()

    def open_detail_sheet(self) -> None:
        """Open the sheet on the winning activity's facet."""
        candidate = self._selected_candidate()
        if candidate is not None and candidate.get("system_address") is not None:
            self.open_system(
                int(candidate["system_address"]),
                candidate.get("system_name"),
                facet=destinations_view.destination_facet(candidate),
            )

    def _detail_menu(self, anchor: QWidget) -> None:
        """« ★ ▾ » du détail : le menu commun d'un système, sous le bouton."""
        candidate = self._selected_candidate()
        if candidate is None:
            return
        menu = self.candidate_menu(self.visible_rows.index(candidate))
        if menu is not None:
            menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _detail_folded(self, folded: bool) -> None:
        """Le détail replié rend sa place à la table, déplié il la reprend (sa hauteur d'avant) ; gardé d'un lancement
        à l'autre."""
        split = self.detail_split
        sizes = split.sizes()
        if folded:
            if len(sizes) == 2 and sizes[1] > 60:
                self._detail_height = sizes[1]
        elif len(sizes) == 2:
            height = self._detail_height or DETAIL_HEIGHT
            split.setSizes([max(sum(sizes) - height, 100), height])
        self._persist(DETAIL_OPEN_KEY, "0" if folded else "1")
        self._show_candidate_detail()

    # --- les vues -----------------------------------------------------------------------------

    def open_views_menu(self) -> None:
        """« Vue : … ▾ » : les vues fournies et les tiennes, « Enregistrer la vue… », « Supprimer la vue », « Aucune
        vue »."""
        menu = destinations_qt.views_menu(
            self,
            mine=self.user_views,
            current=self.current_view,
            activities=self.engine.activities,
            choose=self.apply_view,
            save=self.ask_view_name,
            delete=self.delete_view,
        )
        menu.exec(self.views_button.mapToGlobal(QPoint(0, self.views_button.height())))
        menu.deleteLater()

    def apply_view(self, key: str | None) -> None:
        """Une vue choisie : son filtre (par `_restore_filter`, la recherche par nom vidée), son tri et ses colonnes,
        gardés comme un réglage à la main ; « Aucune vue » (None) laisse l'écran tel qu'il est, sans nom de vue."""
        self._invalidate_first_paint()
        view = destinations_view.find_view(key, self.user_views)
        if view is None:
            self._set_current_view(None)
            return
        self.pending_filter = None
        self.sort_spec = view.sort_spec()
        self._persist("candidates_sort", present.encode_sort(self.sort_spec))
        self.current_view = view.key  # avant les contrôles : le bouton ne dit jamais « (modifiée) » en chemin
        self._restore_filter(view.spec())
        self.set_columns(view.columns)
        self._set_current_view(view.key)
        self.refresh_candidates_table()

    def _set_current_view(self, key: str | None) -> None:
        self.current_view = key
        self._persist(destinations_view.VIEW_KEY, key or "")
        self._show_view()

    def ask_view_name(self) -> None:
        """« Enregistrer la vue… » : son nom, celui de ta vue courante proposé (le même nom la remplace)."""
        view = destinations_view.find_view(self.current_view, self.user_views)
        name, accepted = QInputDialog.getText(
            self,
            tr("Enregistrer la vue"),
            tr("Le nom de ta vue (le même nom remplace une de tes vues) :"),
            text=view.name if view is not None and not view.provided else "",
        )
        if accepted:
            self.save_view(name)

    def save_view(self, name: str) -> str | None:
        """Garde les filtres (sans la recherche), le tri et les colonnes de l'écran sous ce nom, qui devient la vue
        courante ; renvoie la raison d'un refus (dite aussi dans la barre d'état), ou None."""
        name = destinations_view.clean_name(name)
        problem = destinations_view.name_problem(name)
        if problem:
            self.statusBar().showMessage(problem, 8000)
            return problem
        self.user_views = destinations_view.saved(
            self.user_views, name, self._ui_filter(), self.sort_spec, self.candidate_columns
        )
        self._persist(destinations_view.VIEWS_KEY, destinations_view.write_views(self.user_views))
        self._set_current_view(destinations_view.MINE + name)
        self.statusBar().showMessage(tr("vue « {0} » enregistrée").format(name), 6000)
        return None

    def delete_view(self) -> None:
        """« Supprimer la vue » : ta vue courante est oubliée ; l'écran garde ses filtres, son tri et ses colonnes."""
        view = destinations_view.find_view(self.current_view, self.user_views)
        if view is None or view.provided:
            return
        self.user_views = destinations_view.removed(self.user_views, view.key)
        self._persist(destinations_view.VIEWS_KEY, destinations_view.write_views(self.user_views))
        self._set_current_view(None)
        self.statusBar().showMessage(tr("vue « {0} » supprimée").format(view.name), 6000)

    def _show_view(self) -> None:
        """« Vue : {nom} ▾ », « (modifiée) » quand l'écran ne montre plus ce qu'elle fait ; ce qu'elle fait en
        infobulle."""
        if not hasattr(self, "views_button"):
            return
        view = destinations_view.find_view(self.current_view, self.user_views)
        modified = view is not None and destinations_view.is_modified(
            view, self._ui_filter(), self.sort_spec, self.candidate_columns
        )
        self.views_button.setText(destinations_view.view_label(view, modified=modified) + " ▾")
        tip = tr(VIEWS_TIP)
        if view is not None:
            tip = f"{destinations_view.view_summary(view)}\n\n{tip}"
        self.views_button.setToolTip(tip)

    def on_candidate_clicked(self, row: int, column: int) -> None:
        """Un clic choisit la ligne (son détail suit) ; sur ⧉, il copie aussi le nom du système."""
        if not self._local_action_ready():
            return
        if column == present.COPY_COLUMN and 0 <= row < len(self.visible_rows):
            self._copy_name(self.visible_rows[row].get("system_name"))

    def on_candidate_double_clicked(self, row: int, column: int) -> None:
        """Double-clic, Entrée, « Ouvrir la fiche » : la fiche de la destination, par le seul chemin (`open_system`),
        qui pose le système avant de quitter le suivi (une fiche calculée, pas deux). Un double-clic sur ⧉ ne fait que
        copier : deux copies rapides n'ouvrent pas la fiche."""
        if not self._local_action_ready():
            return
        if column == present.COPY_COLUMN:
            return
        if 0 <= row < len(self.visible_rows):
            candidate = self.visible_rows[row]
            if candidate.get("system_address") is None:
                return
            self.open_system(
                int(candidate["system_address"]),
                candidate.get("system_name"),
                facet=destinations_view.destination_facet(candidate),
            )

    def _candidate_menu(self, position: Any) -> None:
        """Le clic droit sur une destination : le menu commun d'un système, ligne choisie sous le curseur."""
        table = self.candidates_table
        menu = self.candidate_menu(table.rowAt(position.y()))
        if menu is not None:
            menu.exec(table.viewport().mapToGlobal(position))

    def candidate_menu(self, row: int) -> QMenu | None:
        """Le menu commun d'une destination (`system_menu`) ; None hors d'une ligne de système."""
        if not self._local_action_ready():
            return None
        if not 0 <= row < len(self.visible_rows):
            return None
        candidate = self.visible_rows[row]
        if candidate.get("system_address") is None:
            return None
        self.candidates_table.selectRow(row)
        address, name = int(candidate["system_address"]), str(candidate.get("system_name") or "")
        captured_rows = self.visible_rows
        facet = destinations_view.destination_facet(candidate)
        captured_destination = getattr(self, "_table_displayed_destination", None)
        captured_local_mode = self._local_mode

        def row_guard() -> bool:
            return bool(
                self.visible_rows is captured_rows
                and getattr(self, "_table_displayed_destination", None) == captured_destination
                and self._local_mode == captured_local_mode
                and self._local_action_ready()
            )

        if getattr(self, "_ranking_display_state", None) == "historical":
            menu = QMenu(self.candidates_table)
            menu.addAction(tr("Copier le nom"), lambda: self._copy_name(name) if row_guard() else None)
            menu.addAction(
                tr("Ouvrir la fiche actuelle"),
                lambda: self.open_system(address, name, facet=facet) if row_guard() else None,
            )
            return menu
        cards = self.strategy_page.cards_of(address)
        local_request = self._local_request if self._local_mode else None

        def action_guard() -> bool:
            return bool(
                row_guard()
                and (
                    local_request is None
                    or (
                        self._local_mode
                        and self._local_request is local_request
                        and self.engine._local_ranking.is_request_current(local_request)
                    )
                )
            )

        return system_menu.system_menu(
            self,
            address,
            name,
            facet=facet,
            cards=cards,
            parent=self.candidates_table,
            guard=action_guard,
        )

    def _reselect_candidate(self, address: int | None, scroll: int = 0) -> None:
        """La ligne d'une destination retrouvée par son adresse, au retour d'une fiche : la table a pu se recharger
        (la ligne a changé de rang, ou elle a disparu : la sélection reste vide), puis le défilement d'avant."""
        table = self.candidates_table
        table.verticalScrollBar().setValue(scroll)
        if address is None:
            return
        for row, candidate in enumerate(self.visible_rows):
            if candidate.get("system_address") == address:
                table.selectRow(row)
                item = table.item(row, present.COLUMN_INDEX["system"])  # la colonne toujours montrée
                if item is not None:
                    table.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
                return
        table.clearSelection()

    # --- sessions de minage, collecte ---------------------------------------------------------------------

    def refresh_activity(self) -> None:
        """Écran Collecte : état du moteur et fin du journal technique, lus hors de l'interface."""
        self._render_collection_health()
        self._render_collection_job_detail()
        self._render_collection_log()
        self._request_collection_activity(log_reader=collection_log.read_fragment)

    def _apply_activity(self, result: Any) -> None:
        if not self._receive_collection_activity(result):
            self._render_collection_job_detail()
            self._receive_collection_log(result)
            return
        if not self._apply_collection_job_document(result):
            return
        if not self._collection_valid(result.context) or result.token != self._collection_view_token:
            return
        self._receive_collection_log(result)

    def _log_tail(self, lines: int = 200, *, path: Path | None = None) -> str:
        path = path if path is not None else self.settings.log_dir / "emerit.log"
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 64000))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return tr("(pas de journal technique)")
        return "\n".join(text.splitlines()[-lines:])

    # --- fenêtre -----------------------------------------------------------------------------------------

    @staticmethod
    def _open_path(path: Path) -> None:
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            log.warning(tr("ouverture impossible : %s"), path)

    def show_window(self) -> None:
        """Depuis l'icône de notification : la fenêtre revient telle qu'elle était, agrandie comprise (`showNormal` la
        rendait à sa taille normale, et c'est cette taille qui se mémorisait ensuite), et passe au premier plan."""
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def quit(self) -> None:
        if getattr(self, "_revisit_quit_waiting", False):
            return
        dialog = getattr(self, "_revisit_dialog", None)
        if dialog is not None:
            self.quitting = True
            if not self._revisit_quit_waiting:
                self._revisit_quit_waiting = True
                dialog.request_app_quit(self._quit_after_revisit)
            return
        self._quit_now()

    def restart(self) -> None:
        """Request a restart through the ordinary shutdown path."""
        if self.quitting or self.pending_installer is not None:
            return
        self._restart_requested = True
        self.quit()

    def _quit_after_revisit(self) -> None:
        self._revisit_dialog = None
        self._quit_now()

    def _quit_now(self) -> None:
        self.quitting = True
        self._sync_faction_preview(hidden=True)
        self._sync_database_file_size_visibility(hidden=True)
        self._sync_journal_file_count_visibility(hidden=True)
        self._close_opening()
        self._detach_back_filter()
        self.save_window_state()  # « Quitter » depuis l'icône de notification ne passe pas par closeEvent
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def save_before_quit(self) -> None:
        """Juste avant la sortie (`aboutToQuit`), fin de session Windows comprise : Qt émet ce signal puis le processus
        est tué aussitôt, sans laisser passer la file des écritures de la fenêtre ; la géométrie s'écrit ici, et on
        attend qu'elle le soit."""
        dialog = getattr(self, "_revisit_dialog", None)
        if dialog is not None:
            dialog.finish_owned_work(QUIT_FLUSH_SECONDS)
        self._detach_back_filter()
        self.save_window_state()
        try:
            self.engine.flush_writes(QUIT_FLUSH_SECONDS)
        except Exception:  # noqa: BLE001 - quitter ne doit jamais échouer pour une préférence
            log.debug("géométrie de la fenêtre non écrite avant la sortie", exc_info=True)

    # --- géométrie mémorisée (décision 12) -----------------------------------------------------------------

    @staticmethod
    def _screen_areas() -> list[QRect]:
        """Les zones utiles des écrans présents, l'écran principal d'abord."""
        primary = QGuiApplication.primaryScreen()
        screens = [primary] if primary is not None else []
        screens += [screen for screen in QGuiApplication.screens() if screen is not primary]
        return [screen.availableGeometry() for screen in screens]

    def _frame_margins(self) -> QMargins:
        """Le cadre que le système pose autour de la zone client (sous Windows 11, la barre de titre ; les bordures de
        redimensionnement sont invisibles), connu avant l'affichage une fois la fenêtre native créée. Nul hors écran."""
        self.winId()  # crée la fenêtre native sans l'afficher
        handle = self.windowHandle()
        return handle.frameMargins() if handle is not None else QMargins()

    def save_window_state(self) -> None:
        """Géométrie (état maximisé compris) et séparateurs, dans la méta `ui:…` : à la fermeture, qu'elle parte dans
        la zone de notification ou quitte Emerit. Un séparateur jamais affiché de la session (page « Ton bilan » pas
        ouverte) garde la position déjà mémorisée. Sans base (premier lancement raté), rien ne se mémorise."""
        try:
            self._persist(GEOMETRY_KEY, base64.b64encode(bytes(self.saveGeometry().data())).decode("ascii"))
            states = self._stored_splitters()
            for name, splitter in self.splitters.items():
                state = self._splitter_memory(splitter) if name in self._shown_splitters else None
                if state is not None:
                    states[name] = base64.b64encode(state).decode("ascii")
            # l'écran Ici garde aussi son partage de fenêtre étroite, E au-dessus des documents
            narrow = self._here_narrow_memory() if "here" in self._shown_splitters else None
            if narrow is not None:
                states[HERE_NARROW_KEY] = base64.b64encode(narrow).decode("ascii")
            self._persist(SPLITTERS_KEY, json.dumps(states, sort_keys=True))
        except Exception:  # noqa: BLE001 - fermer la fenêtre ne doit jamais échouer pour une préférence
            log.debug("géométrie de la fenêtre non mémorisée", exc_info=True)

    def restore_window_state(self) -> None:
        """Au lancement, avant d'afficher la fenêtre : la géométrie et les séparateurs de la dernière fermeture, sinon
        une taille raisonnable centrée ; dans les deux cas la fenêtre tient entière, cadre compris, sur un écran
        présent (celui d'un second écran débranché, ou d'un écran plus grand, ne compte plus). Une méta illisible ou
        tronquée est ignorée. La fenêtre ne descend pas sous ce que son contenu demande, sauf sur un écran plus étroit
        que lui : elle y tient alors entière (`_fit_minimum`)."""
        areas = self._screen_areas()
        if not areas:
            return
        self._frame = self._frame_margins()
        data = _decode_state(self._ui_state(GEOMETRY_KEY))
        if data is not None and geometry_blob_ok(data) and self.restoreGeometry(QByteArray(data)):
            maximized = self.isMaximized()
            current = self.normalGeometry() if maximized and self.normalGeometry().isValid() else self.geometry()
            self._fit_minimum(screen_for(current, areas))
            fitted = fit_rect(current, areas, self.minimumSize().expandedTo(self.minimumSizeHint()), self._frame)
            if fitted != current:
                if maximized:
                    # la géométrie normale d'abord, puis l'état : la fenêtre s'agrandit sur l'écran qui la montre
                    self.setWindowState(Qt.WindowState.WindowNoState)
                    self.setGeometry(fitted)
                    self.setWindowState(Qt.WindowState.WindowMaximized)
                else:
                    self.setGeometry(fitted)
        else:
            self._fit_minimum(areas[0])
            minimum = self.minimumSize().expandedTo(self.minimumSizeHint())
            self.setGeometry(initial_rect(areas[0], minimum, frame=self._frame))
        self._restore_splitters()

    def _fit_minimum(self, area: QRect) -> None:
        """Aucune largeur minimale imposée (le contenu décide, environ 950 px) ; sur un écran plus étroit que le
        contenu, la zone client de l'écran devient le minimum, pour que la fenêtre y tienne entière."""
        room = client_area(area, self._frame).width()
        self.setMinimumWidth(room if self.minimumSizeHint().width() > room else 0)

    def _stored_splitters(self) -> dict[str, str]:
        """Les états de séparateurs mémorisés (nom → base64) ; une méta illisible ne compte pas."""
        stored = self._ui_state(SPLITTERS_KEY)
        if not stored:
            return {}
        try:
            states = json.loads(stored)
        except ValueError:
            return {}
        if not isinstance(states, dict):
            return {}
        return {str(name): value for name, value in states.items() if isinstance(value, str)}

    def _splitter_memory(self, splitter: QSplitter) -> bytes | None:
        """Ce qu'un séparateur laisse à mémoriser : son état ; pour celui de l'écran Ici, toujours son partage en
        colonnes (fenêtre large), celui qu'il garde pendant que « À faire ici » est au-dessus des documents."""
        if splitter is self.here.here_splitter and splitter.orientation() == Qt.Orientation.Vertical:
            kept = self.here._here_wide_state
            return _state_to_keep(bytes(kept.data())) if kept is not None else None
        return _splitter_state(splitter)

    def _here_narrow_memory(self) -> bytes | None:
        """Le partage de l'écran Ici en fenêtre étroite (E au-dessus des documents), à l'écran ou gardé ; seulement
        celui que tu as posé : sinon E suit son contenu."""
        splitter = self.here.here_splitter
        if splitter.orientation() == Qt.Orientation.Vertical:
            return _splitter_state(splitter) if self.here._here_narrow_moved else None
        kept = self.here._here_narrow_state
        return _state_to_keep(bytes(kept.data())) if kept is not None else None

    def _restore_splitters(self) -> None:
        states = self._stored_splitters()
        if "sheet_powerplay" not in states and "strategy_detail" in states:
            # la fiche de l'écran Stratégie a laissé sa place à la facette « Powerplay et BGS »
            states["sheet_powerplay"] = states["strategy_detail"]
        for name, splitter in self.splitters.items():
            data = _decode_state(states.get(name))
            if data is not None and splitter.restoreState(QByteArray(data)):  # un état illisible est refusé par Qt
                self.restored_splitters.add(name)
        narrow = _decode_state(states.get(HERE_NARROW_KEY))
        if narrow is not None:
            self.here._here_narrow_state = QByteArray(narrow)
        # l'état restauré de l'écran Ici est celui des colonnes : sous HERE_STACK_WIDTH, E repasse au-dessus, avec son
        # partage de fenêtre étroite
        self.here._arrange_here()

    # --- écran d'ouverture (décision 14) ---------------------------------------------------------------------

    def opening_screen(self) -> str:
        """« guide » si une session de jeu est en cours, sinon « strategy » (`present.opening_screen`), jugé à l'instant
        de l'ouverture : sans nouvel événement de journal, une réévaluation rend le même écran, l'horloge seule ne le
        change pas."""
        moment = self._opening_at or self.engine.clock()
        return present.opening_screen(self.engine.live.snapshot(moment), moment)

    def start_opening(self, *, first_launch: bool = False, opening: str | None = None) -> None:
        """Au lancement : « Ici » si une session de jeu est en cours, sinon « Stratégie › Maintenant », jamais le
        dernier écran utilisé ; au premier lancement, l'accueil puis « Ici ».

        L'écran peut changer une seule fois, dans les trente premières secondes, si tu n'as rien touché entre-temps
        (souris, barre de titre comprise, clavier, molette, fermeture) : chaque lot de journaux arrivé (rattrapage du
        démarrage, jeu lancé après Emerit) le fait réévaluer à la fin de sa rafale, et l'échéance des trente secondes
        le fait une dernière fois. Ensuite Emerit ne change plus d'écran de lui-même."""
        if first_launch and hasattr(self.guide_page, "welcome_power"):
            self._onboarding_power = not bool(self.engine.power)
            self.guide_page.welcome_power.setVisible(self._onboarding_power)
        if opening is not None:
            if type(opening) is not str or opening not in OPENING_ACTIONS:
                raise ValueError("Unknown opening action")
            self._close_opening()
            if opening == "here":
                self.tabs.setCurrentWidget(self.guide_page)
            elif opening == "destinations":
                self.tabs.setCurrentWidget(self.candidates_page)
                if first_launch and hasattr(self, "first_destination_button"):
                    self._onboarding_destinations = True
                    self._show_first_destination()
            else:
                self.show_settings("discord")
            return
        self._opening_at = self.engine.clock()
        if first_launch:
            self.tabs.setCurrentWidget(self.guide_page)
            return
        self._opening_choice = self._show_opening(self.opening_screen())
        self._opening_open = True
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self._opening_deadline.start(OPENING_RECHECK_SECONDS * 1000)

    def _show_opening(self, screen: str) -> str:
        if screen == "guide":
            self.tabs.setCurrentWidget(self.guide_page)
        else:
            self.strategy_page.show_dashboard()  # « Maintenant » : la page principale de Stratégie
            self.tabs.setCurrentWidget(self.strategy_page)
        return screen

    def _recheck_opening(self, final: bool = False) -> None:
        """Une réévaluation : après un lot de journaux ou, `final`, à l'échéance des trente secondes. L'écran ne change
        qu'une fois ; tant qu'elle rend le même, l'ouverture reste ouverte jusqu'à l'échéance."""
        if not self._opening_open:
            return
        screen = self.opening_screen()
        if screen != self._opening_choice:
            self._close_opening()
            self._show_opening(screen)
        elif final:
            self._close_opening()

    def _close_opening(self) -> None:
        """Plus aucune bascule d'écran automatique, jamais."""
        self._opening_open = False
        self._opening_deadline.stop()
        self._opening_settle.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - API Qt
        if (
            event.type() == QEvent.Type.Paint
            and hasattr(self, "candidates_table")
            and (watched is self.candidates_table.viewport() or watched is getattr(self, "destinations_empty", None))
        ):
            self._trace_destination_content(watched)
        if watched is getattr(self, "candidates_rank_page", None) and event.type() == QEvent.Type.Hide:
            self._retire_ranking_choices()
        if watched is getattr(self, "rules_page", None):
            if event.type() == QEvent.Type.Hide:
                self._sync_rules_interest(hidden=True)
            elif event.type() == QEvent.Type.Show:
                self._sync_rules_interest()
        if self._opening_open and event.type() in OPENING_GESTURES:
            self._close_opening()  # tu as la main : l'écran ne change plus sous tes yeux
        elif event.type() == QEvent.Type.Resize and watched is self.candidates_table.viewport():
            if event.size().width() != event.oldSize().width():  # une barre de défilement horizontale ne compte pas
                self._schedule_column_fit()
        elif event.type() == QEvent.Type.Show and isinstance(watched, QSplitter):
            self._shown_splitters.update(name for name, splitter in self.splitters.items() if splitter is watched)
        elif event.type() == QEvent.Type.FocusOut and watched is getattr(self, "auto_fixed_edit", None):
            self._fixed_left(event.reason())
        return super().eventFilter(watched, event)

    def _detach_back_filter(self) -> None:
        """Retire this window's application filter without changing tray visibility."""
        if self._back_filter_installed:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self._back_filter)
            self._back_filter_installed = False

    def _sheet_window_visibility_changed(self, visible: bool) -> None:
        if self._sheet_reads_suspended == (not visible):
            return
        self._sheet_reads_suspended = not visible
        if visible:
            QTimer.singleShot(0, self, self._resume_window_sheet)

    def _resume_window_sheet(self) -> None:
        if self._sheet_reads_suspended or self.quitting or not self.isVisible() or self.isMinimized():
            return
        for current in tab_workspace.pages(self.tabs):
            if current in self.sheets:
                current.resume_window_reads()

    def _resume_destination_page(self) -> None:
        if not getattr(self, "_resume_destinations", False) or not self.isVisible() or self.isMinimized():
            return
        self._resume_destinations = False
        if (
            self._local_stopping
            or self.quitting
            or not tab_workspace.exposed(self.tabs, self.candidates_page)
            or self.destinations_stack.currentWidget() is not self.candidates_rank_page
        ):
            return
        # Qt can deliver another spontaneous hide/show while the restoration read is running.
        # Its result still passes the ordinary epoch, departure and filter checks on receipt.
        if self._page_table_inflight is None or self._ranking_choices_due:
            self._refresh_returned_ranking()

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if hasattr(self, "sheets"):
                self._sheet_window_visibility_changed(self.isVisible() and not self.isMinimized())
            if page := getattr(self, "strategy_page", None):
                page.window_visibility_changed(self.isVisible() and not self.isMinimized())
            self._sync_deferred_settings()
            if visit := getattr(self, "_navigation_visit", None):
                visit.window_visible(self.isVisible() and not self.isMinimized())
            if self.isMinimized():
                self._retire_ranking_choices()
                self._resume_destinations = True
            elif getattr(self, "_resume_destinations", False):
                QTimer.singleShot(0, self, self._resume_destination_page)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        """Restore mouse-back routing when a retained window is shown again."""
        app = QApplication.instance()
        if app is not None and not self._back_filter_installed:
            app.installEventFilter(self._back_filter)
            self._back_filter_installed = True
        super().showEvent(event)
        if page := getattr(self, "strategy_page", None):
            page.window_visibility_changed(not self.isMinimized())
        self._sync_deferred_settings()
        if hasattr(self, "sheets"):
            self._sheet_window_visibility_changed(not self.isMinimized())
            self._trace_screen_selection()
            if visit := self._navigation_visit:
                visit.window_visible(not self.isMinimized())
        if getattr(self, "_resume_destinations", False) and not self.isMinimized():
            QTimer.singleShot(0, self, self._resume_destination_page)
        self._sync_rules_interest()
        self._sync_recognised_commander_visibility()
        self._sync_database_file_size_visibility()
        self._sync_journal_file_count_visibility()
        self._render_data_locations()
        self._sync_faction_preview()
        self._sync_session_configuration()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        """Invalidate this exposure while retaining ownership of any in-flight read."""
        self._resume_destinations = True
        if hasattr(self, "sheets"):
            self._sheet_window_visibility_changed(False)
        if page := getattr(self, "strategy_page", None):
            page.window_visibility_changed(False)
        if visit := getattr(self, "_navigation_visit", None):
            visit.window_visible(False)
        self._sync_rules_interest(hidden=True)
        self._sync_database_file_size_visibility(hidden=True)
        self._sync_journal_file_count_visibility(hidden=True)
        self._sync_recognised_commander_visibility(hidden=True)
        self._sync_faction_preview(hidden=True)
        self._sync_session_configuration(hidden=True)
        super().hideEvent(event)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - API Qt
        self._sync_rules_interest(hidden=True)
        self._sync_faction_preview(hidden=True)
        self._sync_database_file_size_visibility(hidden=True)
        self._sync_journal_file_count_visibility(hidden=True)
        self._sync_recognised_commander_visibility(hidden=True)
        self._close_opening()
        self.save_window_state()
        if not self.quitting:
            event.ignore()
            self.quit()
            return
        self._detach_back_filter()
        event.accept()


def _splitter_state(splitter: QSplitter) -> bytes | None:
    """L'état d'un séparateur à mémoriser, ou None s'il ne veut rien dire (`_state_to_keep`)."""
    return _state_to_keep(bytes(splitter.saveState().data()))


def _state_to_keep(state: bytes) -> bytes | None:
    """Un état de séparateur (`saveState`), ou None s'il ne veut rien dire. `saveState` garde la taille d'un panneau
    caché après avoir été posé (l'aperçu de « Ton bilan » quand tu fermes depuis une autre page) ; un panneau jamais
    posé (seule une autre page « Tout voir » ouverte) y figure à -1 et reviendrait écrasé à quelques pixels. Format de
    Qt : nombre magique, version, puis la liste des tailles (entiers gros-boutiens)."""
    try:
        _magic, _version, count = struct.unpack_from(">iii", state)
        sizes = struct.unpack_from(f">{count}i", state, 12)
    except struct.error:
        return None
    if not any(size > 0 for size in sizes) or any(size < 0 for size in sizes):
        return None
    return state


def _whole_ly(value: float | None) -> float:
    """Une distance mémorisée pour un filtre en années-lumière entières : arrondie au-dessus, pour que le filtre ne se
    resserre jamais et qu'une distance sous 1 AL ne tombe pas à 0, la valeur « toutes »."""
    return float(math.ceil(value)) if value and value > 0 else 0.0


def _decode_state(value: Any) -> bytes | None:
    """Une géométrie ou un état de séparateur mémorisé en base64 ; None s'il manque ou s'il est illisible."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return base64.b64decode(value.encode("ascii"), validate=True) or None
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None


def _raise_existing_window() -> bool:
    """Ramène la fenêtre Emerit déjà ouverte au premier plan (Windows seulement) ; vrai si elle a été trouvée."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.FindWindowW(None, f"Emerit {__version__}")
        if not hwnd:
            return False
        # SW_RESTORE pour une fenêtre réduite ; sinon SW_SHOW, qui la réaffiche telle qu'elle était (SW_RESTORE rendait
        # sa taille normale à une fenêtre agrandie cachée dans la zone de notification)
        user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:  # noqa: BLE001 - au pire, la boîte de dialogue prend le relais
        return False


def _with_chosen_journal_dir(
    settings: Settings, *, received: Callable[[profile.JournalSelection], None] | None = None
) -> Settings:
    """`settings` avec le dossier des journaux choisi dans la fenêtre (Réglages, méta `ui:journal_dir`), lu avant le
    moteur ; tel quel sans base, sans choix, ou si le dossier choisi ne convient plus."""
    if not settings.db_path.is_file():
        return settings
    try:
        conn = db.connect_readonly(settings.db_path)
    except Exception:  # noqa: BLE001 - une base illisible ne bloque pas l'ouverture
        return settings
    try:
        return profile.with_journal_dir(settings, conn, received=received)
    except Exception:  # noqa: BLE001
        return settings
    finally:
        conn.close()


def _stored_language(settings: Settings) -> str | None:
    """La langue choisie dans Réglages (méta `ui:language`), lue avant le moteur ; None sans base ou sans choix."""
    if not settings.db_path.is_file():
        return None
    try:
        conn = db.connect_readonly(settings.db_path)
    except Exception:  # noqa: BLE001 - une base illisible ne bloque pas l'ouverture
        return None
    try:
        return repo.get_meta(conn, f"ui:{i18n.LANGUAGE_KEY}")
    except Exception:  # noqa: BLE001
        return None
    finally:
        conn.close()


def run_ui(
    settings: Settings,
    *,
    enable_eddn: bool = True,
    enable_journal: bool = True,
    smoke: float | None = None,
    chosen_journal_dir: bool = True,
    prepare_session: Callable[[Settings], Settings] | None = None,
) -> int:
    """Run the window and engine until shutdown; smoke exits after N real seconds.

    Smoke uses the synthetic baseline's fixed UTC business clock before engine
    construction. Operational timestamps and Qt's shutdown timer remain real.
    Normal startup keeps the engine's default clock.

    A chosen journal folder from Settings overrides configuration unless the
    command line supplied one. Offscreen rendering must still be requested with
    QT_QPA_PLATFORM=offscreen; smoke does not choose a Qt platform.
    """

    def smoke_clock() -> datetime:
        return datetime(2026, 9, 14, 20, tzinfo=UTC)

    if not restart.wait_for_previous():
        _report_startup_failure(tr("L'ancienne instance d'Emerit ne s'est pas arrêtée. Redémarre-la manuellement."))
        return 1

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Emerit")
    app.setQuitOnLastWindowClosed(False)
    other = lock.other_app(settings.data_dir)
    if other is not None:
        log.info("Emerit est déjà ouvert (processus %s) : cette instance s'efface", other.get("pid"))
        if not _raise_existing_window() and smoke is None:
            i18n.install(i18n.choose(None))
            QMessageBox.information(
                None,
                tr("Emerit"),
                tr("Emerit est déjà ouvert (processus {0}) : regarde la zone de notification.").format(
                    other.get("pid")
                ),
            )
        return 0

    from emerit import automatic_update, startup_preferences

    settings = startup_preferences.for_launch(settings)
    if smoke is None and automatic_update.launch_ready(settings):
        return 0
    if prepare_session is not None:
        settings = prepare_session(settings)
    journal_selection = None

    def receive_journal_selection(selection: profile.JournalSelection) -> None:
        nonlocal journal_selection
        if type(selection) is profile.JournalSelection:
            journal_selection = selection

    if chosen_journal_dir:
        settings = _with_chosen_journal_dir(settings, received=receive_journal_selection)
    i18n.install(i18n.choose(_stored_language(settings)))  # avant le moindre libellé (D167)
    startup = None
    startup_outcome = None
    opening = None
    if smoke is None:
        startup = welcome_qt.FirstLaunchSession(settings, journal_choice_allowed=chosen_journal_dir)
        try:
            startup_outcome = welcome_qt.run_first_launch(settings, session=startup)
        except BaseException:  # Release this startup's resources even on interruption.
            startup.close()
            raise
        opening = getattr(startup_outcome, "opening", None)
        if opening is not None and (
            startup_outcome.kind != "saved" or type(opening) is not str or opening not in OPENING_ACTIONS
        ):
            startup.close()
            QMessageBox.critical(None, tr("Emerit"), tr("Impossible de terminer cette opération. Ferme Emerit."))
            return 1
        if startup_outcome.kind == "close":
            startup.close()
            return 1
        if startup_outcome.kind == "saved":
            effective = getattr(startup_outcome, "effective_settings", None)
            if (
                type(effective) is not Settings
                or replace(effective, journal_dir=settings.journal_dir) != settings
                or (not chosen_journal_dir and effective.journal_dir != settings.journal_dir)
            ):
                startup.close()
                QMessageBox.critical(None, tr("Emerit"), tr("Impossible de terminer cette opération. Ferme Emerit."))
                return 1
            settings = effective
            received = getattr(startup_outcome, "journal_selection", None)
            if type(received) is profile.JournalSelection and received.settings is settings:
                journal_selection = received
    source_options = (
        {"journal_selection": journal_selection}
        if type(journal_selection) is profile.JournalSelection and journal_selection.settings is settings
        else {}
    )
    try:
        engine = AppEngine(
            settings,
            enable_journal=enable_journal,
            enable_eddn=enable_eddn,
            clock=smoke_clock if smoke is not None else None,
            background_writes=True,
            **source_options,
        )
    except BaseException:
        if startup is not None:
            startup.close()
        raise
    try:
        engine.start()
    except BaseException as exc:
        if startup is not None:
            startup.close()
        if not isinstance(exc, Exception):
            raise
        log.exception("démarrage impossible")
        if smoke is None:
            QMessageBox.critical(None, tr("Emerit"), tr("Démarrage impossible :") + chr(10) * 2 + i18n.reason(exc))
        return 1
    if startup is not None:
        try:
            startup.close()  # The real engine now owns its own database lease.
        except Exception:  # noqa: BLE001 - do not keep a failed handoff running
            engine.stop()
            log.exception("démarrage impossible")
            QMessageBox.critical(None, tr("Emerit"), tr("Impossible de terminer cette opération. Ferme Emerit."))
            return 1
    window = MainWindow(engine, settings, background_views=True, journal_choice_allowed=chosen_journal_dir)
    window.restore_window_state()  # géométrie et séparateurs de la dernière fermeture (décision 12)
    window.show()
    # premier lancement : confirmer la puissance, saisir l'escadron (D163), puis l'écran Ici (décision 14)
    welcome_presented = startup_outcome is not None and startup_outcome.kind in {"saved", "later"}
    first_launch = smoke is None and (welcome_presented or welcome_qt.should_welcome(engine))
    # l'écran d'ouverture (décision 14) d'abord : c'est lui qui se calcule en premier dans le fil des vues
    if opening is None:
        window.start_opening(first_launch=first_launch)
    else:
        window.start_opening(first_launch=first_launch, opening=opening)
    shutdown_connection = app.aboutToQuit.connect(window.save_before_quit)  # fin de session Windows comprise
    try:
        window.here.refresh_guide()
        window.refresh_activity()
        window.refresh_context(names=True)  # le bandeau de contexte, et la liste des systèmes de sa recherche
        if smoke is not None:
            QTimer.singleShot(int(smoke * 1000), window.quit)
        elif first_launch and not welcome_presented:
            QTimer.singleShot(0, window.welcome)
        app.exec()
    finally:
        QObject.disconnect(shutdown_connection)
        dialog = getattr(window, "_revisit_dialog", None)
        if dialog is not None:
            dialog.finish_owned_work()
        window._detach_back_filter()
        engine.unsubscribe(window.listener)
        window.timer.stop()
        window.stop_views()
        engine.stop()
    if getattr(window, "_restart_requested", False):
        try:
            restart.launch()
        except OSError:
            log.exception("redémarrage impossible")
            QMessageBox.critical(None, tr("Emerit"), tr("Redémarrage impossible. Relance Emerit manuellement."))
            return 1
    return 0


def _report_startup_failure(text: str, log_dir: Path | None = None) -> None:
    """Écrit l'erreur dans un fichier et l'affiche dans une boîte de dialogue si Qt le permet."""
    log.error("démarrage impossible : %s", text)
    if log_dir is not None:
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "crash.log").write_text(text, encoding="utf-8")
        except OSError:
            pass
    if sys.stderr is not None:
        print(text, file=sys.stderr)
    try:
        app = QApplication.instance() or QApplication(sys.argv[:1])
        QMessageBox.critical(None, tr("Emerit"), tr("Démarrage impossible :") + chr(10) * 2 + text[-1500:])
        del app
    except Exception:  # noqa: BLE001 - dernier recours, rien d'autre à faire
        pass


def main(argv: list[str] | None = None) -> int:
    """Point d'entrée de `emerit-ui` et de l'exécutable empaqueté."""
    from emerit.cli import settings_from_args
    from emerit.config import LOG_LEVELS, ConfigError
    from emerit.logging_setup import configure_logging

    parser = argparse.ArgumentParser(prog="emerit-ui", description="Emerit : application de bureau")
    parser.add_argument("--env-file")
    parser.add_argument("--no-env-file", action="store_true")
    parser.add_argument("--data-dir")
    parser.add_argument("--journal-dir")
    parser.add_argument("--log-level", choices=LOG_LEVELS)
    parser.add_argument("--no-eddn", action="store_true")
    parser.add_argument("--no-journal", action="store_true")
    parser.add_argument("--smoke", type=float, metavar="S")
    args = parser.parse_args(argv)
    args.no_backfill = False
    args.reference = None
    args.radius = None

    def prepare_session(effective: Settings) -> Settings:
        configure_logging(effective.log_level, effective.log_dir)
        return effective

    settings = None
    try:
        settings = settings_from_args(args)
        return run_ui(
            settings,
            enable_eddn=not args.no_eddn,
            enable_journal=not args.no_journal,
            smoke=args.smoke,
            chosen_journal_dir=args.journal_dir is None,  # un dossier donné sur la ligne de commande l'emporte
            prepare_session=prepare_session,
        )
    except ConfigError as exc:
        _report_startup_failure(f"configuration invalide : {exc}")
        return 2
    except Exception:  # noqa: BLE001 - sans console, une erreur non rattrapée serait invisible
        _report_startup_failure(traceback.format_exc(), settings.log_dir if settings else None)
        return 1


if __name__ == "__main__":
    sys.exit(main())
