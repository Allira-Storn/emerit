# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Emerit contributors
# Additional terms (GPL-3 section 7, names Emerit and Allira): see LICENSE
"""La fiche d'un système : les zones de l'écran Ici, A
l'en-tête, B le bandeau de verdict, C « Ton bilan ici », D les relevés, E « À faire ici », F les documents. La fenêtre
en garde une instance, `MainWindow.here`, liée à ta position ou au système consulté. Ce qui appartient à la fenêtre (sa
pile d'écrans, sa barre d'état, les vues calculées hors de l'interface, la navigation, les filtres des Destinations) se
lit par `self.main`. Les widgets et les méthodes gardent les noms de l'écran Ici d'avant la fiche unique (`here_*`,
`guide_*`, `verdict_*`) : les tests, les séparateurs et les réglages mémorisés les citent."""

from __future__ import annotations

import html
import logging
import threading
import time
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import shiboken6
from PySide6.QtCore import QByteArray, QCoreApplication, QEvent, QObject, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QColor, QKeyEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTabBar,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import (
    activity_scenario_present,
    activity_scenarios,
    applied_rules,
    bgs_goals,
    combat_present,
    contribution,
    ground,
    i18n,
    local_activity_present,
    market_selection,
    observed_activity,
    powerplay,
    rank_prose,
    rare_circuits,
    rare_local,
    share,
    sheet,
    ship_role_reader,
    strategy,
    terms,
)
from emerit import candidates as candidate_engine
from emerit import guide as surface_guide
from emerit.app import (
    activity_reading_qt,
    activity_rule_links,
    activity_scenarios_qt,
    focus_qt,
    frame_view,
    ground_qt,
    guide_qt,
    here_qt,
    markets_view,
    navigation_trace,
    pins_qt,
    powerplay_qt,
    present,
    rare_circuit_qt,
    sheet_cache,
    ship_role_view,
    squad_qt,
    strategy_qt,
    theme,
    track_qt,
    track_view,
)
from emerit.app.engine import (
    ROLE_RETRY_SECONDS,
    AdviceFleetReadInvalidated,
    RoleContextChanged,
    RoleReadBusy,
    optional_ranking_read,
    role_read_detail,
)
from emerit.app.fit import (
    NO_LOSS_WIDTH,
    ElidedLabel,
    FlowLayout,
    WrappingWidget,
    fit_contents,
    hide_hairline_scroll,
    install_text_tips,
    rich,
    term_tips,
)
from emerit.app.jobs import RoleRetryPending
from emerit.app.markets_qt import MarketsPanel
from emerit.app.tab_workspace import exposed
from emerit.i18n import N_, ntr, tr
from emerit.msg import say
from emerit.rules import PENALTY_LEVELS
from emerit.strategy import TARGET_LABELS, TARGET_MARKS

if TYPE_CHECKING:
    from datetime import datetime

    from emerit.app.qt import MainWindow

log = logging.getLogger(__name__)

_role_retry_log_clock = time.monotonic
_role_retry_log_lock = threading.Lock()
_role_retry_log_last: dict[str, float] = {}
_ROLE_RETRY_REASONS = {
    "Reader snapshot predates the received role context": "old_snapshot",
    "Role receipt changed during input capture": "capture_superseded",
    "Role receipt changed during fresh verification": "verification_superseded",
    "Committed role inputs differ from the RAM receipt": "inputs_changed",
    "Committed role inputs changed during calculation": "inputs_changed",
    "Role receipt changed during calculation": "receipt_changed",
}


def _log_role_retry(error: Exception) -> None:
    """Record only a closed reason, at most once per minute per kind."""
    try:
        if isinstance(error, RoleContextChanged):
            reason = (
                _ROLE_RETRY_REASONS.get(error.args[0], "context_changed")
                if len(error.args) == 1 and type(error.args[0]) is str
                else "context_changed"
            )
        else:
            reason = role_read_detail(error)
        now = _role_retry_log_clock()
        with _role_retry_log_lock:
            last = _role_retry_log_last.get(reason)
            if last is not None and now - last < 60:
                return
            _role_retry_log_last[reason] = now
        log.warning("System sheet waiting for role context: %s", reason)
    except BaseException:  # noqa: BLE001 - diagnostics must never affect the sheet
        pass


def _same_personal_sale_identity(received: Any, expected: Any) -> bool:
    """Compare native sale identities without bool/int coercion."""
    if not isinstance(received, Mapping) or not isinstance(expected, Mapping):
        return False
    keys = ("sale_event_id", "market_id", "commodity")
    return (
        set(received) == set(keys)
        and all(type(received.get(key)) is int and received[key] == expected.get(key) for key in keys[:2])
        and type(received.get("commodity")) is str
        and received["commodity"] == expected.get("commodity")
    )


RIGS_MS = 1000  # la portée des foreuses du bandeau suit ta position, à la seconde (D229)
HERE_AFTER_JOURNALS = 30.0  # l'encadré « Ton bilan ici » se recalcule tant après des journaux (D171)
POWERPLAY_REFRESH_SECONDS = 60.0  # Re-read committed facts locally, including EDDN without a UI event.
COMBAT_REFRESH_SECONDS = 60.0
# « Ton bilan ici » à côté du bandeau de verdict : assez large pour ses deux lignes courtes, jamais plus que le tiers
# d'un écran de 1280 ; le bandeau prend le reste
RECAP_MIN_WIDTH = 260
RECAP_MAX_WIDTH = 420
HOLD_GAUGE_WIDTH = 120  # la jauge de soute du bandeau : un repère, les tonnes sont écrites à côté
HERE_GAUGE_MAX_WIDTH = 760  # la jauge Powerplay du bandeau : assez large pour ses repères, jamais toute la largeur
# « Voir {destination} » de « Mieux ailleurs » : au-delà, le nom se coupe par « … » (entier dans l'infobulle)
ELSEWHERE_NAME_WIDTH = 190
# la ligne « Relevés » garde ouverts les trois jours les plus récents de la cible du jour (aujourd'hui compris) et ceux
# où il y a à décider ; les autres se replient, comme dans la fiche
HERE_FOCUS_DAYS = focus_qt.RECENT_DAYS
# « À faire ici » : une colonne de cette largeur à gauche des documents (proposition, section 4.2) ; sous
# HERE_STACK_WIDTH de large (une moitié d'écran de 1920), elle passe au-dessus d'eux, à la hauteur de son contenu, au
# plus cette part de la hauteur, et ses lignes restent bornées à HERE_TASKS_BOUNDED (qui agit reste près du libellé)
HERE_TASKS_WIDTH = 340
HERE_STACK_WIDTH = 1100
HERE_STACKED_SHARE = 0.38
HERE_TASKS_BOUNDED = 620
# Show the new system name immediately and reserve the loading indicator’s space.
LOADING_WORDS = N_("Calcul de la fiche de {0}…")
BUSY_HEIGHT = 3
CACHE_CURRENT_WORDS = N_("Données conservées · actualité inconnue · actualisation locale en cours")
CACHE_FAILED_WORDS = N_("Données conservées · actualité inconnue · actualisation locale impossible")
HERE_FACET_KEY = "here_facet"  # méta `ui:` : la facette de la fiche d'Ici, « Quoi faire » au départ


def _received_header_identity(
    target: tuple[int, str | None] | None,
    header: Mapping[str, Any],
    guide: Mapping[str, Any] | None,
    snapshot: Mapping[str, Any],
) -> tuple[int, str] | None:
    """Admit only a displayed name whose source belongs to the requested address."""
    if target is None:
        return None
    address = target[0]
    shown = header.get("name")
    if not isinstance(shown, str) or not shown.strip():
        return None
    names = []
    if guide and guide.get("system_address") == address:
        guide_name = guide.get("system_name")
        if guide_name != str(address) or target[1] == guide_name:
            names.append(guide_name)
        candidate = guide.get("candidate")
        if isinstance(candidate, Mapping) and candidate.get("system_address", address) == address:
            candidate_name = candidate.get("system_name")
            if candidate_name != str(address) or target[1] == candidate_name:
                names.append(candidate_name)
    if snapshot.get("system_address") == address:
        names.append(snapshot.get("star_system"))
    if any(isinstance(name, str) and name.strip() and name == shown for name in names):
        return address, shown
    return None


def _defer_window_read(sheet: SystemSheet, component: str) -> bool:
    """Remember which display needs fresh data, without capturing a departed system or starting a reader."""
    due = getattr(sheet, "_window_reads_due", None)
    if due is None:
        return False
    if getattr(sheet.main, "_sheet_reads_suspended", False) or (
        component in due and not exposed(sheet.main.tabs, sheet)
    ):
        due.add(component)
        return True
    due.discard(component)
    return False


def key_is_here(sheet: Any) -> bool:
    """La fiche est-elle Ici, celle qui suit ta position ?"""
    return getattr(sheet, "key", "here") == "here"


def _pins(main: Any) -> pins_qt.PinnedSheets | None:
    """Les fiches épinglées de la fenêtre (D221) ; None tant que la barre des écrans n'est pas construite (la fenêtre
    construit ses fiches avant elle)."""
    return getattr(main, "pins", None)


HERE_ORIENTED_KEY = "here_oriented"  # méta `ui:` : un système a été suivi, l'orientation du premier lancement est finie
READINGS_CLOSED, READINGS_OPEN = "▸ {0}", "▾ {0}"  # la ligne « Relevés », repliée ou dépliée


@dataclass(frozen=True, slots=True)
class _BgsConsignesReply:
    """Correlate a single-owner document projection and failures with its request."""

    capture: bgs_goals.RequestContext
    document: sheet.Document | None = None
    html: str = ""
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _LocalConsignesProjection:
    """One accepted presentation; its native capture never enters the value cache."""

    capture: tuple[Any, ...]
    document: sheet.Document | None
    html: str
    failed: bool = False


@dataclass(frozen=True, slots=True)
class _HistoricalGuide:
    requested: sheet_cache.ProjectionKey
    source: sheet_cache.ProjectionKey
    admission: tuple[Any, ...]
    revision: int
    source_revision: tuple[int, ...]
    navigation: int
    history_deferred: bool
    before_mining: bool = False
    system_name: str | None = None


@dataclass(frozen=True, slots=True)
class _RareActivityDisplay:
    """One admitted local reading, detached from all calculation inputs."""

    owner: tuple[Any, ...]
    ship_key: tuple[Any, ...] | None
    travel_signature: str | None
    active: bool
    fleet_revision: int
    at: str
    cells: tuple[str, ...]
    detail: tuple[tuple[str, str], ...]
    rows: tuple[tuple[str, ...], ...]
    full_detail: tuple[tuple[str, str], ...]
    table_context: tuple[tuple[Any, ...], tuple[Any, ...]] | None
    role_owner: tuple[Any, ...] | None = None


class _BasketDetailsButton(QToolButton):
    """Activate the actual historical-proof button with either Enter key."""

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        super().keyPressEvent(event)


@dataclass(slots=True)
class _BasketRestorePlan:
    """One native reading destination, never a cached command or a revived callback."""

    owner: Any
    view: Any
    document: Any
    area: tuple[Any, ...]
    capture: tuple[Any, ...]
    position: int
    selection: tuple[int, int]
    anchor: str | None = None
    pending: bool = True
    replacement: bool = False
    armed: bool = True

    def run(self, *, deferred: bool) -> None:
        owner = self.owner
        if not shiboken6.isValid(owner) or not shiboken6.isValid(self.view):
            return
        if not owner._local_basket_plan_current(self):
            return
        if self.anchor is not None:
            self.view.scrollToAnchor(self.anchor)
        else:
            bar = self.view.verticalScrollBar()
            bar.setValue(min(self.position, bar.maximum()))
            if max(self.selection) < self.view.document().characterCount():
                cursor = self.view.textCursor()
                cursor.setPosition(self.selection[0])
                cursor.setPosition(self.selection[1], cursor.MoveMode.KeepAnchor)
                self.view.setTextCursor(cursor)
                bar.setValue(min(self.position, bar.maximum()))
        if deferred:
            self.pending = False


_OUTER_RESTORE_FINISHED = QEvent.Type(QEvent.registerEventType())


class _OuterReadingRestore(QObject):
    """Keep one activation's outer target until its bounded layout transaction ends."""

    def __init__(self, owner: Any, target: int, compatible: Any) -> None:
        super().__init__(owner)
        self.owner, self.target, self.compatible = owner, target, compatible
        self.active = True
        self._posted = False
        self.bar = owner._guide_scroll.verticalScrollBar()
        self._maximum = self.bar.maximum()
        self._connection = self.bar.rangeChanged.connect(self._range_changed)
        self.app = QApplication.instance()
        self.app.installEventFilter(self)

    def current(self) -> bool:
        return (
            self.active
            and shiboken6.isValid(self.owner)
            and self.owner._cache_outer_restore is self
            and self.compatible()
        )

    def cancel(self) -> None:
        if not self.active:
            return
        self.active = False
        if self._connection is not None:
            QObject.disconnect(self._connection)
            self._connection = None
        self.app.removeEventFilter(self)
        if self.owner._cache_outer_restore is self:
            self.owner._cache_outer_restore = None
        self.deleteLater()

    def apply(self) -> None:
        if not self.current():
            self.cancel()
            return
        self.bar.setValue(min(self.target, self.bar.maximum()))
        if self.bar.maximum() >= self.target and self._connection is not None:
            QObject.disconnect(self._connection)
            self._connection = None

    def _range_changed(self, _minimum: int, maximum: int) -> None:
        previous, self._maximum = self._maximum, maximum
        if not self.current():
            self.cancel()
        elif maximum > previous:
            self.apply()

    def finish_layout(self) -> None:
        """Close after the existing deferred restore, without adding another timer."""
        if not self.current():
            self.cancel()
        elif not self._posted:
            self._posted = True
            QCoreApplication.postEvent(self, QEvent(_OUTER_RESTORE_FINISHED), Qt.EventPriority.LowEventPriority.value)

    def event(self, event: QEvent) -> bool:
        if event.type() == _OUTER_RESTORE_FINISHED:
            try:
                self.apply()
            finally:
                self.cancel()
            return True
        return super().event(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        kind = event.type()
        main = self.owner.main
        if kind in (
            QEvent.Type.Wheel,
            QEvent.Type.KeyPress,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
        ):
            if watched is main.windowHandle() or (
                isinstance(watched, QWidget) and (watched is main or main.isAncestorOf(watched))
            ):
                self.cancel()
        elif (watched is main and kind in (QEvent.Type.Resize, QEvent.Type.Hide, QEvent.Type.Close)) or (
            watched is self.owner and kind in (QEvent.Type.Hide, QEvent.Type.Close)
        ):
            self.cancel()
        return False


class SystemSheet(QWidget):
    """La fiche d'un système, zones A à F. Deux instances : Ici (`key` « here »), qui suit toujours
    ta position, et la fiche consultée (« consulted »), liée au système choisi (`consult`), une page de la pile hors de
    la barre de navigation. Sans système, une phrase et deux boutons à la place de B à F. Elle se calcule hors de
    l'interface (`_compute_guide`, par le fil des vues de la fenêtre) et s'affiche par `_apply_guide` ; « Ton bilan
    ici » a son propre calcul (`refresh_here`)."""

    def __init__(self, main: MainWindow, *, key: str = "here") -> None:
        super().__init__()
        self.main = main
        self.key = key
        self.engine = main.engine
        self.rules = main.rules
        self._bgs_consignes_seq = 0
        self._observed_admission: tuple[Any, ...] | None = None
        self._cache_active_key: sheet_cache.ProjectionKey | None = None
        self._cache_context_generation = 0
        self._cache_context_observed_key: sheet_cache.ProjectionKey | None = None
        self._cache_context_wake_pending = False
        self._cache_activation: tuple[Any, ...] | None = None
        self._cache_failed_presentation: tuple[Any, ...] | None = None
        self._history_guide_preview: _HistoricalGuide | None = None
        self._cache_commands_current = False
        self._cache_guide_pending: tuple[Any, ...] | None = None
        self._guide_requested_without_history = False
        self._retained_guide_read: navigation_trace.RetainedGuideRead | None = None
        self._guide_without_history = False
        self._mining_opened_at: float | None = None
        self._mining_paint_times: tuple[float, float, float, float, float] | None = None
        self._guide_origin_pending: tuple[int, tuple[Any, ...]] | None = None
        # Ticket, global refresh generation, whether this is the one follow-up,
        # and whether the ticket actually reads the market selection.
        self._guide_origin_market: tuple[int, list[int], bool, bool] | None = None
        self._guide_origin_seq = 0
        self._guide_origin_stopping = False
        self._guide_origin_recovery_pending: tuple[int, tuple[Any, ...]] | None = None
        self._guide_origin_retry_intent: tuple[Any, ...] | None = None
        self._cache_guide_source_revision: tuple[int, ...] | None = None
        self._local_consignes_projection: _LocalConsignesProjection | None = None
        self._cache_reading_facet = "todo"
        self._cache_quiet_navigation = False
        self._cache_outer_restore: _OuterReadingRestore | None = None
        sheet_cache.register_types(
            applied_rules.ActivityTargetRule,
            present.ActivityReading,
            present.CandidateFilter,
            present.StationDetails,
            present.GroundAccess,
            present.GroundTaskAction,
            sheet.AcquisitionMiningAdvice,
            strategy.Metric,
            strategy.Reason,
        )
        # ce que montre la fiche : ta position (Ici), ou le système consulté (`followed`)
        self.followed: tuple[int, str | None] | None = None
        self.follow_current = key == "here"
        self._local_guide_address: int | None = None
        self._market_refresh_local = False
        self._market_selection_stamp: str | None = None
        self._ground_destination: tuple[int, str] | None = None
        self.guide_system_name: str | None = None
        self._header_copy_identity: tuple[int, str] | None = None
        self._header_copy_navigation: tuple[int, str | None] | None = None
        self._window_reads_due: set[str] = set()
        self._guide_stale = False  # un évènement a touché la fiche pendant qu'un autre écran était affiché
        self._role_retry_waiting = False
        self._role_busy_retries = 0
        self._role_wait_banner_key: tuple[Any, ...] | None = None
        self._guide_role_generation = None
        self._guide_requested_at = 0.0
        self._mining_check: threading.Event | None = None
        self._mining_check_after = 0.0
        self._remote_mining_source: tuple[str, datetime] | None = None
        self._mining_from_powerplay: int | None = None
        # le système dont la fiche se calcule quand elle en change (une fiche consultée qu'on ouvre, ta position qui
        # change) : rien de l'ancien ne reste sous son nom ; une fiche demandée avant ce changement ne vaut plus
        # (`_guide_seq` numérote les demandes) ; `_position` : ta position quand la fiche affichée a été calculée
        self._loading: tuple[int, str | None] | None = None
        self._loading_seq = 0
        self._guide_seq = 0
        self._position: int | None = None
        self._document_navigation = 0
        self._document_replaced = threading.Event()
        self._failed_physical_rigs: dict[str, Any] | None = None
        self._physical_guide_failed = False
        self._failed_rigs_seq = 0
        self._facet_reference_generation = 0
        self._selling_signature: tuple[Any, ...] | None = None
        self._facet_reference: sheet.FacetReference | None = None
        self._mining_quote_generation = 0
        self._mining_quote_context: tuple[Any, ...] | None = None
        self._activity_rule_links: activity_rule_links.ActivityRuleLinks | None = None
        self._activity_rule_admission: tuple[Any, ...] | None = None
        self._activity_rule_origin: tuple[Any, str] | None = None
        self._mining_quote_dialog: QDialog | None = None
        self._mining_quote_reveal: tuple[Any, ...] | None = None
        self._acquisition_advice: present.AcquisitionMiningAdvice | None = None
        self._acquisition_admission: tuple[Any, ...] | None = None
        self._acquisition_effective_key: tuple[Any, ...] | None = None
        self._combat_data: dict[str, Any] | sheet.Document | None = None
        self._combat_address: int | None = None
        self._combat_power: str | None = None
        self._combat_seq = 0
        self._combat_pending = False
        self._combat_stale = True
        self._combat_requested_at = 0.0
        self._combat_error = False
        self._measures_base_html = ""
        self._scenario_memory = activity_scenarios.ScenarioMemory()
        self._local_activity_evaluations: list[dict[str, Any]] = []
        self._rare_activity_display: _RareActivityDisplay | None = None
        self._rare_activity_display_state: str | None = None
        self._rare_activity_display_remote = False
        self._remote_rare: tuple[Any, Mapping[str, Any]] | None = None
        self._remote_rare_error: tuple[Any, str] | None = None
        self._remote_verification: tuple[Any, str] | None = None
        self._personal_remote_verification: tuple[Any, Any] | None = None
        self._personal_remote_nonce = 0
        self._remote_empty_visible: tuple[Any, Any] | None = None
        self._scenario_synthesis: sheet.Document | None = None
        self._local_activity_data: list[dict[str, Any]] = []
        self._local_basket_scope: tuple[Any, ...] | None = None
        self._local_basket_epoch = 0
        self._local_basket_render = 0
        self._local_basket_read = 0
        self._local_basket_id: str | None = None
        self._local_basket_details_open = False
        self._local_basket_binding: tuple[Any, ...] | None = None
        self._local_basket_projection: dict[str, Any] | None = None
        self._local_basket_plan: _BasketRestorePlan | None = None
        self._local_basket_restore_target: tuple[int, tuple[int, int]] | None = None
        self._local_basket_combo: QComboBox | None = None
        self._local_basket_toggle: QToolButton | None = None
        self._local_basket_prepare: QPushButton | None = None
        self._local_basket_showing = False
        self._build_guide()
        self.verdict_word.installEventFilter(self)
        cache = getattr(main, "sheet_cache", None)
        if cache is not None:

            def provider() -> sheet_cache.ProjectionKey | None:
                return self._panel_cache_projection_key()

            self.markets_panel.set_cache(cache, provider)
            self.ground_panel.set_cache(cache, provider)
        self._cache_reading_facet = self.facet()

    def _history_facet_stack(self, key: str, normal: QWidget) -> QStackedWidget:
        """Give a dated guide its own non-interactive document surface."""
        stack = QStackedWidget()
        stack.addWidget(normal)
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(0, 0, 0, 0)
        notice = QLabel()
        notice.setWordWrap(True)
        notice.setTextFormat(Qt.TextFormat.PlainText)
        column.addWidget(notice)
        if key == "rules":
            self._history_activity_selector = activity_reading_qt.ActivitySelector()
            column.addWidget(self._history_activity_selector)
        view = QTextBrowser()
        view.setReadOnly(True)
        view.setOpenLinks(False)
        view.setOpenExternalLinks(False)
        view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        hide_hairline_scroll(view)
        if key == "rules":
            self._history_activity_selector.changed.connect(lambda document: view.setHtml(rich(document)))
        column.addWidget(view, 1)
        stack.addWidget(page)
        self._history_facet_views[key] = view
        view.viewport().installEventFilter(self)
        self._history_facet_stacks[key] = stack
        self._history_facet_notices[key] = notice
        return stack

    def _build_guide(self) -> None:
        """L'écran Ici dans l'ordre de lecture (« Ici : le verdict d'abord ») : A, où tu es et ce qu'on y fait ; B, la
        réponse, à côté de C, ce que tu y as déjà fait ; D, les relevés à saisir, repliés tant qu'il n'y a rien à
        saisir ; E, ce qui reste à faire, en colonne à gauche des documents (au-dessus d'eux sous
        `HERE_STACK_WIDTH`) ; F, la synthèse et la fiche du système. Sans système, une phrase et deux boutons à la
        place de B à F."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._guide_scroll = QScrollArea()
        self._guide_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._guide_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._guide_scroll.setWidgetResizable(True)
        self._guide_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._guide_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._guide_body = WrappingWidget()
        self._guide_scroll.setWidget(self._guide_body)
        outer.addWidget(self._guide_scroll)
        layout = QVBoxLayout(self._guide_body)
        layout.setSpacing(6)
        self._build_here_header(layout)
        middle = QHBoxLayout()
        middle.setSpacing(8)
        # le bandeau prend les trois quarts de la largeur, le bilan le reste, entre ses deux bornes
        middle.addWidget(self._build_here_banner(), 3)
        middle.addWidget(self._build_here_recap(), 1)
        middle.addStretch(0)  # sans bandeau (aucun système), le bilan reste à gauche
        layout.addLayout(middle)
        layout.addWidget(self._build_here_readings())
        self._here_key: tuple[int | None, str, datetime | None] | None = None
        self._here_projection_key: sheet_cache.ProjectionKey | None = None
        self._here_at = 0.0
        self._here_stale = True
        self._here_stale_at = 0.0
        self.guide_address: int | None = None
        # aucun système : la phrase d'attente (ou pourquoi ta position n'arrive pas) et deux boutons, seuls sous A
        self.here_empty = here_qt.EmptyHere(self.main.search_system, self.main.show_destinations)
        self._here_empty_holder = QWidget()
        holder = QVBoxLayout(self._here_empty_holder)
        holder.setContentsMargins(0, 0, 0, 0)
        holder.addWidget(self.here_empty, alignment=Qt.AlignmentFlag.AlignHCenter)
        holder.addStretch(1)
        self._here_empty_holder.setVisible(False)
        # un système a été suivi : les lignes d'orientation du premier lancement s'effacent, une fois pour toutes (la
        # méta `ui:here_oriented` le retient d'un lancement à l'autre)
        self._here_oriented = self.main._ui_state(HERE_ORIENTED_KEY) == "1"
        layout.addWidget(self._here_empty_holder, 1)
        # E, « À faire ici » (`present.here_todo`) ; au-dessus des documents, sa hauteur suit son contenu
        self.here_tasks = here_qt.TaskList()
        self.here_tasks.on_content = self._schedule_fit_tasks
        self.here_tasks.on_link = self._follow_task_link
        # F, la fiche en facettes : une barre, la facette choisie dessous, une seule à la fois quelle
        # que soit la largeur ; les facettes en document ont leur sommaire, « Powerplay et BGS » ses encadrés et ses
        # courbes, calculés quand elle est montrée (`_show_powerplay`)
        self.facet_bar = QTabBar()
        self.facet_bar.setDocumentMode(True)
        self.facet_bar.setExpanding(False)
        self.facet_bar.setDrawBase(False)
        for key in present.SHEET_FACETS:
            index = self.facet_bar.addTab(tr(present.FACET_LABELS[key]))
            self.facet_bar.setTabToolTip(index, tr(present.FACET_TIPS[key]))
        self.facet_stack = QStackedWidget()
        self.facet_texts: dict[str, QTextBrowser] = {}
        self._history_facet_views: dict[str, QTextBrowser] = {}
        self._history_facet_stacks: dict[str, QStackedWidget] = {}
        self._history_facet_notices: dict[str, QLabel] = {}
        self._facet_html: dict[str, str | None] = {}
        for key in present.SHEET_FACETS:
            if key == "ground":
                # les emplacements d'extraction au sol (D215) : un panneau, calculé quand il est montré
                self.ground_panel = ground_qt.GroundPanel(self.main, self._view)
                self.facet_stack.addWidget(self.ground_panel)
                continue
            if key == "powerplay":
                self.powerplay_panel = powerplay_qt.PowerplayPanel(
                    self.engine,
                    self._decide_powerplay_focus,
                    my_power=lambda: self.engine.power,
                    bgs_goal_ui=getattr(self.main, "bgs_goal_ui", None),
                )
                self._powerplay_trace_widgets = {
                    self.powerplay_panel.detail_text.viewport(): "powerplay_text",
                    self.powerplay_panel.track_box: "powerplay_track",
                    self.powerplay_panel.counter_chart: "powerplay_counter",
                    self.powerplay_panel.pp_chart: "powerplay_progress",
                    self.powerplay_panel.influence_chart: "powerplay_influence",
                }
                for surface in self._powerplay_trace_widgets:
                    surface.installEventFilter(self)
                self._powerplay_global_notice = QLabel()
                self._powerplay_global_notice.setTextFormat(Qt.TextFormat.PlainText)
                self._powerplay_global_notice.setWordWrap(True)
                self._powerplay_global_notice.hide()
                self.powerplay_panel.layout().insertWidget(
                    1 if self.powerplay_panel.bgs_goal_panel is not None else 0, self._powerplay_global_notice
                )
                self.facet_stack.addWidget(self.powerplay_panel)
                continue
            if key == "markets":
                # les marchés du système et le meilleur prix ailleurs (D234) : un panneau, calculé quand il est montré
                self.markets_panel = MarketsPanel(
                    self.main, self._view, defer_read=lambda component: _defer_window_read(self, component)
                )
                panel = self.markets_panel
                for surface in (panel.table.viewport(), panel.empty, panel.local_note, panel.head_holder):
                    surface.installEventFilter(self)
                panel.board_rendered.connect(self._trace_content)
                self.markets_panel.station_focus_fallback = lambda: self.facet_bar.setFocus(
                    Qt.FocusReason.OtherFocusReason
                )
                self.facet_stack.addWidget(self.markets_panel)
                continue
            view = QTextBrowser()
            view.setReadOnly(True)
            view.setOpenLinks(False)
            view.setOpenExternalLinks(False)
            # le sommaire en tête de la facette mène aux ancres de ses titres (`sheet.render_html_doc`)
            view.anchorClicked.connect(lambda url, shown=view: self._follow_document_link(url, shown))
            install_text_tips(view)  # les termes du jeu, au survol (décision 3)
            # une table poussée à pleine largeur déborde d'un pixel (bordure arrondie par Qt) : pas de barre pour si peu
            hide_hairline_scroll(view)
            self.facet_texts[key] = view
            self._facet_html[key] = None
            if key == "mining":
                view.installEventFilter(self)
            if key in ("mining", "rules"):
                view.viewport().installEventFilter(self)
            if key == "todo":
                page = QWidget()
                column = QVBoxLayout(page)
                self._todo_column = column
                column.setContentsMargins(0, 0, 0, 0)
                column.setSpacing(0)
                self._local_basket_bar = QWidget()
                self._local_basket_layout = FlowLayout(self._local_basket_bar, spacing=6, line_spacing=4)
                self._local_basket_bar.hide()
                column.addWidget(self._local_basket_bar)
                self._local_basket_hint = QLabel()
                self._local_basket_hint.setWordWrap(True)
                self._local_basket_hint.setTextFormat(Qt.TextFormat.PlainText)
                self._local_basket_hint.hide()
                column.addWidget(self._local_basket_hint)
                column.addWidget(view, 1)
                for watched in (
                    view,
                    view.viewport(),
                    view.verticalScrollBar(),
                    self._guide_scroll.viewport(),
                    self._guide_scroll.verticalScrollBar(),
                ):
                    watched.installEventFilter(self)
                self.facet_stack.addWidget(self._history_facet_stack(key, page))
            elif key == "rules":
                page = QWidget()
                column = QVBoxLayout(page)
                column.setContentsMargins(0, 0, 0, 0)
                self.activity_selector = activity_reading_qt.ActivitySelector()
                self.activity_selector.changed.connect(self._show_rules_document)
                column.addWidget(self.activity_selector)
                column.addWidget(view, 1)
                self.facet_stack.addWidget(self._history_facet_stack(key, page))
            else:
                self.facet_stack.addWidget(self._history_facet_stack(key, view) if key == "mining" else view)
        # The visible Powerplay detail is reread locally every minute, even without an ingestion event.
        self._powerplay_details: dict[int, Any] = {}
        self._powerplay_value_revisions: dict[int, Any] = {}
        self._powerplay_prose_key: tuple[str, str, int] | None = None
        self._powerplay_requested_at: dict[int, float] = {}
        self._powerplay_errors: dict[int, str] = {}
        # le système dont « Powerplay et BGS » montre la fiche Stratégie (une mise à jour la laisse à l'écran jusqu'à la
        # suivante), et celui dont la fiche est demandée (une seule demande à la fois)
        self._powerplay_shown: int | None = None
        self._powerplay_shown_html = ""
        self._powerplay_shown_identity: tuple[Any, ...] | None = None
        self._powerplay_previous = False
        self._powerplay_cache_admission: tuple[Any, ...] | None = None
        self._powerplay_personal: dict[str, Any] | None = None
        self._powerplay_personal_reacquire = True
        self._powerplay_personal_notice = False
        self._powerplay_personal_dirty = False
        self._powerplay_stopping = False
        self._powerplay_pending: int | None = None
        self._powerplay_pending_context: tuple[Any, ...] | None = None
        self._powerplay_preload_arm: tuple[Any, ...] | None = None
        self._powerplay_preload_attempted: tuple[Any, ...] | None = None
        self._markets_preload_arm: tuple[Any, ...] | None = None
        self._markets_preload_attempted: tuple[Any, ...] | None = None
        self._markets_preload_epoch = 0
        self._markets_preload_packet: tuple[Any, ...] | None = None
        self._powerplay_invalidation_wake: tuple[Any, ...] | None = None
        self._powerplay_seq = 0
        self._powerplay_cancel: threading.Event | None = None
        self._powerplay_poll_after = 0.0
        self._documents: dict[str, Any] = {}
        # le tableau de bord de Stratégie, d'où viennent les consignes : demandé une fois s'il manque, puis après une
        # tâche Powerplay ou d'historique (`dashboard_stale`), jamais à l'horloge
        self._dashboard_asked = False
        self._dashboard_due = False
        stored = self.main._ui_state(HERE_FACET_KEY) if key_is_here(self) else None
        self.facet_bar.setCurrentIndex(present.SHEET_FACETS.index(stored) if stored in present.SHEET_FACETS else 0)
        self.facet_stack.setCurrentIndex(self.facet_bar.currentIndex())
        self.facet_bar.currentChanged.connect(self.on_facet_changed)
        docs_holder = QWidget()
        docs_column = QVBoxLayout(docs_holder)
        docs_column.setContentsMargins(0, 0, 0, 0)
        docs_column.setSpacing(0)
        docs_column.addWidget(self.facet_bar, 0, Qt.AlignmentFlag.AlignLeft)
        self.mining_profile_note = WrappingWidget()
        profile_row = FlowLayout(self.mining_profile_note, spacing=8, line_spacing=4)
        profile_row.addWidget(QLabel(tr(present.NO_MINING)))
        self.edit_mining_profile = QPushButton(tr(present.CHANGE_ACTIVITIES))
        self.edit_mining_profile.clicked.connect(lambda: self.main.open_profile_editor(anchor=self.edit_mining_profile))
        profile_row.addWidget(self.edit_mining_profile)
        self.all_market_goods = QPushButton(tr(markets_view.SCOPE_WORDS["all"]))
        self.all_market_goods.clicked.connect(self._show_all_market_goods)
        profile_row.addWidget(self.all_market_goods)
        docs_column.addWidget(self.mining_profile_note)
        self.markets_panel.scope_changed.connect(self.sync_mining_profile)
        self.sync_mining_profile()
        self.scenario_bar = activity_scenarios_qt.ScenarioBar(self._open_scenario)
        from emerit.app.fleet_qt import FleetSelector

        self._fleet_snapshot: dict[str, Any] = {}
        self._fleet_desired: Any = None
        self._fleet_received: Any = None
        self._fleet_pending: Any = None
        self._fleet_failed: Any = None
        self._fleet_seq = 0
        self._fleet_closed = False
        self._fleet_retry_count = 0
        self._fleet_retry_stamp: Any = None
        self._fleet_retry_timer = QTimer(self)
        self._fleet_retry_timer.setSingleShot(True)
        self._fleet_retry_timer.timeout.connect(self._retry_advice_fleet)
        self.fleet_selector = FleetSelector(self.engine.select_estimate_ship)
        docs_column.addWidget(self.fleet_selector)
        self.rare_circuit = rare_circuit_qt.RareCircuitController(self)
        from emerit.app.rare_sellers_sheet_qt import RareSellersSheet

        self.rare_sellers = RareSellersSheet(self)
        self.rare_tools_toggle = QToolButton()
        self.rare_tools_toggle.setText(tr("Circuit détaillé et vendeurs (2)"))
        self.rare_tools_toggle.setCheckable(True)
        self.rare_tools_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.rare_tools_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.rare_tools_body = WrappingWidget()
        tools_column = QVBoxLayout(self.rare_tools_body)
        tools_column.setContentsMargins(0, 0, 0, 0)
        tools_column.addWidget(self.rare_circuit.panel)
        tools_column.addWidget(self.rare_sellers)
        self.rare_tools_body.hide()
        self.rare_tools_toggle.toggled.connect(self._toggle_rare_tools)
        self._todo_column.addWidget(self.rare_tools_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.rare_retry_button = QPushButton(tr("Rechercher à nouveau"))
        self.rare_retry_button.setAccessibleName(tr("Rechercher à nouveau une boucle rare dans les données locales"))
        self.rare_retry_button.setToolTip(tr("Rechercher une boucle rare dans les données locales"))
        self.rare_retry_button.clicked.connect(self.rare_circuit.retry_remote)
        self.rare_retry_button.hide()
        self.rare_circuit.panel.layout().insertWidget(2, self.rare_retry_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._todo_column.addWidget(self.rare_tools_body)
        docs_column.addWidget(self.scenario_bar)
        docs_column.addWidget(self.facet_stack, 1)
        self.here_docs_holder = docs_holder
        self.here_docs_holder.installEventFilter(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.here_tasks)
        splitter.addWidget(docs_holder)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 0)  # la colonne E garde sa largeur, les documents prennent ce qui reste
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([HERE_TASKS_WIDTH, 1000])
        splitter.splitterMoved.connect(self._on_here_split_moved)
        self.here_splitter = splitter
        # les deux partages de l'écran Ici, chacun gardé pendant que l'autre est à l'écran : en colonnes (fenêtre large)
        # et E au-dessus des documents (fenêtre étroite) ; la fenêtre mémorise les deux
        self._here_wide_state: QByteArray | None = None
        self._here_narrow_state: QByteArray | None = None
        # E au-dessus : sa hauteur suit son contenu, jusqu'à HERE_STACKED_SHARE, tant que tu n'as pas tiré le séparateur
        self._here_narrow_moved = False
        layout.addWidget(splitter, 1)

    def _view(self, name: str) -> str:
        """Le nom d'une vue de cette fiche au fil des vues : ceux d'Ici, préfixés pour la fiche consultée."""
        return name if self.key == "here" else f"{self.key}:{name}"

    def _arrange_here(self) -> None:
        """Sous `HERE_STACK_WIDTH` de large, « À faire ici » passe au-dessus des documents ; au-delà, c'est une colonne
        d'environ `HERE_TASKS_WIDTH` à leur gauche. Chaque disposition garde son partage pendant que l'autre est à
        l'écran, et le retrouve quand la fenêtre repasse le seuil (`_here_wide_state`, `_here_narrow_state`)."""
        splitter = self.here_splitter
        ground_route = self.facet() == "ground" and self.ground_panel.route_toggle.isChecked()
        width = self.width() if getattr(getattr(self.main, "tabs", None), "split_active", False) else self.main.width()
        wide = width >= HERE_STACK_WIDTH and not (ground_route and width <= NO_LOSS_WIDTH)
        wanted = Qt.Orientation.Horizontal if wide else Qt.Orientation.Vertical
        if splitter.orientation() == wanted:
            return
        if wide:
            # un partage étroit posé par toi est gardé ; celui qui suivait le contenu ne l'est pas
            self._here_narrow_state = splitter.saveState() if self._here_narrow_moved else None
            self.here_tasks.set_bounded(None)
            splitter.setOrientation(wanted)
            # en colonnes, E garde sa largeur quand la fenêtre change : les documents prennent le reste
            splitter.setStretchFactor(0, 0)
            splitter.setStretchFactor(1, 1)
            if self._here_wide_state is None or not splitter.restoreState(self._here_wide_state):
                splitter.setSizes([HERE_TASKS_WIDTH, max(1, splitter.width() - HERE_TASKS_WIDTH)])
            return
        self._here_wide_state = splitter.saveState()
        splitter.setOrientation(wanted)
        # E au-dessus : la hauteur gagnée ou perdue va aux documents ; ses lignes restent près de leur libellé
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.here_tasks.set_bounded(HERE_TASKS_BOUNDED)
        self._here_narrow_moved = False
        if self._here_narrow_state is not None and splitter.restoreState(self._here_narrow_state):
            self._here_narrow_moved = True  # un partage que tu as posé : il reste le tien
        else:
            self._schedule_fit_tasks()

    def _schedule_fit_tasks(self) -> None:
        """Réajuste E au-dessus des documents une fois la disposition refaite (la hauteur du séparateur n'est connue
        qu'après)."""
        QTimer.singleShot(0, self, self._fit_stacked_tasks)  # la fenêtre en contexte : rien après sa fermeture

    def _fit_stacked_tasks(self) -> None:
        """E au-dessus des documents : la hauteur de son contenu, au plus `HERE_STACKED_SHARE` de la place ; trois
        lignes ne gardent plus 200 px vides pendant que la fiche, dessous, est coupée. Un partage que tu as tiré reste
        le tien."""
        splitter = self.here_splitter
        if splitter.orientation() != Qt.Orientation.Vertical or self._here_narrow_moved:
            return
        total = max(splitter.height() - splitter.handleWidth(), 400)
        wanted = self.here_tasks.content_height(max(splitter.width(), 1))
        tasks = max(80, min(wanted, int(total * HERE_STACKED_SHARE)))
        splitter.setSizes([tasks, max(1, total - tasks)])

    def _on_here_split_moved(self, _pos: int, _index: int) -> None:
        """Tu tires le séparateur E | documents : en fenêtre étroite, ta hauteur remplace celle du contenu."""
        if self.here_splitter.orientation() == Qt.Orientation.Vertical:
            self._here_narrow_moved = True

    def show_outing(self, plan: dict | None, *, on_site: bool = True, message: str = "") -> None:
        self.outing_label.setVisible(bool(plan))
        self.outing_end.setVisible(bool(plan))
        if plan:
            facts = [
                *plan["summary"][:2],
                *(v for v in (plan.get("site"), plan.get("station")) if isinstance(v, str) and v),
            ]
            heading = tr("Sortie suivie · {0}") if on_site else tr("Sortie suivie · rejoindre {0}")
            self.outing_label.setText(
                "\n".join(filter(None, (heading.format(plan["name"]), " · ".join(facts), message)))
            )
            self.outing_label.setToolTip(present._local_moment(plan["selected"]) + "\n" + "\n".join(plan["summary"]))

    def _build_here_header(self, layout: QVBoxLayout) -> None:
        """Build the shared system header with name, copy control, status, pin, target and sharing actions. Add
        ownership, activity, faction and population below. A consulted sheet also offers its origin, position
        context and a return to the current system.
        """
        top = FlowLayout()
        self.here_name = QLabel(tr("Aucun système"))
        theme.set_font(self.here_name, "display")
        self.here_name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.here_copy = QToolButton()
        self.here_copy.setText("⧉")
        self.here_copy.setAutoRaise(True)
        self.here_copy.setToolTip(tr("copie le nom du système affiché, à coller dans la carte de la galaxie"))
        self.here_copy.clicked.connect(self.copy_guide_name)
        self.here_status = QLabel("")
        self.here_status.setVisible(False)
        self._here_status_style = ""
        spacer = QWidget()  # la place qui reste sur la ligne : « Cible » et « Partager » vont à droite
        # « Cible ▾ » : le clic crée la cible de la sorte par défaut (décision 9), la flèche choisit la sorte ou la
        # retire ; sur un système déjà ciblé, le clic ouvre le même menu
        self.here_target = QToolButton()
        self.here_target.setText(tr("Cibler"))
        self.here_target.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.here_target_menu = QMenu(self.here_target)
        self.here_target_menu.setToolTipsVisible(True)
        self.here_target_menu.aboutToShow.connect(self._fill_here_target_menu)
        self.here_target.setMenu(self.here_target_menu)
        self.here_target.clicked.connect(self.on_here_target_clicked)
        self._here_target_kind: str | None = None
        self._here_default_target = "perso"
        # « Partager ▾ » : les cartes Stratégie de ce système, calculées au clic seulement (une à deux secondes)
        self.here_share = QToolButton()
        # « Partager ▾ », comme la proposition l'écrit : l'indicateur de Qt, collé en bas à droite du texte, ne
        # ressemblait pas à la flèche séparée de « Cibler »
        self.here_share.setText(tr("Partager") + " ▾")
        self.here_share.setToolTip(tr("Partage une carte de ce système sur Discord, après un aperçu"))
        self.here_share.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.here_share.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        self.here_share_menu = QMenu(self.here_share)
        self.here_share_menu.aboutToShow.connect(self._fill_here_share_menu)
        self.here_share.setMenu(self.here_share_menu)
        self._here_share_cache: tuple[int | None, dict[str, Any], float] | None = None
        # « Épingler » (D221), sur les deux fiches : la fiche de ce système dans la barre des écrans, un clic y ramène
        # d'où que tu sois, dans la facette où tu l'as laissée (le geste de « Suivre le système courant », G-C-01,
        # rester sur un système et y revenir) ; sur Ici, sans quitter Ici, qui suit toujours ta position
        self.here_pin = pins_qt.PinButton()
        self.here_pin.clicked.connect(self.toggle_pin)
        self.here_pin.setEnabled(False)
        for widget in (self.here_name, self.here_copy, self.here_status):
            top.addWidget(widget)
        top.addWidget(spacer, 1)
        top.addWidget(self.here_pin)
        top.addWidget(self.here_target)
        top.addWidget(self.here_share)
        layout.addLayout(top)
        second = FlowLayout()
        self.here_line = ElidedLabel("")
        # la bande de la fiche consultée : où tu es, et un bouton ramène à ta position (Ici) ; rien de cela sur Ici
        self.here_consulted = QLabel("")
        self.here_consulted.setStyleSheet(theme.chip_style(theme.color("muted")))
        self.here_back = QToolButton()
        self.here_back.setText(tr(frame_view.BACK_TO_POSITION))
        self.here_back.setToolTip(tr(frame_view.BACK_TO_POSITION_TIP))
        self.here_back.setAutoRaise(True)
        self.here_back.clicked.connect(self.main.show_here_followed)
        # le retour de la fiche consultée vers l'endroit d'où tu l'as ouverte (« ← Destinations », « ← Bilan ») :
        # absent sur Ici, ou quand tu l'as ouverte d'Ici même (« Revenir à ma position » y mène)
        self.here_origin = QToolButton()
        self.here_origin.setAutoRaise(True)
        self.here_origin.clicked.connect(self.main.go_back)
        self.here_origin.setVisible(False)
        # la rangée garde la hauteur de la puce : ni plus haute avec les boutons, ni plus basse sans eux
        row_height = max(self.here_back.sizeHint().height(), self.here_consulted.sizeHint().height())
        self.here_back.setFixedHeight(row_height)
        self.here_origin.setFixedHeight(row_height)
        second.addWidget(self.here_line, 1)
        second.addWidget(self.here_origin)
        second.addWidget(self.here_consulted)
        second.addWidget(self.here_back)
        layout.addLayout(second)
        if self.follow_current:
            self.welcome_power = QPushButton(tr("Choisir ma puissance"))
            self.welcome_power.clicked.connect(lambda: self.main.show_settings("profile"))
            self.welcome_power.hide()
            layout.addWidget(self.welcome_power)
        self.outing_label = QLabel()
        self.outing_label.setTextFormat(Qt.TextFormat.PlainText)
        self.outing_label.setWordWrap(True)
        self.outing_end = QPushButton(tr("Terminer le suivi"))
        self.outing_end.clicked.connect(lambda: self.main._request_outing(None))
        outing_bar = QHBoxLayout()
        outing_bar.addWidget(self.outing_label, 1)
        outing_bar.addWidget(self.outing_end)
        layout.addLayout(outing_bar)
        self.show_outing(None)
        self.evaluation_age = QLabel("")
        self.evaluation_age.setWordWrap(True)
        self.evaluation_age.setVisible(False)
        layout.addWidget(self.evaluation_age)
        # la barre d'attente : la fiche passe à un autre système, ou sa facette attend son premier calcul (`_sync_busy`)
        self.here_busy = here_qt.BusyBar(BUSY_HEIGHT)
        self.here_busy.setToolTip(tr("calcul de la fiche…"))
        self.here_busy.setVisible(False)
        layout.addWidget(self.here_busy)

    def _build_here_banner(self) -> QFrame:
        """Zone B, le bandeau de verdict (`present.here_banner`) : le mot et sa phrase, le rendement estimé et sa
        confiance ; le plan de vente et la jauge de soute ; l'avertissement de juridiction ; « Mieux ailleurs »."""
        frame = QFrame()
        frame.setObjectName("hereVerdict")
        box = QVBoxLayout(frame)
        box.setContentsMargins(12, 6, 10, 6)
        box.setSpacing(3)
        first = QHBoxLayout()
        self.verdict_word = QLabel("")
        theme.set_font(self.verdict_word, "display")
        self.verdict_word.setWordWrap(True)
        # la règle appliquée pour ce verdict (G-I-32), posée avec lui : celle des anneaux, d'une activité, de « rien »
        self.verdict_word.setToolTip(present.verdict_help(self.rules))
        self.verdict_phrase = ElidedLabel("", lines=2, reserve_lines=True)
        self.verdict_yield = QLabel("")
        theme.set_font(self.verdict_yield, "body", bold=True)
        self.verdict_yield.setWordWrap(True)
        first.setSpacing(10)
        first.addWidget(self.verdict_word)
        first.addWidget(self.verdict_phrase)
        # le rendement suit la phrase, au lieu d'attendre au bord droit du bandeau quand la phrase est courte
        first.addStretch(1)
        box.addLayout(first)
        self.observed_phrase = QLabel("")
        self.observed_phrase.setTextFormat(Qt.TextFormat.PlainText)
        self.observed_phrase.setWordWrap(True)
        self.observed_phrase.setMinimumWidth(0)
        theme.set_font(self.observed_phrase, "body")
        self.observed_phrase.hide()
        box.addWidget(self.observed_phrase)
        box.addWidget(self.verdict_yield)
        self.acquisition_advice_row = WrappingWidget()
        acquisition_row = FlowLayout(self.acquisition_advice_row)
        self.acquisition_advice_line = QLabel("")
        self.acquisition_advice_line.setTextFormat(Qt.TextFormat.PlainText)
        self.acquisition_advice_line.setWordWrap(True)
        self.acquisition_advice_line.setMinimumWidth(0)
        theme.set_font(self.acquisition_advice_line, "body")
        self.acquisition_advice_copy = QPushButton(tr(present.ACQUISITION_COPY))
        self.acquisition_advice_copy.setAutoDefault(True)
        self.acquisition_advice_copy.clicked.connect(self.copy_acquisition_name)
        self.acquisition_advice_copy.setEnabled(False)
        acquisition_row.addWidget(self.acquisition_advice_line, 1)
        acquisition_row.addWidget(self.acquisition_advice_copy)
        self.acquisition_advice_row.setVisible(False)
        box.addWidget(self.acquisition_advice_row)
        self.acquisition_advice_age = QLabel("")
        self.acquisition_advice_age.setTextFormat(Qt.TextFormat.PlainText)
        self.acquisition_advice_age.setWordWrap(True)
        theme.set_font(self.acquisition_advice_age, "caption")
        self.acquisition_advice_age.setVisible(False)
        box.addWidget(self.acquisition_advice_age)
        second = QHBoxLayout()
        self.verdict_sale = ElidedLabel("")
        self.hold_text = ElidedLabel("")
        self.observed_hold = QLabel("")
        self.observed_hold.setTextFormat(Qt.TextFormat.PlainText)
        self.observed_hold.setWordWrap(True)
        self.observed_hold.setMinimumWidth(0)
        theme.set_font(self.observed_hold, "body")
        self.observed_hold.hide()
        self.hold_gauge = QProgressBar()
        self.hold_gauge.setTextVisible(False)
        self.hold_gauge.setFixedSize(HOLD_GAUGE_WIDTH, 10)
        # la soute et sa jauge restent ensemble : sans plan de vente, la place qui reste va au bout de la ligne
        self.hold_text.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        second.addWidget(self.hold_text)
        second.addWidget(self.observed_hold, 1)
        second.addWidget(self.hold_gauge)
        second.addStretch(0)
        box.addLayout(second)
        # dans le Rhino pendant une sortie, la portée de tes foreuses (D229) : sa ligne, jamais coupée, en couleur
        # d'avertissement au-delà de 3,5 km et de danger au-delà de 4,2 km ; elle suit ta position à la seconde
        self.verdict_rigs = QLabel("")
        self.verdict_rigs.setWordWrap(True)
        self.verdict_rigs.setVisible(False)
        self.verdict_rigs_row = QWidget()
        rigs_row = QHBoxLayout(self.verdict_rigs_row)
        rigs_row.setContentsMargins(0, 0, 0, 0)
        rigs_row.addWidget(self.verdict_rigs, 1)
        self.rigs_ground_link = QLabel("")
        self.rigs_ground_link.setTextFormat(Qt.TextFormat.RichText)
        self.rigs_ground_link.setWordWrap(True)
        theme.set_font(self.rigs_ground_link, "body")
        self.rigs_ground_link.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        self.rigs_ground_link.setVisible(False)
        self._rigs_ground_action: present.GroundTaskAction | None = None
        self.rigs_ground_link.linkActivated.connect(self._follow_rigs_ground)
        rigs_row.addWidget(self.rigs_ground_link, 0, Qt.AlignmentFlag.AlignVCenter)
        self.rigs_recovered = guide_qt.rigs_recovered_button(self.main)
        rigs_row.addWidget(self.rigs_recovered, 0, Qt.AlignmentFlag.AlignVCenter)
        self.verdict_rigs_row.setVisible(False)
        box.addWidget(self.verdict_rigs_row)
        self._rigs_timer = QTimer(self)
        self._rigs_timer.setInterval(RIGS_MS)
        self._rigs_timer.timeout.connect(self._refresh_rigs)
        self.verdict_warning = ElidedLabel("")
        self.banner_details_toggle = QToolButton()
        self.banner_details_toggle.setCheckable(True)
        self.banner_details_toggle.setText(tr("Afficher plus"))
        theme.set_font(self.banner_details_toggle, "body")
        self.banner_details = QWidget()
        detail_box = QVBoxLayout(self.banner_details)
        detail_box.setContentsMargins(0, 0, 0, 0)
        detail_box.setSpacing(3)
        detail_box.addWidget(self.verdict_sale)
        detail_box.addWidget(self.verdict_warning)
        box.addWidget(self.banner_details_toggle)
        box.addWidget(self.banner_details)
        self.banner_details_toggle.toggled.connect(self._toggle_banner_details)
        third = QHBoxLayout()
        self.elsewhere_label = ElidedLabel("")
        # le bouton dit ce qu'il ouvre, « Voir {destination} » (`_apply_banner`) : la première destination de ton
        # classement, dans Ici, comme un double-clic des Destinations ; jamais « Ouvrir la fiche », le bouton de la
        # recherche en tête de l'écran
        self.elsewhere_open = QPushButton("")
        self.elsewhere_open.clicked.connect(self.open_elsewhere)
        third.addWidget(self.elsewhere_label, 1)
        third.addWidget(self.elsewhere_open)
        detail_box.addLayout(third)
        box.addStretch(1)  # « Ton bilan ici » est parfois plus haut : les lignes du verdict restent groupées en tête
        # le Powerplay du système où tu es (29/09/2026) : une ligne et la jauge du jeu, en petit, au pied du bandeau ;
        # les chiffres de l'écran Stratégie (`strategy.system_gauge`), ta part est dans « Ton bilan ici »
        self.here_pp_line = ElidedLabel("")
        theme.set_font(self.here_pp_line, "caption")
        self.here_pp_line.setStyleSheet(theme.muted_style())
        # tu as agi depuis le dernier relevé : les compteurs estimés en direct (le relevé plus tes points depuis, « au
        # moins »), la position estimée, et le conseil quand le relevé date ; le texte passe à la ligne, jamais coupé
        self.here_pp_live = QLabel("")
        self.here_pp_live.setTextFormat(Qt.TextFormat.RichText)
        self.here_pp_live.setWordWrap(True)
        theme.set_font(self.here_pp_live, "caption")
        wrapping = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        wrapping.setHeightForWidth(True)
        self.here_pp_live.setSizePolicy(wrapping)
        self.here_gauge = track_qt.PowerplayGauge(compact=True)
        self.here_gauge.setMaximumWidth(HERE_GAUGE_MAX_WIDTH)
        detail_box.addWidget(self.here_pp_line)
        detail_box.addWidget(self.here_pp_live)
        detail_box.addWidget(self.here_gauge)
        self.here_pp_line.setVisible(False)
        self.here_pp_live.setVisible(False)
        self.here_gauge.setVisible(False)
        self.here_banner_frame = frame
        self._banner: dict[str, Any] | None = None
        self._banner_styles: dict[str, str] = {}
        frame.setVisible(False)
        return frame

    def _toggle_banner_details(self, expanded: bool) -> None:
        """Keep secondary advice available without crowding the five primary observed groups."""
        count = sum(
            (
                not self.verdict_sale.isHidden() and bool(self.verdict_sale.text()),
                not self.verdict_warning.isHidden() and bool(self.verdict_warning.text()),
                not self.elsewhere_label.isHidden() and bool(self.elsewhere_label.text()),
                any(not widget.isHidden() for widget in (self.here_pp_line, self.here_pp_live, self.here_gauge)),
            )
        )
        self.banner_details.setVisible(expanded and count > 0)
        self.banner_details_toggle.setVisible(count > 0)
        self.banner_details_toggle.setText(
            f"{tr('Afficher moins') if expanded else tr('Afficher plus')} ({present.integer_text(count)})"
        )

    def _build_here_recap(self) -> QFrame:
        """Zone C, « Ton bilan ici » : le total, la période de la fiche en puce (décision 7), deux lignes courtes et la
        dernière action ; la phrase complète en infobulle."""
        frame = QFrame()
        frame.setObjectName("hereRecap")
        frame.setStyleSheet(theme.frame_style("hereRecap", hover=False))
        frame.setMinimumWidth(RECAP_MIN_WIDTH)
        frame.setMaximumWidth(RECAP_MAX_WIDTH)
        box = QVBoxLayout(frame)
        box.setContentsMargins(10, 6, 10, 6)
        box.setSpacing(2)
        title = QLabel(tr("Ton bilan ici"))
        theme.set_font(title, "caption")
        title.setStyleSheet(theme.muted_style())
        # ce que compte le bloc, sous la phrase complète dans toutes ses infobulles
        self._recap_help = tr(
            "Ce que tu as fait dans ce système sur la période, tel que ton rapport personnel le compte :"
            " mérites par sorte et points de contrôle estimés, missions, primes, commerce et données remis à la"
            " faction suivie, son influence et sa variation."
        )
        title.setToolTip(self._recap_help)
        # le titre et la puce de la période sur une ligne, le total seul sur la suivante : à 260 px de large, le total
        # et la puce côte à côte coupaient « rien ici sur la période » sans « … »
        head = QHBoxLayout()
        head.setSpacing(6)
        self.here_total = QLabel(tr("en attente d'un système"))
        theme.set_font(self.here_total, "subtitle")
        self.here_total.setWordWrap(True)
        # la période de la fiche : la sienne, jamais celle du Bilan ni du rapport personnel (décision 7)
        # une puce : bord arrondi, sa flèche dessinée dedans (`here_qt.ChipCombo`)
        self.here_period_box = here_qt.ChipCombo()
        for key, label in contribution.PERIODS.items():
            self.here_period_box.addItem(tr(label), key)
        self.here_period_box.setToolTip(
            tr(
                "Période de la fiche : ce que compte « Ton bilan ici », dans ce système et toute fiche consultée."
                " Elle ne change ni la période du Bilan ni celle du rapport personnel."
            )
        )
        stored = self.main._ui_state("guide_period")
        index = self.here_period_box.findData(contribution.parse_period(stored) if stored else "tick")
        self.here_period_box.setCurrentIndex(max(index, 0))
        self.here_period_box.currentIndexChanged.connect(self.on_here_period_changed)
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(self.here_period_box)
        self.here_lines = QLabel("")
        self.here_lines.setTextFormat(Qt.TextFormat.RichText)
        self.here_lines.setWordWrap(True)
        # le compteur du système estimé en direct (le dernier relevé plus tes points depuis), sous ta part : lu avec
        # la jauge du bandeau (`_apply_here_gauge`), jamais recalculé ici
        self.here_recap_live = QLabel("")
        self.here_recap_live.setTextFormat(Qt.TextFormat.PlainText)
        self.here_recap_live.setWordWrap(True)
        self.here_recap_live.setVisible(False)
        self.here_last = QLabel("")
        theme.set_font(self.here_last, "caption")
        self.here_last.setStyleSheet(theme.muted_style())
        box.addLayout(head)
        box.addWidget(self.here_total)
        box.addWidget(self.here_lines)
        box.addWidget(self.here_recap_live)
        box.addWidget(self.here_last)
        box.addStretch(1)
        self.here_recap = frame
        self._show_recap({"total": "", "lines": [], "last": "", "tip": "", "empty": tr("en attente d'un système")})
        return frame

    def _build_here_readings(self) -> QWidget:
        """Zone D, la ligne « Relevés » : repliée, le résumé des valeurs courantes ; dépliée, les formulaires des
        pénalités de déstabilisation et du site d'extraction (`present.readings_state`)."""
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        row = QHBoxLayout()
        # un titre qui se déplie (▸ replié, ▾ déplié), pas un bouton enfoncé : la couleur dit seule s'il y a à saisir
        self.readings_toggle = QToolButton()
        self.readings_toggle.setText(READINGS_CLOSED.format(tr("Relevés")))
        self.readings_toggle.setCheckable(True)
        self.readings_toggle.setAutoRaise(True)
        self.readings_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.readings_toggle.setToolTip(
            tr(
                "Ce que tu relèves en jeu pour ce système : pénalités de déstabilisation (panneau Powerplay) et site"
                " d'extraction (carte du système). Ce que tu enregistres entre dans le calcul."
            )
        )
        self.readings_toggle.toggled.connect(self._show_readings)
        self.readings_summary = ElidedLabel("")
        # la cible Powerplay de ta puissance proposée d'après les compteurs se dit même repliée, avant le résumé
        # (D185), dont un point médian la sépare ; son viseur la précède, et un nom de puissance long se coupe par « … »
        self.readings_focus_mark = focus_qt.FocusMark()
        self.readings_focus_mark.setVisible(False)
        self.readings_focus = ElidedLabel("")
        self.readings_focus.setVisible(False)
        self.readings_dot = QLabel("·")
        self.readings_dot.setVisible(False)
        row.addWidget(self.readings_toggle)
        row.addWidget(self.readings_focus_mark)
        row.addWidget(self.readings_focus)
        row.addWidget(self.readings_dot)
        row.addWidget(self.readings_summary)
        row.addStretch(1)
        column.addLayout(row)
        self.readings_body = QWidget()
        body = QVBoxLayout(self.readings_body)
        body.setContentsMargins(20, 0, 0, 0)
        body.setSpacing(2)
        # les deux rangées de relevés passent à la ligne plutôt que d'imposer leur largeur (décision 12)
        penalties_bar = FlowLayout()
        self.penalties_intro = QLabel(tr("Pénalités de déstabilisation (panneau Powerplay) :"))
        penalties_bar.addWidget(self.penalties_intro)
        # les deux sigles se confondent : l'étiquette nomme la pénalité (un terme du jeu) et porte sa définition,
        # tirée du fichier de règles ; `_show_penalty_terms` les écrit, et les récrit quand les termes changent
        self.ssp_label = QLabel()
        penalties_bar.addWidget(self.ssp_label)
        self.ssp_box = self._penalty_box()
        penalties_bar.addWidget(self.ssp_box)
        self.bfp_label = QLabel()
        penalties_bar.addWidget(self.bfp_label)
        self.bfp_box = self._penalty_box()
        penalties_bar.addWidget(self.bfp_box)
        save_penalties = QPushButton(tr("Enregistrer"))
        self.save_penalties_button = save_penalties  # son infobulle nomme les pénalités (`_show_penalty_terms`)
        save_penalties.clicked.connect(self.save_penalties)
        self._show_penalty_terms()
        penalties_bar.addWidget(save_penalties)
        # pénalités déjà montrées (système, SSP, BFP) : tant qu'elles ne changent pas, les listes ne sont pas
        # réécrites, sinon le rafraîchissement du guide effacerait ta saisie avant que tu l'enregistres
        self._penalties_key: tuple[Any, ...] | None = None
        # hors sape (système de ta puissance ou inoccupé), le formulaire disparaît : la ligne dit « sans objet », et
        # un relevé ancien d'un système qui a changé de main reste lisible et se supprime ici (décision 4)
        self.penalty_form_widgets: tuple[QWidget, ...] = (
            self.ssp_label,
            self.ssp_box,
            self.bfp_label,
            self.bfp_box,
            save_penalties,
        )
        self.forget_penalties_button = QPushButton(tr("Supprimer le relevé"))
        self.forget_penalties_button.setToolTip(
            tr(
                "Supprime les pénalités relevées pour ce système quand il était tenu par une autre puissance : ici,"
                " elles n'entrent pas dans le score."
            )
        )
        self.forget_penalties_button.clicked.connect(self.forget_penalties)
        self.forget_penalties_button.setVisible(False)
        penalties_bar.addWidget(self.forget_penalties_button)
        self.penalties_info = ElidedLabel("")
        penalties_bar.addWidget(self.penalties_info, 1)
        body.addLayout(penalties_bar)
        # la cible Powerplay de ta puissance, jour par jour (D185) : aujourd'hui d'abord, là où tes mérites sapent (sa
        # case est « ⌖ ciblé par {puissance} aujourd'hui » : trois systèmes ciblés par jour seulement, l'absence de
        # coche vaut « non ciblé », tu ne cliques que sur l'exception), puis les derniers jours de sape ici et toute
        # proposition. Une seule case par
        # jour, qui s'applique au clic : elle n'attend pas « Enregistrer », qui ne porte que les pénalités
        self.here_focus_box = focus_qt.FocusDaysBox(self.decide_here_focus, limit=HERE_FOCUS_DAYS)
        self.here_focus_box.setVisible(False)
        body.addWidget(self.here_focus_box)
        self._here_focus: dict[str, Any] | None = None
        res_bar = FlowLayout()
        res_intro = QLabel(tr("RES vu dans la carte du système :"))
        self.res_ring_box = fit_contents(QComboBox(), 22)
        self.res_ring_box.setToolTip(
            tr(
                "Anneau du système, avec ses hotspots relevés ; dans la carte, les RES sont listés sous leur"
                " anneau. Choisir un hotspot ne garde ici que les anneaux qui peuvent le porter."
            )
        )
        self.res_level_box = QComboBox()
        # rien de présélectionné : noter un niveau, c'est l'avoir vu (plus de « HAZ » d'office)
        self.res_level_box.addItem(tr("niveau ?"), None)
        for label, value in present.res_note_items():
            self.res_level_box.addItem(label, value)
        term_tips(self.res_level_box, "site", short=True)
        self._relabel_res_notes()
        self.res_level_box.setToolTip(
            tr(
                "Niveau du RES vu sur cet anneau, ou « aucun RES » si l'anneau n'en porte pas. Un RES ne bouge pas :"
                " ta note vaut un drop"
            )
        )
        note_button = QPushButton(tr("Noter"))
        note_button.setToolTip(tr("Mémorise ce RES sur cet anneau et relance le calcul des destinations"))
        note_button.clicked.connect(self.save_res_note)
        forget_button = QPushButton(tr("Oublier"))
        forget_button.setToolTip(tr("Efface tes notes de RES pour cet anneau"))
        forget_button.clicked.connect(self.forget_res_notes)
        self.res_material_box = fit_contents(QComboBox(), 18)
        self.res_material_box.setToolTip(
            tr(
                "Hotspot qui porte ce RES, si la carte du système les montre superposés : c'est ce qui rend le"
                " recoupement certain (colonne Hot+RES). La liste suit l'anneau choisi : ses hotspots relevés"
                " d'abord, puis ceux des autres anneaux, qui déplacent l'anneau quand tu les prends ; un anneau"
                " jamais relevé propose ce que sa classe admet. « hotspot non précisé » ne note que le niveau."
            )
        )
        self.res_ring_box.currentIndexChanged.connect(self._refresh_res_materials)
        self.res_material_box.currentIndexChanged.connect(self._refresh_res_rings)
        self.res_level_box.currentIndexChanged.connect(self._sync_res_material_state)
        # anneaux et hotspots déjà proposés : tant qu'ils ne changent pas, les listes ne sont pas
        # réécrites, sinon le rafraîchissement du guide effacerait ta saisie avant que tu l'enregistres
        self._res_form_key: tuple[Any, ...] | None = None
        hotspot_label = QLabel(tr("dans le hotspot de"))
        self.res_note_info = ElidedLabel("")
        # sans anneau connu, ou sans activité qui se joue sur un site, la phrase qui dit pourquoi remplace le formulaire
        self.res_absent_info = ElidedLabel("")
        self.res_absent_info.setVisible(False)
        self.res_form_widgets: tuple[QWidget, ...] = (
            res_intro,
            self.res_ring_box,
            self.res_level_box,
            hotspot_label,
            self.res_material_box,
            note_button,
            forget_button,
            self.res_note_info,
        )
        for widget in self.res_form_widgets[:-1]:
            res_bar.addWidget(widget)
        res_bar.addWidget(self.res_note_info, 1)
        res_bar.addWidget(self.res_absent_info, 1)
        body.addLayout(res_bar)
        column.addWidget(self.readings_body)
        self.readings_body.setVisible(False)
        self._readings_system: int | None = None  # le système dont la ligne montre les relevés
        self._readings_auto: int | None = None  # le système pour lequel elle s'est ouverte d'office
        self._readings_style: str | None = None
        self._set_readings_style("")
        self.here_readings = holder
        holder.setVisible(False)
        return holder

    def _show_readings(self, checked: bool) -> None:
        """Déplier ou replier la ligne « Relevés » : dépliée, les formulaires remplacent le résumé."""
        self.readings_toggle.setText((READINGS_OPEN if checked else READINGS_CLOSED).format(tr("Relevés")))
        self.readings_body.setVisible(checked)
        self.readings_summary.setVisible(not checked)
        self._sync_readings_dot()

    def _sync_readings_dot(self) -> None:
        """Le point médian entre la pastille de la cible Powerplay proposée et le résumé : là quand les deux le sont."""
        self.readings_dot.setVisible(bool(self.readings_focus.text()) and not self.readings_toggle.isChecked())

    def _set_readings_style(self, ink: str) -> None:
        """La couleur d'avertissement de la ligne « Relevés » (vide : la couleur du texte)."""
        if ink == self._readings_style:
            return
        self._readings_style = ink
        color = f"color: {ink};" if ink else ""
        self.readings_toggle.setStyleSheet(
            f"QToolButton {{ border: none; background: transparent; padding: 2px 4px; font-weight: 600; {color} }}"
        )
        for widget in (self.readings_summary, self.penalties_info):
            widget.setStyleSheet(color)

    def here_period(self) -> str:
        return contribution.parse_period(str(self.here_period_box.currentData() or "tick"))

    def _here_key_for(self, address: int | None) -> tuple[int | None, str, datetime | None]:
        period = self.here_period()
        return address, period, contribution.fixed_period_start(period, self.engine.clock())

    def here_period_changed(self, address: int) -> bool:
        """Check a visible recap's dates without starting a reader."""
        return self._here_key is not None and self._here_key != self._here_key_for(address)

    def on_here_period_changed(self, _index: int) -> None:
        self.main._persist("guide_period", self.here_period())
        self.refresh_here(force=True)

    def refresh_here(self, force: bool = False, *, recap_only: bool = False, target_address: int | None = None) -> None:
        """Request the local recap on its existing schedule, attributing its captured context."""
        if target_address is None and (
            getattr(self, "_loading", None) is not None or getattr(self, "_physical_guide_failed", False)
        ):
            target_address = self._here_recap_target()
            if target_address is None:
                return
        component = "here_recap" if recap_only else "here"
        force = force or component in getattr(self, "_window_reads_due", ())
        if _defer_window_read(self, component):
            self._mark_here_stale()
            return
        key = self._here_key_for(self.guide_address if target_address is None else target_address)
        now = time.monotonic()
        if not force and key == self._here_key and self._here_projection_key == self._cache_active_key:
            if not exposed(self.main.tabs, self):
                return  # fiche cachée : l'encadré périmé attend qu'elle revienne à l'écran
            stale_due = self._here_stale and now - self._here_stale_at >= HERE_AFTER_JOURNALS
            if not stale_due and now - self._here_at <= squad_qt.REFRESH_SECONDS:
                if not recap_only and getattr(self, "_here_auxiliary_due", False):
                    SystemSheet._request_here_auxiliary(self, key[0])
                return
        if key != self._here_key:
            SystemSheet._show_here_pending(self)
        self._here_key = key
        self._here_projection_key = self._cache_active_key
        self._here_at = now
        self._here_stale = False
        address, period, _start = key
        here = self._view("here")
        seq = getattr(self, "_here_request_seq", 0) + 1
        self._here_request_seq = seq
        captured = self._cache_active_key
        language = i18n.interface() if captured is None else i18n.lang(captured.language)
        client = terms.current() if captured is None else captured.terms_language
        track_eligibility = getattr(self, "_here_merits_eligible_at", None) is not None
        read_started_at = None

        def compute() -> tuple[int, Any]:
            nonlocal read_started_at
            try:
                if track_eligibility:
                    read_started_at = self.engine.clock()
                return seq, self.engine.activity_here(period, address)
            except Exception as exc:  # noqa: BLE001 - preserve the original view error and its traceback
                log.exception("vue %s impossible", here)
                return seq, exc

        def receive(value: Any) -> None:
            if (
                not isinstance(value, tuple)
                or len(value) != 2
                or type(value[0]) is not int
                or value[0] != seq
                or seq != self._here_request_seq
            ):
                return
            if target_address is not None and self._here_recap_target() != target_address:
                return
            if key != self._here_key_for(address):
                if exposed(self.main.tabs, self):
                    self.refresh_here(recap_only=True, target_address=target_address)
                return
            if track_eligibility:
                self._apply_here(value[1], lang=language, terms_code=client, read_started_at=read_started_at)
            else:
                self._apply_here(value[1], lang=language, terms_code=client)

        self._request_cached_local(here, "recap", address, compute, receive)
        if recap_only:
            self._here_auxiliary_due = True
            return
        SystemSheet._request_here_auxiliary(self, address)

    def _request_here_auxiliary(self, address: int | None) -> None:
        """Keep the gauge and focus on their existing guide refresh path."""
        self._here_auxiliary_due = False
        if address is None:
            self._apply_here_gauge(None)
            self._apply_here_focus(None)
        else:
            gauge, focus = self._view("here_gauge"), self._view("here_focus")
            self._request_cached_local(
                gauge, "here_gauge", address, lambda: self.engine.here_gauge(address), self._apply_here_gauge
            )
            self._request_cached_local(
                focus, "here_focus", address, lambda: self.engine.focus_days(address), self._apply_here_focus
            )

    def _apply_here_gauge(self, data: Any) -> None:
        """La ligne Powerplay et la jauge du bandeau (`track_view.here_line`, `gauge_view`) ; masquées hors Powerplay,
        sur une erreur, ou quand la réponse est celle d'un autre système."""
        address = self._here_recap_target() if getattr(self, "_physical_guide_failed", False) else self.guide_address
        if isinstance(data, dict) and data.get("address") != address:
            return  # demandée pour un autre système : la bonne est en route
        good = isinstance(data, dict)
        power = self.engine.power if good else None
        line = None
        if good:
            colors = {name: theme.color(name) for name in powerplay_qt.TRACK_COLORS}
            # tu es dans ce système ? le conseil de recharger la partie (estimation en direct) ne vaut que sur place
            on_site = self.engine.live.snapshot(self.engine.clock()).get("system_address") == data.get("address")
            line = track_view.here_line(data, colors, my_power=power, on_site=on_site)
        view = track_view.gauge_view(data, my_power=power) if good else None
        self.here_pp_line.setVisible(line is not None)
        self.here_pp_line.setText(str((line or {}).get("text") or ""))
        self.here_pp_line.setToolTip(str((line or {}).get("tip") or ""))
        # la ligne au ton de l'issue au tick : ta puissance qui tombe en rouge, une autre qui tombe en vert
        tone = str((line or {}).get("tone") or "muted")
        self.here_pp_line.setStyleSheet(f"color: {theme.color(tone)};" if tone != "muted" else theme.muted_style())
        # l'estimation en direct, dans le bandeau et sous ta part de « Ton bilan ici » : les mêmes compteurs
        live = str((line or {}).get("live") or "")
        self.here_pp_live.setText(rich(live))
        self.here_pp_live.setToolTip(str((line or {}).get("tip") or ""))
        self.here_pp_live.setVisible(bool(live))
        recap = [str(text) for text in (line or {}).get("recap") or []]
        self.here_recap_live.setText("\n".join(recap))
        self.here_recap_live.setToolTip(str((line or {}).get("live_tip") or ""))
        self.here_recap_live.setVisible(bool(recap))
        self.here_gauge.set_view(view)
        self.here_gauge.setVisible(view is not None)
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is not None and key is not None:
            cache.put(key, "here_gauge", data if good else None, received_at=self._here_at)
            if isinstance(data, Exception):
                cache.invalidate(key.address, sections=("here_gauge",))

    def _apply_here_focus(self, data: Any) -> None:
        """La cible Powerplay de ta puissance, jour par jour, dans la ligne « Relevés » (`strategy.focus_days`), et la
        proposition dite même repliée, son viseur devant ; rien pour un autre système que celui que suit l'écran."""
        failed = isinstance(data, Exception)
        if failed:
            log.warning("cible Powerplay de la puissance illisible : %s", data)
            data = None
        address = self._here_recap_target() if getattr(self, "_physical_guide_failed", False) else self.guide_address
        if isinstance(data, dict) and data.get("address") != address:
            return
        self._here_focus = data if isinstance(data, dict) else None
        # la case du jour dit lequel, et l'heure du changement (`focus_qt.today_tip`)
        self.here_focus_box.set_today_tip(focus_qt.today_tip(self.rules, self.engine.clock(), self.engine.power))
        self.here_focus_box.show_days(self._here_focus)
        text = focus_qt.proposed_chip(self._here_focus)
        self.readings_focus.setVisible(bool(text))
        self.readings_focus.setText(text)
        self.readings_focus.setStyleSheet(f"color: {theme.color('warn')}; font-weight: 600;")
        self.readings_focus.setToolTip(focus_qt.proposed_tip(self._here_focus))
        self.readings_focus_mark.setVisible(bool(text))
        self.readings_focus_mark.restyle()
        self.readings_focus_mark.setToolTip(focus_qt.proposed_tip(self._here_focus))
        self.readings_dot.setStyleSheet(theme.muted_style())
        self._sync_readings_dot()
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is not None and key is not None:
            cache.put(key, "here_focus", data if isinstance(data, dict) else None, received_at=self._here_at)
            if failed:
                cache.invalidate(key.address, sections=("here_focus",))

    def decide_here_focus(self, made: focus_qt.Decision) -> bool:
        """Ta décision sur la cible Powerplay de ta puissance d'un jour, depuis l'écran Ici : écrite par le moteur,
        puis les jours, ta part et la fiche se recalculent (événement « focus »). False quand rien n'a pu être écrit :
        l'encadré remet la ligne comme elle était."""
        if self.guide_address is None or getattr(self, "_physical_guide_failed", False):
            return False
        try:
            self.engine.set_system_focus(
                self.guide_address,
                self.guide_system_name,
                made.focused,
                day=made.day,
                origin=made.origin,
                evidence=made.evidence,
                power=made.power,
            )
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("cible Powerplay non enregistrée : {0}").format(exc), 8000)
            return False
        self.main.statusBar().showMessage(focus_qt.status_text(made, self.engine.power), 8000)
        return True

    def _decide_powerplay_focus(self, made: focus_qt.Decision) -> bool:
        """Accept a Powerplay decision only while its displayed local evidence remains current."""
        if (
            self._powerplay_stopping
            or self._loading is not None
            or not exposed(self.main.tabs, self)
            or self.facet() != "powerplay"
            or self.powerplay_panel.focus_box._decisions_suspended
            or not self._powerplay_evidence_current()
        ):
            return False
        return self.decide_here_focus(made)

    def _powerplay_evidence_current(self) -> bool:
        """Check the independent displayed value without consulting the volatile personal photo."""
        address = self._physical_target()[0]
        cache = getattr(self.main, "sheet_cache", None)
        return bool(
            not self._powerplay_previous
            and address is not None
            and isinstance(self._powerplay_details.get(address), dict)
            and self._powerplay_shown_identity == self._powerplay_display_identity(address, self._powerplay_cache_key())
            and (self._cache_active_key is None or self._cache_active_key == self._cache_projection_key())
            and cache is not None
            and self._powerplay_value_revisions.get(address) is not None
            and self._powerplay_value_revisions[address] == cache.source_revision(address, "powerplay")
        )

    def _mark_here_stale(self) -> None:
        """Des journaux sont arrivés : l'encadré se recalcule HERE_AFTER_JOURNALS après le premier lot de la rafale."""
        if not self._here_stale:
            self._here_stale = True
            self._here_stale_at = time.monotonic()

    def _show_here_pending(self) -> None:
        captured = self._cache_active_key
        translate = tr if captured is None else i18n.lang(captured.language).tr
        self._show_recap({"total": "", "lines": [], "last": "", "tip": "", "empty": translate("calcul…")})

    def _here_recap_target(self) -> int | None:
        """Use the visible loading target only while it is still the requested system."""
        target = self._guide_target()
        if target is None:
            return None
        address = (
            self._loading[0]
            if self._loading is not None
            else target[0]
            if getattr(self, "_physical_guide_failed", False)
            else self.guide_address
        )
        return address if address is not None and target[0] == address else None

    def _apply_here(
        self, data: Any, *, lang: i18n.Lang | None = None, terms_code: str | None = None, read_started_at: Any = None
    ) -> None:
        address, period, start = self._here_key or (None, None, None)
        if isinstance(data, Exception):
            translate = tr if lang is None else lang.tr
            empty = translate(N_("bilan impossible : {0}")).format(str(data))
            summary = {"total": "", "lines": [], "last": "", "tip": "", "empty": empty}
            self._show_recap(summary)
            cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
            if cache is not None and key is not None:
                cache.put(
                    key,
                    "recap",
                    {"period": period, "start": start, "summary": summary, "failed": True},
                    received_at=self._here_at,
                )
                cache.invalidate(key.address, sections=("recap",))
            return
        if not isinstance(data, dict):
            return
        if data.get("period") != period or (address is not None and data.get("address") != address):
            return  # demandé pour un autre système ou une autre période : la bonne ligne est en route
        if start is not None and "start" in data and data["start"] != powerplay.iso_utc(start):
            self._mark_here_stale()
            return
        eligible = getattr(self, "_here_merits_eligible_at", None)
        if eligible is not None:
            if read_started_at is None or read_started_at < eligible or data.get("settled") is False:
                self._mark_here_stale()
                return
            if period not in contribution.CLOSED_PERIODS:
                try:
                    end = powerplay.parse_timestamp(data["end"])
                except (KeyError, TypeError, ValueError):
                    self._mark_here_stale()
                    return
                if end < eligible:
                    self._mark_here_stale()
                    return
            self._here_merits_eligible_at = None
        prose = {} if lang is None else {"lang": lang, "terms_code": terms_code}
        summary = present.here_summary(data, theme.color("danger"), **prose)
        self._show_recap(summary)
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is not None and key is not None and data.get("settled") is not False:
            cache.put(key, "recap", {"period": period, "start": start, "summary": summary}, received_at=self._here_at)
        if data.get("settled") is False:
            self._here_stale = False  # l'écrivain n'avait pas validé le dernier lot : un passage de plus
            self._mark_here_stale()

    def _show_recap(self, summary: dict[str, Any]) -> None:
        """Affiche « Ton bilan ici » : le total (ou ce qui en tient lieu), les deux lignes, la dernière action."""
        total = str(summary.get("total") or "")
        self.here_total.setText(total or str(summary.get("empty") or ""))
        theme.set_font(self.here_total, "subtitle" if total else "body")
        lines = [str(line) for line in summary.get("lines") or []]
        self.here_lines.setText(rich("<br>".join(lines)))
        self.here_lines.setVisible(bool(lines))
        self.here_last.setText(str(summary.get("last") or ""))
        self.here_last.setVisible(bool(summary.get("last")))
        sentence = rich(str(summary.get("tip") or ""))
        tip = (sentence + "<br><br>" if sentence else "") + html.escape(self._recap_help)
        for widget in (self.here_recap, self.here_total, self.here_lines, self.here_last):
            widget.setToolTip(tip)

    def _relabel_res_notes(self) -> None:
        """Les niveaux de la note de RES (écran Ici) : « RES [Danger] »…, dans les termes affichés ; « aucun RES »
        reste une phrase d'Emerit."""
        labels = dict((value, label) for label, value in present.res_note_items())
        for index in range(self.res_level_box.count()):
            value = self.res_level_box.itemData(index)
            if value in labels:
                self.res_level_box.setItemText(index, labels[value])

    def consult(
        self,
        address: int,
        name: str | None,
        *,
        allow_enrichment: bool = True,
        ground_body: str | None = None,
    ) -> None:
        """La fiche consultée montre ce système, et y reste quand tu sautes (la fenêtre l'affiche : `open_system`) ; un
        autre système que celui affiché : son nom et l'attente tout de suite (`_show_loading`). La barre des écrans le
        sait : sa pastille, épinglée ou celle de la dernière fiche consultée (D221)."""
        if not self._cache_quiet_navigation:
            self._cache_save_reading()
        self._cache_quiet_navigation = False
        self._hide_history_guide()
        self.followed = (int(address), name)
        self._market_refresh_local = False
        self._local_guide_address = None if allow_enrichment else int(address)
        self._ground_destination = (int(address), ground_body) if ground_body else None
        restored = self._try_cached_guide()
        history = None if restored else self._history_cache_candidate()
        if not restored and (history is not None or int(address) != self.guide_address or self._loading is not None):
            self._show_loading(int(address), name)
        if history is not None:
            self._show_history_guide(*history)
        pinned = _pins(self.main)
        if pinned is not None:
            pinned.consulted(self)
        self._mining_from_powerplay = None
        if not restored:
            self.refresh_guide()
        self._show_consulted()
        self.rare_circuit.sync()

    def _local_basket_scope_value(self) -> tuple[Any, ...]:
        return (
            self._cache_active_key,
            self._visible_data_admission(),
            self._cache_guide_source_revision,
            self.guide_address,
            i18n.current(),
            terms.current(),
        )

    def _local_basket_area(self, view: QTextBrowser) -> tuple[Any, ...]:
        return (
            view,
            view.document(),
            self.guide_address,
            self._document_navigation,
            self.facet(),
            i18n.current(),
            terms.current(),
        )

    def _local_basket_capture(self) -> tuple[Any, ...]:
        return (
            self._local_basket_scope,
            self._local_basket_epoch,
            self._document_navigation,
            self._local_basket_render,
            self._local_basket_read,
            self._local_basket_combo,
            self._local_basket_toggle,
        )

    def _local_basket_plan_current(self, plan: _BasketRestorePlan) -> bool:
        if not plan.armed:
            return self._local_basket_epoch == 0
        return (
            self._local_basket_plan is plan
            and plan.capture == self._local_basket_capture()
            and plan.area == self._local_basket_area(plan.view)
            and plan.document is plan.view.document()
            and self._local_basket_scope == self._local_basket_scope_value()
            and self._loading is None
            and not getattr(self.main, "quitting", False)
        )

    def _local_basket_reading_plan(self, view: QTextBrowser, html_text: str) -> _BasketRestorePlan | None:
        old = self._local_basket_plan
        area = self._local_basket_area(view)
        reveal = getattr(self, "_local_basket_reveal", False)
        self._local_basket_reveal = False
        if (
            old is not None
            and old.area == area
            and not reveal
            and self._local_basket_restore_target is None
            and self._facet_html.get("todo") == html_text
            and self._local_basket_plan_current(old)
        ):
            return None  # A genuine no-op keeps the old target and its already queued callback.
        cursor = view.textCursor()
        position, selection = view.verticalScrollBar().value(), (cursor.anchor(), cursor.position())
        transferable = (
            old is not None and old.pending and old.area == area and old.capture[4] == self._local_basket_read
        )
        anchor = local_activity_present.BASKET_DETAIL_KEY if reveal else None
        if self._local_basket_restore_target is not None:
            position, selection = self._local_basket_restore_target
            self._local_basket_restore_target = None
        elif transferable and not reveal:
            if old.anchor is None:
                position, selection = old.position, old.selection
            elif old.capture[0] == self._local_basket_scope:
                anchor = old.anchor
        self._local_basket_render += 1
        plan = _BasketRestorePlan(
            self,
            view,
            view.document(),
            area,
            self._local_basket_capture(),
            position,
            selection,
            anchor=anchor,
            replacement=transferable,
            armed=self._local_basket_epoch > 0,
        )
        self._local_basket_plan = plan
        return plan

    def eventFilter(self, watched: Any, event: QEvent) -> bool:  # noqa: N802 - Qt API
        kind = event.type()
        if kind == QEvent.Type.Paint:
            self._trace_content(watched)
        todo = self.facet_texts.get("todo")
        if (
            todo is not None
            and kind == QEvent.Type.Paint
            and getattr(self, "_powerplay_preload_arm", None) is not None
            and watched in (todo.viewport(), getattr(self, "here_docs_holder", None))
            and watched.isVisible()
            and not watched.visibleRegion().isEmpty()
            and exposed(self.main.tabs, self)
            and self.facet() == "todo"
        ):
            capture = self._powerplay_preload_arm
            self._powerplay_preload_arm = None
            self._powerplay_preload_attempted = capture
            QTimer.singleShot(0, self, lambda: self._preload_powerplay_after_paint(capture, watched))
        if (
            todo is not None
            and kind == QEvent.Type.Paint
            and getattr(self, "_markets_preload_arm", None) is not None
            and watched in (todo.viewport(), getattr(self, "here_docs_holder", None))
            and watched.isVisible()
            and not watched.visibleRegion().isEmpty()
            and exposed(self.main.tabs, self)
            and self.facet() == "todo"
        ):
            capture = self._markets_preload_arm
            self._markets_preload_arm = None
            self._markets_preload_attempted = capture
            QTimer.singleShot(0, self, lambda: self._start_markets_preload(capture))
        if self._mining_quote_reveal is not None and kind in (
            QEvent.Type.KeyPress,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseMove,
            QEvent.Type.Wheel,
            QEvent.Type.TouchBegin,
        ):
            self._cancel_quote_reveal()
        mining = self.facet_texts.get("mining")
        if (
            kind == QEvent.Type.Paint
            and self._mining_paint_times is not None
            and mining is not None
            and watched is mining.viewport()
            and watched.isVisible()
            and not watched.visibleRegion().isEmpty()
        ):
            opened, queued, computed, local, comparison = self._mining_paint_times
            self._mining_paint_times = None
            elapsed = time.monotonic() - opened
            if elapsed >= 0.5:
                log.info(
                    "Mining sheet first paint: total_ms=%d queue_ms=%d compute_ms=%d local_ms=%d comparison_ms=%d",
                    int(elapsed * 1000),
                    int(queued * 1000),
                    int(computed * 1000),
                    int(local * 1000),
                    int(comparison * 1000),
                )
        if (
            kind == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
        ):
            if watched is mining and self._mining_quote_context is not None:
                self._schedule_quote_reveal(mining)
            elif watched is todo and self._activity_rule_links is not None:
                self._schedule_activity_rule_reveal(todo)
        if getattr(self, "_local_basket_showing", False) and self.facet() == "todo":
            entering = kind in (
                QEvent.Type.Wheel,
                QEvent.Type.KeyPress,
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseButtonDblClick,
            )
            dragging = kind == QEvent.Type.MouseMove and bool(event.buttons())
            if entering or dragging:
                self._local_basket_read += 1
        return super().eventFilter(watched, event)

    def _preload_powerplay_after_paint(self, capture: tuple[Any, ...], surface: QWidget) -> None:
        """Warm one detail only after an admitted exposed surface has actually painted."""
        todo = self.facet_texts.get("todo")
        if (
            self._powerplay_stopping
            or self._loading is not None
            or self._guide_stale
            or not self._cache_commands_current
            or todo is None
            or self._powerplay_preload_attempted != capture
            or self._powerplay_preload_arm is not None
            or capture
            != (
                self._visible_data_admission(),
                self._document_navigation,
                self._cache_context_generation,
                self._cache_projection_key(),
                self._physical_target()[0],
            )
            or self.guide_address != capture[-1]
        ):
            return
        if (
            not self.isVisible()
            or not exposed(self.main.tabs, self)
            or self.facet() != "todo"
            or getattr(self.main, "_sheet_reads_suspended", False)
            or not todo.viewport().isVisible()
            or not shiboken6.isValid(surface)
            or not surface.isVisible()
            or surface.visibleRegion().isEmpty()
        ):
            # Wait for another natural paint; do not schedule work while hidden.
            self._powerplay_preload_attempted = None
            self._powerplay_preload_arm = capture
            return
        self._show_powerplay(preload=True)

    def _start_markets_preload(self, capture: tuple[Any, ...]) -> None:
        """Prepare local Markets after paint; the packet expires 60 s after scheduling."""
        if (
            self._loading is not None
            or self._guide_stale
            or not self._cache_commands_current
            or self._markets_preload_attempted != capture
            or not exposed(self.main.tabs, self)
            or self.facet() != "todo"
            or self.main.quitting
            or capture[:3]
            != (self._visible_data_admission(), self._document_navigation, self._cache_context_generation)
            or capture[4] != self._physical_target()[0]
        ):
            return
        if not self.isVisible() or getattr(self.main, "_sheet_reads_suspended", False):
            self._markets_preload_attempted = None
            self._markets_preload_arm = capture
            return
        address, name = self._physical_target()
        key = self._physical_panel_key(capture[3])
        cache = getattr(self.main, "sheet_cache", None)
        if address is None or key is None or cache is None or key.address != address:
            return
        revision = cache.source_revision(address, "markets:here")
        if revision is None:
            return
        if self.markets_panel._fresh_cached_here(key):
            self._markets_preload_epoch += 1
            self._markets_preload_packet = None
            return
        packet = self._markets_preload_packet
        if self._can_rebind_markets_preload(packet, key, revision, capture):
            # The old worker has completed. Give its still-valid facts the
            # newly admitted navigation, without presenting or confirming them.
            self._markets_preload_epoch += 1
            self._markets_preload_packet = (self._markets_preload_epoch, capture, *packet[2:])
            return
        self._markets_preload_epoch += 1
        epoch = self._markets_preload_epoch
        self._markets_preload_packet = None
        started = time.monotonic()
        engine = self.engine

        def compute() -> tuple[Any, ...] | None:
            try:
                source = engine.rare_nearby_source()
                conn = engine._read()
                try:
                    before = conn.execute("PRAGMA data_version").fetchone()
                    selection_status, selection_stamp = market_selection.initial_stamp_strict(conn)
                    facts = engine._markets_here_read(conn, address, name)
                    after = conn.execute("PRAGMA data_version").fetchone()
                finally:
                    conn.close()
                if (
                    before is None
                    or before != after
                    or type(before[0]) is not int
                    or engine.rare_nearby_source() != source
                ):
                    return None
                selection = facts[6]
                if (
                    selection_status not in {"initial", "legacy", "received"}
                    or not isinstance(selection, dict)
                    or selection.get("stamp") != selection_stamp
                ):
                    return None
                hold = engine.live.try_markets_hold(max_entries=128, max_chars=8192)
                if hold is None:
                    return None
                here = engine._markets_here_finish(address, name, facts, prepared_hold=dict(hold))
                return (epoch, capture, key, revision, source, hold, started, here)
            except Exception:  # noqa: BLE001 - a speculative read never affects the visible request
                log.debug("Markets preload refused")
                return None

        def receive(packet: Any) -> None:
            if (
                not isinstance(packet, tuple)
                or len(packet) != 8
                or packet[0] != self._markets_preload_epoch
                or self.facet() != "todo"
                or not exposed(self.main.tabs, self)
                or self._loading is not None
                or self.main.quitting
                or capture[:3]
                != (self._visible_data_admission(), self._document_navigation, self._cache_context_generation)
                or self._physical_target()[0] != address
                or cache.source_revision(address, "markets:here") != revision
                or time.monotonic() - started >= 60
            ):
                navigation_trace.refused("preload_unavailable" if packet is None else "preload_context")
                return
            self._markets_preload_packet = packet
            navigation_trace.admitted("markets_preload")

        self.main._request_markets_preload(self.key, compute, receive)

    def _can_rebind_markets_preload(
        self,
        packet: tuple[Any, ...] | None,
        key: sheet_cache.ProjectionKey,
        revision: tuple[int, ...],
        capture: tuple[Any, ...],
    ) -> bool:
        """Reuse one ready packet only under the current physical and choice context."""
        if not isinstance(packet, tuple) or len(packet) != 8:
            return False
        _, old_capture, old_key, old_revision, source, hold, started, here = packet
        if not isinstance(old_capture, tuple) or len(old_capture) != 5 or len(capture) != 5:
            return False
        if not isinstance(source, tuple) or len(source) != 4 or type(started) not in (int, float):
            return False
        age = time.monotonic() - started
        if (
            old_capture[2:] != capture[2:]
            or old_key != key
            or old_revision != revision
            or not 0 <= age < 60
            or self._physical_target()[0] != key.address
            or self.engine.rare_nearby_ram_key() != (source[0], source[3])
            or not isinstance(here, dict)
            or here.get("required_pad") != self.engine.settings.required_pad
            or here.get("max_age_hours") != self.engine.settings.market_max_age_hours
            or not self.markets_panel._market_choice_safe(here, key.address)
        ):
            return False
        current_hold = self.engine.live.try_markets_hold(max_entries=128, max_chars=8192)
        return current_hold is not None and current_hold == hold

    def _take_markets_preload(self) -> tuple[Any, ...] | None:
        """A click consumes only a packet already ready; a late worker is retired."""
        self._markets_preload_epoch += 1
        self._markets_preload_arm = None
        packet, self._markets_preload_packet = self._markets_preload_packet, None
        return packet

    def _apply_markets_preload(self, packet: tuple[Any, ...] | None) -> bool:
        if packet is None or len(packet) != 8:
            return False
        _, capture, key, revision, source, hold, started, here = packet
        panel, cache = self.markets_panel, getattr(self.main, "sheet_cache", None)
        if (
            cache is None
            or panel.address != key.address
            or panel._cache_key != key
            or cache.source_revision(key.address, "markets:here") != revision
            or capture[:3]
            != (self._visible_data_admission(), self._document_navigation, self._cache_context_generation)
            or self._physical_target()[0] != key.address
            or self._loading is not None
            or time.monotonic() - started >= 60
            or self.engine.rare_nearby_ram_key() != (source[0], source[3])
        ):
            return False
        if (
            not isinstance(here, dict)
            or here.get("required_pad") != self.engine.settings.required_pad
            or here.get("max_age_hours") != self.engine.settings.market_max_age_hours
        ):
            return False
        current_hold = self.engine.live.try_markets_hold(max_entries=128, max_chars=8192)
        if current_hold is None or current_hold != hold:
            return False
        return panel._admit_prepared_here(here)

    def _retire_local_basket(self) -> None:
        for widget, name in (
            (self._local_basket_combo, "activated"),
            (self._local_basket_toggle, "clicked"),
            (self._local_basket_prepare, "clicked"),
        ):
            if widget is not None and shiboken6.isValid(widget):
                widget.blockSignals(True)
                getattr(widget, name).disconnect()
        if self._local_basket_epoch or self._local_basket_combo is not None:
            self._local_basket_epoch += 1
        self._local_basket_binding = None
        self._local_basket_combo = self._local_basket_toggle = None
        self._local_basket_prepare = None
        self._local_basket_showing = False
        while self._local_basket_layout.count():
            item = self._local_basket_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.blockSignals(True)
                widget.setEnabled(False)
                widget.hide()
                widget.deleteLater()
        self._local_basket_bar.hide()
        self._local_basket_hint.hide()

    def _local_basket_actions_current(self, capture: tuple[Any, ...]) -> bool:
        return (
            shiboken6.isValid(self)
            and not self.main._market_strict_verification_required
            and not getattr(self.main, "quitting", False)
            and self.isVisible()
            and exposed(self.main.tabs, self)
            and self.facet() == "todo"
            and self._loading is None
            and self._local_basket_showing
            and capture
            == (
                self._local_basket_scope,
                self._local_basket_epoch,
                self._document_navigation,
                self._local_basket_combo,
                self._local_basket_toggle,
                id(self._local_activity_data),
            )
            and self._local_basket_scope == self._local_basket_scope_value()
            and self.guide_address == self._physical_target()[0]
        )

    @staticmethod
    def _with_basket_section(document: sheet.Document, section: sheet.Section | None) -> sheet.Document:
        key = local_activity_present.BASKET_DETAIL_KEY
        found = any(old.key == key for old in document.sections)
        sections = [
            section if old.key == key else old for old in document.sections if old.key != key or section is not None
        ]
        if not found and section is not None:
            sections.append(section)
        return replace(document, sections=sections)

    def _history_route_action_current(self, capture: tuple[Any, ...]) -> bool:
        """Creating a draft needs the live RAM fence in addition to readable history."""
        cache = getattr(self.main, "sheet_cache", None)
        revision = self._cache_guide_source_revision
        return (
            self._local_basket_actions_current(capture)
            and self._cache_commands_current
            and not self._guide_stale
            and cache is not None
            and revision is not None
            and revision == cache.source_revision(self.guide_address, "guide")
        )

    def _history_route_seed(self) -> rare_circuits.HistorySeedAdmission:
        """Extract identities from the admitted historical owner, never its amounts."""
        rare = next((item for item in self._local_activity_data if item.get("activity_key") == "sell_rare_goods"), {})
        group = rare.get("basket_observations")
        if not isinstance(group, dict):
            return rare_circuits.HistorySeedAdmission(None, ("history_membership_unavailable",))
        basket = next((item for item in group.get("baskets", ()) if item.get("basket_id") == self._local_basket_id), {})
        # Select only the closed new family; other shapes retain their v1 refusal.
        lines = basket.get("lines")
        two_origins = False
        if (
            basket.get("origin_key") is None
            and isinstance(lines, list | tuple)
            and len(lines) == 2
            and all(isinstance(line, Mapping) for line in lines)
        ):
            origins = [line.get("origin_key") for line in lines]
            keys = [line.get("commodity") for line in lines]
            purchases = [line.get("purchase_event_id") for line in lines]
            references = basket.get("purchase_event_ids")
            two_origins = (
                all(
                    isinstance(key, list | tuple)
                    and len(key) == 2
                    and all(type(value) is int and value > 0 for value in key)
                    for key in origins
                )
                and origins[0][1] != origins[1][1]
                and all(isinstance(key, str) and key and key == key.strip() for key in keys)
                and keys[0] != keys[1]
                and all(type(value) is int and value > 0 for value in purchases)
                and purchases[0] != purchases[1]
                and isinstance(references, list | tuple)
                and len(references) == 2
                and all(type(value) is int and value > 0 for value in references)
                and set(references) == set(purchases)
            )
        if two_origins:
            membership = rare_local.history_two_origin_route_membership(group, self._local_basket_id)
            if not membership.admitted:
                return rare_circuits.HistorySeedAdmission(None, membership.reasons)
            return rare_circuits.history_two_origin_route_seed(
                basket,
                membership_admitted=True,
                ordered_purchase_event_ids=membership.ordered_purchase_event_ids,
            )
        membership = rare_local.history_route_membership(group, self._local_basket_id)
        return rare_circuits.history_route_seed(basket, membership_admitted=membership.admitted)

    def _render_local_basket(self, *, reveal: bool = False, show: bool = True) -> None:
        if self.main._market_strict_verification_required:
            self._local_basket_bar.hide()
            self._local_basket_hint.hide()
            return
        if self.facet() != "todo" or not self.isVisible():
            if self._local_basket_combo is not None:
                self._retire_local_basket()
            return
        if not self._documents or self._loading is not None:
            if self._local_basket_combo is not None:
                self._retire_local_basket()
            return
        projection = self._local_consignes_projection
        if projection is not None and projection.failed and self._local_consignes_current(projection.capture):
            if self._local_basket_combo is not None:
                self._retire_local_basket()
            return
        scope = self._local_basket_scope_value()
        if scope != self._local_basket_scope:
            self._retire_local_basket()
            self._local_basket_scope = scope
            self._local_basket_id = None
            self._local_basket_details_open = False
        projection = local_activity_present.basket_projection(
            self._local_activity_data,
            basket_id=self._local_basket_id,
            basket_details=self._local_basket_details_open,
        )
        self._local_basket_projection = projection
        self._local_basket_id = projection["selected_id"]
        self._local_basket_details_open = projection["details_open"]
        document = self._documents.get("synthesis")
        if document is None:
            return
        self._documents["synthesis"] = self._with_basket_section(document, projection["section"])
        visible = self.facet() == "todo" and projection["section"] is not None and scope[1] != (None, None)
        if not visible:
            if self._local_basket_combo is not None:
                self._retire_local_basket()
        else:
            binding = (
                scope,
                id(self._local_activity_data),
                self._local_basket_id,
                self._local_basket_details_open,
                projection["options"],
                projection["proof_line_count"],
            )
            if binding != self._local_basket_binding:
                focus = self.focusWidget()
                focus_role = (
                    "selector"
                    if focus is self._local_basket_combo
                    else "details"
                    if focus is self._local_basket_toggle
                    else "prepare"
                    if focus is self._local_basket_prepare
                    else None
                )
                self._retire_local_basket()
                self._local_basket_epoch += 1
                self._local_basket_binding = binding
                label = QLabel(tr("Panier historique"))
                count = projection["basket_count"]
                if type(count) is int:
                    label.setText(
                        label.text()
                        + " · "
                        + ntr("{0} panier observé", "{0} paniers observés", count).format(
                            combat_present._number(count),
                        )
                    )
                else:
                    label.setText(label.text() + " · " + tr("Données incomplètes"))
                combo = here_qt.ChipCombo()
                combo.blockSignals(True)
                combo.setAccessibleName(tr("Panier historique"))
                combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                combo.setMinimumContentsLength(16)
                for identity, word in projection["options"]:
                    combo.addItem(word, identity)
                combo.setCurrentIndex(max(0, combo.findData(self._local_basket_id)))
                combo.setEnabled(self._local_basket_id is not None)
                toggle = _BasketDetailsButton()
                toggle.blockSignals(True)
                toggle.setCheckable(True)
                toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                proofs = projection["proof_line_count"]
                toggle.setText(
                    ntr("Justificatifs · {0} ligne", "Justificatifs · {0} lignes", proofs).format(
                        combat_present._number(proofs),
                    )
                    if type(proofs) is int
                    else tr("Données incomplètes")
                )
                toggle.setChecked(self._local_basket_details_open)
                toggle.setEnabled(type(proofs) is int and proofs > 0)
                self._local_basket_combo, self._local_basket_toggle = combo, toggle
                prepare = QPushButton(tr("Préparer ce trajet"))
                prepare.blockSignals(True)
                self._local_basket_prepare = prepare
                seed_admission = self._history_route_seed()
                prepare.setEnabled(seed_admission.admitted)
                prepare.setToolTip(
                    tr("Reprendre les ports et les marchandises avec la source de calcul sélectionnée.")
                    if seed_admission.admitted
                    else tr(
                        "Les achats, les ventes ou les ports de ce panier ne sont pas assez établis pour le reprendre."
                    )
                )
                for widget in (label, combo, toggle, prepare):
                    self._local_basket_layout.addWidget(widget)
                self._local_basket_showing = True
                capture = (
                    scope,
                    self._local_basket_epoch,
                    self._document_navigation,
                    combo,
                    toggle,
                    id(self._local_activity_data),
                )

                def choose(index: int) -> None:
                    if not self._local_basket_actions_current(capture):
                        return
                    identity = combo.itemData(index)
                    if sum(key == identity for key, _word in projection["options"]) != 1:
                        return
                    self._local_basket_read += 1
                    self._local_basket_id = identity
                    self._local_basket_details_open = False
                    self._render_local_basket(reveal=True)

                def details(_checked: bool = False) -> None:
                    if not self._local_basket_actions_current(capture):
                        return
                    self._local_basket_read += 1
                    self._local_basket_details_open = toggle.isChecked()
                    self._render_local_basket()

                def prepare_route(_checked: bool = False) -> None:
                    if not self._history_route_action_current(capture):
                        return
                    admission = self._history_route_seed()
                    if admission.seed is not None:
                        self.rare_tools_toggle.setChecked(True)
                        self.rare_circuit.prepare_history(admission.seed)
                        self._guide_scroll.ensureWidgetVisible(self.rare_circuit.panel.title, 0, 12)

                combo.activated.connect(choose)
                toggle.clicked.connect(details)
                prepare.clicked.connect(prepare_route)
                combo.blockSignals(False)
                toggle.blockSignals(False)
                prepare.blockSignals(False)
                if focus_role is not None:
                    {"selector": combo, "details": toggle, "prepare": prepare}[focus_role].setFocus(
                        Qt.FocusReason.OtherFocusReason
                    )
            self._local_basket_bar.show()
            self._local_basket_hint.setText(
                tr(
                    "Un panier regroupe plusieurs marchandises. Pour les cycles de vente à vente, "
                    "consulte “Détail des repères personnels”."
                )
            )
            self._local_basket_hint.show()
        if show and projection["section"] is not None:
            self._local_basket_reveal = reveal
            key = getattr(self, "_cache_active_key", None)
            prose = {"lang": i18n.lang(key.language)} if key is not None else {}
            SystemSheet._show_todo_document(self, **prose)

    def _cache_projection_key(self) -> sheet_cache.ProjectionKey | None:
        """Capture effective dependencies from RAM; a missing address has no shared key."""
        key = self._guide_key()
        target = key[4]
        if target is None or not isinstance(target[0], int) or target[0] <= 0:
            return None
        return sheet_cache.ProjectionKey(
            target[0],
            self.key,
            context=(key, self._acquisition_context()),
            source=(id(self.engine), id(self.rules), getattr(self.main, "_market_selection_stamp", None)),
            language=i18n.current(),
            terms_language=terms.current(),
            prose=repr(key[5]),
        )

    def _panel_cache_projection_key(self) -> sheet_cache.ProjectionKey | None:
        """Keep physical dependencies while excluding the unrelated advice-ship choice."""
        return self._physical_panel_key(self._cache_projection_key())

    @staticmethod
    def _physical_panel_key(key: sheet_cache.ProjectionKey | None) -> sheet_cache.ProjectionKey | None:
        """Project an already captured key without taking another live snapshot."""
        if key is None or len(key.context) != 2:
            return key
        guide_key, physical = key.context
        if type(guide_key) is not tuple or len(guide_key) not in (8, 9):
            return key
        # Advice roles and the shared rare/combat ship do not change the
        # physical market offers, ground observations or their commands.
        retained = guide_key[:6] + guide_key[8 if len(guide_key) == 9 else 7 :]
        return replace(key, context=(retained, physical))

    def _trace_visit(self) -> navigation_trace.Visit | None:
        visit = getattr(self.main, "_navigation_visit", None)
        if (
            visit is None
            or visit.screen != ("guide" if self.follow_current else "consulted")
            or self.main.tabs.currentWidget() is not self
        ):
            return None
        return visit

    def _trace_cache(self, component: str, state: str, address: int | None = None) -> None:
        visit = self._trace_visit()
        if visit is not None and visit.address == address:
            visit.cache(component, state)

    def _trace_content(self, watched: QWidget | None = None, *, powerplay_verified: bool = False) -> None:
        """Record completed active content even when the scroll position clips its first paint."""
        visit = self._trace_visit()
        if visit is None or visit.facet not in {"todo", "mining", "powerplay", "markets", "rules"}:
            return
        if not exposed(self.main.tabs, self) or self.facet() != visit.facet:
            return
        if visit.facet == "markets":
            self.markets_panel.trace_content(visit, watched)
            return
        if visit.facet == "powerplay":
            self._trace_powerplay_content(visit, watched, verified=powerplay_verified)
            return
        history = self._history_facet_views.get(visit.facet)
        verdict = self.verdict_word if visit.facet == "todo" else None
        complete = True
        guide_visit = getattr(self, "_trace_guide_visit", None)
        if history is not None and self._history_guide_preview is not None:
            if self._physical_target()[0] != visit.address or (
                watched is not None and watched is not history.viewport()
            ):
                return
            if visit.facet == "rules" and history.document().isEmpty():
                return
            state, generation = "previous", self._document_navigation
            complete = visit.facet not in ("todo", "rules") or not self._history_guide_preview.history_deferred
        else:
            view = self.facet_texts.get(visit.facet)
            if (
                view is None
                or (watched is not None and watched is not view.viewport() and watched is not verdict)
                or self.guide_address != visit.address
            ):
                return
            if self._loading is not None:
                return
            if visit.facet == "rules" and not getattr(self, "_rules_document_ready", False):
                if (
                    not self._guide_without_history
                    and self.activity_selector.pages
                    and self.activity_selector.box.currentIndex() < 0
                ):
                    # The guide has arrived. Selecting an activity only reads the received pages.
                    visit.end_first_read()
                return
            if not self._facet_html.get(visit.facet):
                return
            state, generation = (
                getattr(self, "_trace_guide_source", "received"),
                getattr(self, "_guide_admitted_seq", 0),
            )
            if visit.facet == "rules":
                generation = generation, self.activity_selector.box.currentData()
            if state == "received" and guide_visit is not visit:
                state = "retained"
            if visit.facet == "todo":
                admission = self._visible_data_admission()
                if admission[0] is None or admission != getattr(self, "_trace_guide_admission", None):
                    return
                generation = admission[1]
            if visit.facet in ("todo", "rules") and self._guide_without_history:
                state = "partial"
                complete = False
        request = getattr(self, "_trace_guide_read", 0)
        painted = watched is not None and watched.isVisible() and not watched.visibleRegion().isEmpty()
        request = request if state in ("received", "partial") and guide_visit is visit else 0
        if verdict is not None and self._history_guide_preview is None and (watched is None or watched is verdict):
            if not self.here_banner_frame.isHidden() and verdict.text():
                revision = generation, verdict.text()
                previous = visit.surfaces.get("todo_verdict")
                if previous is not None and previous[0][0] == generation and previous[0] != revision:
                    visit.prepare_surface("todo_verdict", revision, "updated", navigation_trace.current_request())
                else:
                    visit.prepare_surface("todo_verdict", revision, state, request)
                if painted:
                    visit.paint_surface("todo_verdict")
            if watched is verdict:
                return
        if visit.facet == "todo" and self._history_guide_preview is None:
            # A strategy update can replace the text without a new guide generation.
            # Keep the displayed string in the visit only. The log records state and time.
            revision = generation, self._facet_html["todo"]
            previous = visit.surfaces.get("todo_text")
            if previous is not None and previous[0][0] == generation and previous[0] != revision:
                visit.prepare_surface("todo_text", revision, "updated", navigation_trace.current_request())
            else:
                visit.prepare_surface("todo_text", revision, state, request)
            if painted:
                visit.paint_surface("todo_text")
        visit.content(state, generation, request, painted=painted, complete=complete)

    def _trace_powerplay_content(
        self, visit: navigation_trace.Visit, watched: QWidget | None, *, verified: bool = False
    ) -> None:
        if self._powerplay_shown != visit.address or (
            watched is not None and watched not in self._powerplay_trace_widgets
        ):
            return
        previous = self._powerplay_previous
        if not previous and (
            visit.address not in self._powerplay_details
            or (
                self._loading is not None
                and (self._loading[0] != visit.address or not self._powerplay_details[visit.address])
            )
        ):
            return
        revisions = self.powerplay_panel.render_revisions
        displayed = visit.available
        read = getattr(self, "_trace_powerplay_read", 0)
        qualification = visit.number, previous
        if getattr(self, "_trace_powerplay_qualification", None) != qualification:
            self._trace_powerplay_qualification = qualification
            visit.note(
                "qualification", "powerplay", "previous" if previous else "admitted", request=read if verified else 0
            )
        if displayed is None or displayed[1] != revisions:
            state = "previous" if previous else getattr(self, "_trace_powerplay_source", "received")
            request = read if state == "received" else 0
            if displayed is not None and not previous and not verified:
                state = "updated"
                request = navigation_trace.current_request()
            self._powerplay_display_read = request
            changed = set()
            for surface, name in self._powerplay_trace_widgets.items():
                index = 1 if name == "powerplay_text" else 0
                if index == 0 and (surface.isHidden() or self.powerplay_panel.charts_scroll.isHidden()):
                    continue
                if displayed is None or displayed[1][index] != revisions[index]:
                    changed.add(name)
                    visit.prepare_surface(name, revisions[index], state, request)
            self._powerplay_changed_surfaces = changed
        else:
            state = displayed[0]
            if verified:
                visit.note(
                    "verified",
                    "powerplay",
                    "already_displayed" if visit.painted == displayed else "awaiting_paint",
                    request=read,
                )
        name = self._powerplay_trace_widgets.get(watched)
        painted = watched is not None and watched.isVisible() and not watched.visibleRegion().isEmpty()
        visit.content(
            state, revisions, self._powerplay_display_read, painted=painted and name in self._powerplay_changed_surfaces
        )
        if painted and name is not None:
            visit.paint_surface(name)

    def _physical_target(self) -> tuple[int | None, str | None]:
        """Read navigation from RAM without admitting a calculation or its commands."""
        return self._guide_target() or (None, None)

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._sync_failed_rig_watch()
        self.sync_advice_fleet()
        self.rare_circuit.sync()
        self._render_local_basket()
        if self._local_basket_showing:
            self._cache_restore_reading()

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._retire_mining_quotes()
        self._retire_local_basket()
        self.stop_advice_fleet()
        self.stop_personal_powerplay()
        super().closeEvent(event)

    def stop_advice_fleet(self) -> None:
        """Revoke native inventory callbacks before the sheet or window closes."""
        self._fleet_closed = True
        self._fleet_seq += 1
        self._fleet_pending = None
        self._fleet_retry_timer.stop()
        self._fleet_retry_stamp = None

    def _retry_advice_fleet(self) -> None:
        """Retry a temporary inventory refusal without clearing received ship choices."""
        stamp = self._fleet_retry_stamp
        if (
            self._fleet_closed
            or stamp is None
            or stamp != getattr(self.engine, "advice_fleet_context_stamp", None)
            or stamp != self._fleet_failed
            or not self.isVisible()
            or self.facet() != "todo"
        ):
            return
        self._fleet_retry_stamp = None
        self.sync_advice_fleet(retry=True)

    def _render_advice_fleet(self) -> None:
        self.fleet_selector.setVisible(self.facet() == "todo")
        self.fleet_selector.receive(
            self._fleet_snapshot,
            getattr(self.engine, "estimate_ship_stamp", (None,))[0],
            loading=self._fleet_pending is not None,
            failed=self._fleet_failed is not None,
            rare_source=getattr(self.engine, "rare_plan_source", "session"),
        )

    def arrange_advice_sources(self, mode: str) -> None:
        """Keep activity advice first; detailed route controls retain their owner."""
        column = self.here_docs_holder.layout()
        if column.indexOf(self.fleet_selector) != 1:
            column.insertWidget(1, self.fleet_selector)

    def _toggle_rare_tools(self, checked: bool) -> None:
        """Keep detailed tools available without competing with the activity overview."""
        focused = QApplication.focusWidget()
        if not checked and focused is not None and self.rare_tools_body.isAncestorOf(focused):
            self.rare_tools_toggle.setFocus(Qt.FocusReason.OtherFocusReason)
        self.rare_tools_body.setVisible(checked)
        self.rare_tools_toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
        self.rare_circuit._update_retry_button()

    def sync_advice_fleet(self, *, retry: bool = False) -> None:
        """One native inventory receipt owns this selector, independent of guide and rare source."""
        if self._fleet_closed or getattr(self.main, "quitting", False):
            return
        self.fleet_selector.setVisible(self.facet() == "todo")
        stamp = getattr(self.engine, "advice_fleet_context_stamp", None)
        if stamp != self._fleet_desired:
            self._fleet_desired = stamp
            self._fleet_seq += 1
            self._fleet_pending = self._fleet_failed = None
            self._fleet_retry_timer.stop()
            self._fleet_retry_stamp = None
            self._fleet_retry_count = 0
        if not self.isVisible() or self.facet() != "todo":
            return
        if self._fleet_retry_stamp == stamp and not self._fleet_retry_timer.isActive():
            self._fleet_retry_stamp = None
            retry = True
        if stamp is None or self._fleet_received == stamp or (self._fleet_failed == stamp and not retry):
            self._render_advice_fleet()
            return
        if self._fleet_pending == stamp:
            self._render_advice_fleet()
            return
        if _defer_window_read(self, "fleet"):
            return
        self._fleet_pending = stamp
        self._fleet_seq += 1
        request = (self._fleet_seq,)
        self._render_advice_fleet()

        def compute() -> Any:
            try:
                try:
                    return self.engine.advice_fleet(request=request, context_stamp=stamp)
                except AdviceFleetReadInvalidated:
                    # Retry this invalidated read once with the original request and context stamp.
                    return self.engine.advice_fleet(request=request, context_stamp=stamp)
            except AdviceFleetReadInvalidated:
                return {"request": request, "context_stamp": stamp, "error": True, "retryable": True}
            except Exception:  # noqa: BLE001 - retain the request's own failure, never a fabricated inventory
                return {"request": request, "context_stamp": stamp, "error": True}

        def receive(result: Any) -> None:
            if (
                not shiboken6.isValid(self)
                or self._fleet_closed
                or getattr(self.main, "quitting", False)
                or request[0] != self._fleet_seq
                or self._fleet_pending != stamp
                or getattr(self.engine, "advice_fleet_context_stamp", None) != stamp
            ):
                return
            if not isinstance(result, dict) or result.get("request") != request or result.get("context_stamp") != stamp:
                return
            self._fleet_pending = None
            if result.get("error") or not isinstance(result.get("fleet"), dict):
                self._fleet_failed = stamp
                if result.get("retryable") is True and self._fleet_retry_count < 3:
                    delay = (1000, 5000, 15000)[self._fleet_retry_count]
                    self._fleet_retry_count += 1
                    self._fleet_retry_stamp = stamp
                    self._fleet_retry_timer.start(delay)
            else:
                self._fleet_received = stamp
                self._fleet_failed = None
                self._fleet_snapshot = deepcopy(result["fleet"])
                self._fleet_retry_timer.stop()
                self._fleet_retry_stamp = None
                self._fleet_retry_count = 0
            if self.isVisible() and self.facet() == "todo":
                self._render_advice_fleet()

        self.main._request_view(self._view("fleet"), compute, receive)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self._mining_opened_at = self._mining_paint_times = None
        self._cancel_mining_check()
        # A folded child receives no hide event when its sheet disappears.
        if not self.rare_circuit._stopped:
            self.rare_circuit._reset_delay()
        self._cache_save_reading()
        self._retire_local_basket()
        controller = getattr(self.main, "guide", None)
        if controller is not None:
            controller.watch(self, False)
        super().hideEvent(event)

    def _loading_powerplay_key(self) -> sheet_cache.ProjectionKey | None:
        """Share the pending guide's key only after its market, fleet and navigation are known."""
        if (
            self._loading is None
            or self._guide_origin_pending is not None
            or self._cache_guide_pending is None
            or self.main._market_strict_verification_required
            or getattr(self.main, "_market_selection_stamp", None) is None
            or self.engine.role_snapshot() is None
        ):
            return None
        key = self._cache_projection_key()
        if key is None or key.address != self._loading[0]:
            return None
        revision = self.main.sheet_cache.source_revision(key.address, "guide")
        return key if self._guide_pending_for(key, revision) else None

    def _powerplay_cache_key(self) -> sheet_cache.ProjectionKey | None:
        """Reuse the verified guide key throughout loading and key physical failures separately."""
        address, _name = self._physical_target()
        key = self._cache_active_key or self._loading_powerplay_key()
        return key if key is not None and key.address == address else self._panel_cache_projection_key()

    @staticmethod
    def _valid_powerplay_prose_key(value: Any) -> bool:
        """Accept only the primitive language identity paired with a document."""
        return (
            type(value) is tuple
            and len(value) == 3
            and type(value[0]) is str
            and value[0] in terms.LANGS
            and type(value[1]) is str
            and value[1] in terms.LANGS
            and type(value[2]) is int
            and value[2] >= 1
        )

    def _powerplay_projection_prose_key(self, key: sheet_cache.ProjectionKey | None) -> tuple[str, str, int] | None:
        """Capture request prose on the UI thread, reusing its guide version."""
        if key is None:
            return rank_prose.RankProseContext(i18n.interface(), terms.current()).key
        version = rank_prose.PROSE_VERSION
        guide = key.context[0] if key.context else None
        captured = guide[5] if type(guide) is tuple and len(guide) > 5 else None
        if self._valid_powerplay_prose_key(captured) and captured[:2] == (key.language, key.terms_language):
            version = captured[2]
        value = key.language, key.terms_language, version
        return value if self._valid_powerplay_prose_key(value) else None

    def _powerplay_context_matches(self, detail: Any, prose_key: Any, key: Any, error: Any = None) -> bool:
        """An older document belongs to another context only under an explicit failure."""
        if detail is None:
            return True
        if not self._valid_powerplay_prose_key(prose_key):
            return False
        return (
            key is None
            or prose_key == self._powerplay_projection_prose_key(key)
            or (type(error) is str and bool(error))
        )

    def _restore_powerplay_value(self, key: sheet_cache.ProjectionKey, received: Any) -> None:
        """Restore a document and its captured prose together, keeping original dates."""
        value = received.value
        cache = getattr(self.main, "sheet_cache", None)
        revision = value.get("source_revision")
        if value.get("scope_revision", self.main._powerplay_scope_revision) != self.main._powerplay_scope_revision:
            return
        if (
            received.dirty
            or cache is None
            or revision is None
            or revision != cache.source_revision(key.address, "powerplay")
        ):
            self._trace_cache("powerplay", "dirty" if received.dirty else "revision", key.address)
            if cache is not None and revision is not None:
                self._restore_previous_powerplay(key, received)
            return
        detail, prose_key, error = value.get("detail"), value.get("prose_key"), value.get("error")
        if not self._powerplay_context_matches(detail, prose_key, key, error):
            self._trace_cache("powerplay", "context", key.address)
            return
        self._trace_cache("powerplay", "hit", key.address)
        self._trace_powerplay_source = "cache"
        self._trace_powerplay_read = 0
        self._powerplay_cache_admission = received.admission
        if detail is not None:
            self._powerplay_details[key.address] = detail
            self._powerplay_prose_key = prose_key
        if error:
            self._powerplay_errors[key.address] = error
        self._powerplay_value_revisions[key.address] = revision
        if not received.dirty and received.received_at is not None:
            self._powerplay_requested_at[key.address] = received.received_at

    def _powerplay_display_identity(
        self, address: int | None, key: sheet_cache.ProjectionKey | None
    ) -> tuple[Any, ...]:
        return (
            address,
            self._document_navigation,
            key,
            self.main._powerplay_scope_revision,
            i18n.current(),
            terms.current(),
        )

    def _restore_previous_powerplay(self, key: sheet_cache.ProjectionKey, received: sheet_cache.CachedValue) -> None:
        """Show an independently observed detail for this visit, with its old commands revoked."""
        value = received.value
        identity = self._powerplay_display_identity(key.address, key)
        if (
            not received.presented
            or self.facet() != "powerplay"
            or not exposed(self.main.tabs, self)
            or self._physical_target()[0] != key.address
            or key != self._powerplay_cache_key()
            or value.get("scope_revision") != self.main._powerplay_scope_revision
            or self.main._market_strict_verification_required
            or value.get("market_stamp") != self.main._market_selection_stamp
            or (
                self._powerplay_previous
                and self._powerplay_shown == key.address
                and self._powerplay_shown_identity == identity
            )
        ):
            return
        detail, prose_key = value.get("detail"), value.get("prose_key")
        if not detail or prose_key != self._powerplay_projection_prose_key(key):
            return
        self._drop_powerplay_personal()
        self._invalidate_powerplay_decisions()
        self._powerplay_previous = True
        self._powerplay_shown = key.address
        self._powerplay_shown_identity = identity
        self._powerplay_shown_html = self._powerplay_html(detail, historical_prose=prose_key)
        self.powerplay_panel.show_detail(detail, self._powerplay_shown_html)
        self._show_previous_powerplay("updating")

    def _retire_stale_powerplay_value(self, address: int | None) -> bool:
        """Retire an admitted value whose source fence can no longer prove its origin."""
        cache = getattr(self.main, "sheet_cache", None)
        if (
            cache is None
            or address is None
            or (address not in self._powerplay_details and address not in self._powerplay_errors)
        ):
            return False
        revision = self._powerplay_value_revisions.get(address)
        if revision is not None and revision == cache.source_revision(address, "powerplay"):
            return False
        self._powerplay_details.pop(address, None)
        self._powerplay_errors.pop(address, None)
        self._powerplay_requested_at.pop(address, None)
        self._powerplay_value_revisions.pop(address, None)
        self._invalidate_powerplay_decisions()
        was_shown = (
            self._powerplay_shown == address
            and self._powerplay_shown_identity == self._powerplay_display_identity(address, self._powerplay_cache_key())
        )
        previous_html = self._powerplay_shown_html if was_shown else ""
        self._powerplay_shown_html = ""
        if was_shown:
            self._powerplay_previous = True
        elif self._powerplay_shown == address:
            self._powerplay_shown = None
            self._powerplay_shown_identity = None
            self._powerplay_previous = False
        context = self._personal_powerplay_context()
        pending_current = (
            self._powerplay_pending == address
            and self._powerplay_pending_context is not None
            and self._powerplay_pending_context == (context[:6], context[7:])
        )
        if pending_current:
            self._drop_powerplay_personal()
        else:
            self.personal_powerplay_context_changed()
        if was_shown:
            self._powerplay_shown_html = previous_html
            self._show_previous_powerplay("updating" if pending_current else "previous")
        return True

    def _show_previous_powerplay(self, state: str, error: str = "") -> None:
        """Qualify a previously displayed independent result without restoring it as current."""
        if not self._powerplay_previous:
            return
        address = self._physical_target()[0]
        if self._powerplay_shown_identity != self._powerplay_display_identity(address, self._powerplay_cache_key()):
            self._powerplay_previous = False
            self._powerplay_shown = None
            self._powerplay_shown_identity = None
            self._powerplay_shown_html = ""
            self._powerplay_global_notice.hide()
            if self.facet() == "powerplay" and exposed(self.main.tabs, self):
                self.powerplay_panel.show_waiting("")
                self._powerplay_personal_dirty = False
            else:
                self._powerplay_personal_dirty = True
            return
        if self.facet() != "powerplay" or not exposed(self.main.tabs, self):
            self._powerplay_personal_dirty = True
            return
        labels = {
            "previous": tr("Résultat précédent"),
            "updating": tr("Résultat précédent · actualisation en cours"),
            "failed": tr("Résultat précédent · échec de l’actualisation"),
        }
        self._powerplay_global_notice.setText(labels[state])
        self._powerplay_global_notice.setStyleSheet(f"color: {theme.color('warn')};")
        self._powerplay_global_notice.show()
        self.powerplay_panel.show_text(error + self._powerplay_shown_html)
        self._powerplay_personal_dirty = False
        self._trace_content()

    def _advance_powerplay_request(self) -> None:
        if self._powerplay_cancel is not None:
            self._powerplay_cancel.set()
            self._powerplay_cancel = None
        self._powerplay_seq += 1
        self._powerplay_poll_after = 0.0

    def leave_powerplay(self) -> None:
        """Stop verifying a displayed result once its visit ends. A later visit can verify it again."""
        address = self._powerplay_pending
        if address is not None and self._powerplay_shown == address:
            self._advance_powerplay_request()
            self._powerplay_requested_at.pop(address, None)
            self._powerplay_pending = None
            self._powerplay_pending_context = None
            self._powerplay_personal_reacquire = True

    def powerplay_scope_changed(self) -> None:
        """Revoke an older faction or profile before its detail can be shown again."""
        self._advance_powerplay_request()
        self._powerplay_pending = None
        self._powerplay_pending_context = None
        self._powerplay_details.clear()
        self._powerplay_errors.clear()
        self._powerplay_requested_at.clear()
        self._powerplay_value_revisions.clear()
        self._powerplay_shown = None
        self._powerplay_shown_identity = None
        self._powerplay_previous = False
        self._powerplay_shown_html = ""
        self._powerplay_global_notice.hide()
        self._invalidate_powerplay_decisions()
        self._drop_powerplay_personal()
        self.powerplay_panel.show_waiting("")

    def _invalidate_powerplay_decisions(self) -> None:
        """Revoke old row gestures before a changed detail can be acted on."""
        if hasattr(self, "powerplay_panel"):
            self.powerplay_panel.focus_box.invalidate_decisions()
            self.powerplay_panel._detail_render_key = None

    def _visible_data_admission(self) -> tuple[Any, ...]:
        """Use the original receipt during a distinct, current presentation activation."""
        if getattr(self, "_history_guide_preview", None) is not None:
            return None, None
        failed = self._cache_failed_presentation
        if failed is not None:
            original, failure, navigation, languages = failed
            if (
                navigation != self._document_navigation
                or languages != (i18n.current(), terms.current())
                or failure != (self._guide_admitted_key, self._guide_admitted_seq)
                or self._guide_admissions.get(failure[0]) != failure[1]
            ):
                return None, None
            return original
        activation = self._cache_activation
        if activation is not None:
            original, navigation, languages = activation
            if navigation != self._document_navigation or languages != (i18n.current(), terms.current()):
                return None, None
            key, seq = original
            if getattr(self, "_guide_admissions", {}).get(key) != seq:
                return None, None
            return original
        return getattr(self, "_guide_admitted_key", None), getattr(self, "_guide_admitted_seq", None)

    def invalidate_cache(
        self, address: int | None = None, *, sections: tuple[str, ...] | None = None, invalidate_shared: bool = True
    ) -> None:
        """Keep dated facts but revoke incompatible commands immediately."""
        cache = getattr(self.main, "sheet_cache", None)
        if cache is not None and invalidate_shared:
            cache.invalidate(address, sections=sections)
        if (
            self._retained_guide_read is not None
            and self._cache_guide_pending is not None
            and (sections is None or "guide" in sections)
        ):
            key = self._cache_guide_pending[0]
            if address is None or (key is not None and key.address == address):
                self._release_retained_guide()
        history_changed = bool(
            getattr(self, "_history_guide_preview", None) is not None and self._retire_changed_history()
        )
        if (
            address is None
            or (self._cache_active_key is not None and self._cache_active_key.address == address)
            or self._physical_target()[0] == address
        ):
            if sections is None or "guide" in sections:
                SystemSheet._retire_guide_commands(self)
                self._invalidate_acquisition_copy()
                self._retire_mining_quotes(expired=True)
            if sections is None or any(section.startswith("markets:") for section in sections):
                self.markets_panel.invalidate_commands()
            if sections is None or "ground:survey" in sections:
                self.ground_panel.invalidate_commands()
            if sections is None or "powerplay" in sections:
                self._invalidate_powerplay_decisions()
            if (
                (sections is None or "powerplay" in sections)
                and hasattr(self, "powerplay_panel")
                and not getattr(self, "_powerplay_stopping", False)
                and self.isVisible()
                and exposed(self.main.tabs, self)
                and self.facet() == "powerplay"
            ):
                pending = self._powerplay_invalidation_wake is not None
                self._powerplay_invalidation_wake = (self._document_navigation, self._physical_target()[0])
                if not pending:

                    def refresh_visible_detail() -> None:
                        capture = self._powerplay_invalidation_wake
                        self._powerplay_invalidation_wake = None
                        if (
                            capture is not None
                            and not self._powerplay_stopping
                            and self._loading is None
                            and self.isVisible()
                            and exposed(self.main.tabs, self)
                            and self.facet() == "powerplay"
                            and capture == (self._document_navigation, self._physical_target()[0])
                        ):
                            self._show_powerplay()

                    QTimer.singleShot(0, self, refresh_visible_detail)
        if history_changed:
            self._guide_event()

    def _local_consignes_frame(self) -> tuple[Any, ...]:
        """Capture only RAM identities of the guide and local guidance being presented."""
        cache = getattr(self.main, "sheet_cache", None)
        controller = getattr(self.main, "bgs_goal_ui", None)
        address = self.guide_address
        return (
            self._visible_data_admission(),
            self._cache_projection_key(),
            cache.source_revision(address, "guide") if cache is not None else None,
            address,
            self._document_navigation,
            i18n.current(),
            terms.current(),
            controller.generation_for(address) if controller is not None and address is not None else None,
            controller.read_error_for(address) if controller is not None and address is not None else None,
            self.engine.ranking_epoch(),
        )

    def _local_consignes_current(self, capture: tuple[Any, ...]) -> bool:
        return (
            not self.main._market_strict_verification_required
            and self._loading is None
            and capture[0][0] is not None
            and capture[0][1] is not None
            and capture == self._local_consignes_frame()
            and capture[1] == self._cache_active_key
        )

    @staticmethod
    def _with_local_consignes(value: dict[str, Any], projection: _LocalConsignesProjection) -> dict[str, Any]:
        """Replace only local cards and their qualified todo presentation."""
        documents = dict(value["documents"])
        if not projection.failed and projection.document is not None:
            documents["cards"] = projection.document
        return {
            **value,
            "documents": documents,
            "facets_html": {**value["facets_html"], "todo": projection.html},
            "fallback_facets_html": {
                **value.get("fallback_facets_html", value["facets_html"]),
                "todo": projection.html,
            },
            "local_consignes_failed": projection.failed,
        }

    def _accept_local_consignes(self, projection: _LocalConsignesProjection) -> None:
        if not self._local_consignes_current(projection.capture):
            return
        self._local_consignes_projection = projection
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is None or key is None:
            return
        section = cache.latest_guide_section(key)
        received = cache.get(key, section)
        if (
            received is None
            or received.admission != projection.capture[0]
            or received.value.get("cache_source_revision") != projection.capture[2]
        ):
            return  # Absent, dirty or different native data cannot become a local success.
        if self._local_basket_epoch and not projection.failed:
            # The shared value retains the canonical document, never this reader's selected basket.
            canonical = {**received.value["documents"], "cards": projection.document}
            language = i18n.lang(key.language)
            document = present.here_facets(canonical, only="todo", lang=language)["todo"]
            projection = replace(
                projection, html=present.facet_html(document, "todo", theme.html_colors(), lang=language)
            )
            self._local_consignes_projection = projection
        cache.put(
            key,
            section,
            self._with_local_consignes(received.value, projection),
            admission=received.admission,
            received_at=received.received_at,
        )

    def _cache_store_guide(self, payload: dict[str, Any], admission: tuple[Any, ...]) -> None:
        """Retain successful values only after the native worker's actual admission."""
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is None or key is None or admission != self._visible_data_admission():
            return
        excluded = {"key", "seq", "reference_navigation", "facet_reference", "bgs_goal_context", "cache_projection_key"}
        excluded.add("cache_requested_at")
        excluded.add("mining_read_times")
        values = {name: value for name, value in payload.items() if name not in excluded}
        projection = self._local_consignes_projection
        if (
            projection is not None
            and (projection.failed or projection.document is not None)
            and self._local_consignes_current(projection.capture)
        ):
            values = self._with_local_consignes(values, projection)
        values = sheet_cache.compact_guide_passages(values)
        saved = cache.put_guide(
            key,
            values,
            admission=admission,
            received_at=payload.get("cache_requested_at", self._guide_requested_at),
        )
        visit = SystemSheet._trace_visit(self)
        if visit is not None and visit.address == key.address:
            visit.cache("guide_store", "stored" if saved else "refused")
        if self._cache_guide_source_revision != cache.source_revision(key.address, "guide"):
            cache.invalidate(key.address, sections=("guide",))
            SystemSheet._retire_guide_commands(self)
            self._invalidate_acquisition_copy()
            self._retire_mining_quotes(expired=True)

    @staticmethod
    def _history_role_key(key: sheet_cache.ProjectionKey | None) -> tuple[Any, ...] | None:
        if key is None or len(key.context) != 2:
            return None
        guide, physical = key.context
        if type(guide) is not tuple or len(guide) != 9:
            return None
        role = guide[7]
        if type(role) is not tuple or not role or role[0] not in ("pending", "received"):
            return None
        if len(role) != (3 if role[0] == "pending" else 5):
            return None
        return replace(key, context=(guide[:7] + (None,) + guide[8:], physical)), role

    def _history_cache_candidate(self) -> tuple[Any, Any] | None:
        """Find one actually received value differing only by pending roles."""
        if self.main._market_strict_verification_required:
            return None
        cache, requested = getattr(self.main, "sheet_cache", None), self._cache_projection_key()
        current = self._history_role_key(requested)
        if cache is None or current is None or current[1][0] != "pending":
            return None
        candidates = []
        for key in cache.keys():
            old = self._history_role_key(key)
            if (
                old is not None
                and old[0] == current[0]
                and old[1][0] == "received"
                and old[1][1] == current[1][1]
                and "guide" in cache.sections(key)
            ):
                candidates.append(key)
        if len(candidates) != 1:
            return None
        source = candidates[0]
        received = cache.get(source, cache.latest_guide_section(source), allow_dirty=True)
        if received is None or received.value.get("cache_source_revision") != cache.source_revision(
            source.address, "guide"
        ):
            return None
        original, sequence = received.admission
        if getattr(self, "_guide_admissions", {}).get(original) != sequence:
            return None
        controller = getattr(self.main, "bgs_goal_ui", None)
        if controller is not None and (
            received.value.get("bgs_facts_generation") != controller.generation_for(source.address)
            or received.value.get("bgs_read_error") != controller.read_error_for(source.address)
        ):
            return None
        return source, received

    def _history_preview_current(self) -> bool:
        preview = self._history_guide_preview
        cache = getattr(self.main, "sheet_cache", None)
        if preview is None or cache is None or self.main._market_strict_verification_required:
            return False
        requested = self._cache_projection_key()
        if preview.navigation != self._document_navigation:
            return False
        if preview.before_mining:
            return requested == preview.source and cache.retains_complete_guide(
                preview.source, preview.admission, preview.revision
            )
        if preview.source_revision != cache.source_revision(preview.source.address, "guide"):
            return False
        old, current = self._history_role_key(preview.requested), self._history_role_key(requested)
        if old is None or current is None or old[0] != current[0] or old[1][1] != current[1][1]:
            return False
        received = cache.get(preview.source, cache.latest_guide_section(preview.source), allow_dirty=True)
        if (
            received is None
            or received.admission != preview.admission
            or received.revision != preview.revision
            or self._guide_admissions.get(preview.admission[0]) != preview.admission[1]
        ):
            return False
        controller = getattr(self.main, "bgs_goal_ui", None)
        return controller is None or (
            received.value.get("bgs_facts_generation") == controller.generation_for(preview.source.address)
            and received.value.get("bgs_read_error") == controller.read_error_for(preview.source.address)
        )

    def _hide_history_guide(self) -> None:
        if self._history_guide_preview is not None:
            self.evaluation_age.setText("")
            self.evaluation_age.setVisible(False)
        self._history_guide_preview = None
        for stack in self._history_facet_stacks.values():
            stack.setCurrentIndex(0)

    def _retire_changed_history(self) -> bool:
        """Keep a dated full guide readable while a new observation triggers its replacement."""
        preview = self._history_guide_preview
        if preview is None:
            return False
        if self._history_preview_current():
            if not preview.before_mining:
                return False
            revision = self.main.sheet_cache.source_revision(preview.source.address, "guide")
            if preview.source_revision == revision:
                return False
            self._history_guide_preview = replace(preview, source_revision=revision)
            self._guide_stale = True
            return True
        target = self._guide_target()
        if target is None:
            self._hide_history_guide()
        else:
            self._show_loading(*target)
            # Physical facets have their own admissions and can keep working
            # while a replacement guide is pending.
            self._end_loading()
            self._receive_failed_physical({})
        self._guide_stale = True
        return True

    def _show_history_guide(self, source: Any, received: Any, *, before_mining: bool = False) -> None:
        """Present the old documents as read-only text without admitting their commands."""
        requested = self._cache_projection_key()
        cache = self.main.sheet_cache
        model = received.value
        identity = model.get("header_copy_identity")
        self._history_guide_preview = _HistoricalGuide(
            requested,
            source,
            received.admission,
            received.revision,
            cache.source_revision(source.address, "guide"),
            self._document_navigation,
            bool(model.get("activity_history_deferred")),
            before_mining=before_mining,
            system_name=identity[1] if identity and identity[0] == source.address else None,
        )
        evaluation_at = model.get("evaluation_snapshot_at")
        notice = tr(CACHE_CURRENT_WORDS)
        if present.valid_snapshot_time(evaluation_at):
            evaluation_text = tr("Évaluations locales du {0} · actualité non garantie").format(
                present._fmt_moment(evaluation_at)
            )
            notice += "\n" + evaluation_text
            self.evaluation_age.setText(evaluation_text)
            self.evaluation_age.setVisible(True)
        else:
            self.evaluation_age.setText("")
            self.evaluation_age.setVisible(False)
        for key, view in self._history_facet_views.items():
            self._history_facet_notices[key].setText(notice)
            document = model["facets_html"].get(key, "")
            pages = model.get("activity_readings") or {}
            if key == "todo":
                links = activity_rule_links.ActivityRuleLinks.for_rows(
                    model.get("activity_target_rules") or {}, i18n.lang(source.language), source.terms_language, pages
                )
                if links:
                    document = links.render(document, active=False)
            elif key == "rules":
                self._history_activity_selector.receive(pages, source.address, model.get("default_activity_reading"))
                if before_mining:
                    reading = cache.get_reading(source, self.key, "rules")
                    if reading is not None:
                        self._history_activity_selector.choose(dict(reading.extra).get("activity_reading"))
                document = self._history_activity_selector.document(document)
            view.setHtml(rich(document))
            # The old document keeps its tables and emphasis, but none of its
            # link styling should invite a command that is no longer admitted.
            cursor = QTextCursor(view.document())
            block = view.document().begin()
            while block.isValid():
                fragments = block.begin()
                while not fragments.atEnd():
                    fragment = fragments.fragment()
                    if fragment.isValid() and fragment.charFormat().isAnchor():
                        cursor.setPosition(fragment.position())
                        cursor.setPosition(fragment.position() + fragment.length(), QTextCursor.MoveMode.KeepAnchor)
                        plain = QTextCharFormat()
                        plain.setAnchor(False)
                        plain.setAnchorHref("")
                        plain.setFontUnderline(False)
                        plain.setForeground(QColor(theme.color("text")))
                        cursor.mergeCharFormat(plain)
                    fragments += 1
                block = block.next()
            self._history_facet_stacks[key].setCurrentIndex(1)
        self._end_loading()
        self._receive_failed_physical({})
        self.here_line.setText(tr(CACHE_CURRENT_WORDS))
        self.scenario_bar.hide()
        self.rare_circuit.panel.hide()
        self._trace_content()

    def _try_cached_guide(self, *, opening_mining: bool = False) -> bool:
        """Present compatible values without changing worker order or replaying its payload."""
        if self.main._market_strict_verification_required:
            return False
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_projection_key()
        self._observe_cache_context(key)
        if cache is None or key is None:
            return False
        needs_history = self.facet() in ("todo", "rules")
        section = "guide" if needs_history else cache.latest_guide_section(key)
        received = cache.get(key, section, allow_dirty=True)
        if received is None:
            self._trace_cache("guide", "miss", key.address)
            return False
        original_key, seq = received.admission
        remembered = getattr(self, "_guide_admissions", {}).get(original_key)
        controller = getattr(self.main, "bgs_goal_ui", None)
        model = received.value
        if model.get("activity_history_deferred") and self.facet() == "rules":
            self._trace_cache("guide", "needs_history", key.address)
            return False
        epoch_current = self.engine.ranking_epoch_matches(model.get("ranking_epoch"))
        source_revision = cache.source_revision(key.address, "guide")
        context_current = controller is None or (
            model.get("bgs_facts_generation") == controller.generation_for(key.address)
            and model.get("bgs_read_error") == controller.read_error_for(key.address)
        )
        fresh = (
            not received.dirty
            and not received.superseded_by_mining
            and epoch_current
            and model.get("cache_source_revision") == source_revision
            and remembered == seq
            and context_current
            and received.received_at is not None
            and time.monotonic() - received.received_at < POWERPLAY_REFRESH_SECONDS
        )
        self._trace_cache("guide", "hit" if fresh else "dated", key.address)
        pending_lacks_history = (
            needs_history and not model.get("activity_history_deferred") and self._guide_requested_without_history
        )
        already_pending = self._guide_pending_for(key, source_revision) and not pending_lacks_history
        if needs_history and received.superseded_by_mining:
            if self.guide_address != key.address and not already_pending:
                self._show_loading(*self._physical_target())
            self._retire_guide_commands()
            self._invalidate_acquisition_copy()
            self._retire_mining_quotes(expired=True)
            self._show_history_guide(key, received, before_mining=True)
            if not already_pending:
                self.refresh_guide()
            return True
        if not already_pending:
            self._cache_guide_pending = None
        changed = (self.guide_address != key.address or self._loading is not None) and not already_pending
        if changed:
            self._mining_opened_at = self._mining_paint_times = None
            self._combat_seq += 1
            self._combat_pending = False
            self._advance_powerplay_request()
            self._powerplay_pending = None
            self._advance_document_navigation()
            self._facet_reference_generation += 1
            self._selling_signature = None
            self._facet_reference = None
        self._cache_active_key = key
        self._cache_failed_presentation = None
        self._cache_activation = (received.admission, self._document_navigation, (i18n.current(), terms.current()))
        self._cache_commands_current = fresh
        self._cache_guide_source_revision = model.get("cache_source_revision")
        self._observed_admission = (
            *received.admission,
            self._document_navigation,
            i18n.current(),
            terms.current(),
        )
        self._end_loading()
        self._position = model.get("position")
        self._guide_requested_at = received.received_at or 0.0
        self._guide_stale = not fresh
        reference = None
        stations = model.get("station_details")
        if stations is not None and stations.state != "unavailable":
            reference = sheet.FacetReference(
                key.address, self._facet_reference_generation, i18n.lang(key.language).tr(present.SELLING_MARKETS_LINK)
            )
        model["facet_reference"] = reference
        if reference is not None:
            language = i18n.lang(key.language)
            compact = present.here_facets(
                model["documents"],
                only="mining",
                selling_reference=reference,
                mining_candidate=model["candidate"],
                lang=language,
                terms_code=key.terms_language,
            )
            model["facets_html"]["mining"] = present.facet_html(
                compact["mining"], "mining", theme.html_colors(), lang=language, interactive_quotes=True
            )
        self._restore_cached_submodels()
        self._render_received_guide(model, received.admission, cached=True)
        self._cache_restore_reading()
        if not fresh:
            self._invalidate_acquisition_copy()
            self.here_line.setText(tr(CACHE_CURRENT_WORDS))
        mining_opened = self.facet() == "mining" and (opening_mining or self._mining_from_powerplay == key.address)
        if not already_pending and (not fresh or mining_opened):
            self.refresh_guide()
        return True

    def _guide_pending_for(self, key: sheet_cache.ProjectionKey | None, source_revision: Any) -> bool:
        pending = self._cache_guide_pending
        return bool(
            pending is not None
            and len(pending) > 4
            and pending[0] == key
            and pending[1] == self._document_navigation
            and pending[3] == source_revision
            and pending[4] == self._cache_context_generation
        )

    def _needs_first_guide(self, address: int | None) -> bool:
        return address is not None and (
            self._loading is not None or self.guide_address != address or not self._documents
        )

    def _cache_save_reading(self) -> None:
        """Store value-only reading positions; drafts and widget ownership remain native."""
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        preview = self._history_guide_preview
        historical = preview is not None and preview.before_mining
        if historical:
            key = preview.source
        if cache is None or key is None:
            return
        texts = {**self.facet_texts, "powerplay_text": self.powerplay_panel.detail_text}
        if historical:
            texts.update(self._history_facet_views)
        selector = self._history_activity_selector if historical else self.activity_selector
        focus = self.focusWidget()
        role = (
            next((name for name, view in texts.items() if focus is view or view.isAncestorOf(focus)), None)
            if focus
            else None
        )
        if focus is self.facet_bar:
            role = "facet_bar"
        if focus is selector.box:
            role = "activity_selector"
        if focus is self._local_basket_combo and focus is not None:
            role = "observed_basket_selector"
        elif focus is self._local_basket_toggle and focus is not None:
            role = "observed_basket_details"
        state = sheet_cache.ReadingState(
            outer_scroll=self._guide_scroll.verticalScrollBar().value(),
            inner_scroll=tuple((name, view.verticalScrollBar().value()) for name, view in texts.items()),
            text_selection=tuple(
                (name, view.textCursor().anchor(), view.textCursor().position()) for name, view in texts.items()
            ),
            focus_role=role,
            extra=(
                ("readings_open", self.readings_toggle.isChecked()),
                ("banner_open", self.banner_details_toggle.isChecked()),
                ("split_sizes", tuple(self.here_splitter.sizes())),
                ("powerplay_chart_scroll", self.powerplay_panel.charts_scroll.verticalScrollBar().value()),
                ("powerplay_split_sizes", tuple(self.powerplay_panel.detail_split.sizes())),
                ("powerplay_days_open", self.powerplay_panel.focus_box.fold.isChecked()),
                ("here_days_open", self.here_focus_box.fold.isChecked()),
            )
            + ((("activity_reading", selector.choice),) if self._cache_reading_facet == "rules" else ())
            + (
                (
                    ("observed_basket_scope", self._local_basket_scope),
                    ("observed_basket_id", self._local_basket_id),
                    ("observed_basket_details", self._local_basket_details_open),
                )
                if self._cache_reading_facet == "todo" and self._local_basket_scope is not None
                else ()
            ),
        )
        cache.set_reading(key, self.key, self._cache_reading_facet, state)

    def _cache_restore_reading(self) -> None:
        if self._cache_outer_restore is not None:
            self._cache_outer_restore.cancel()
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is None or key is None:
            return
        state = cache.get_reading(key, self.key, self.facet())
        if state is None:
            return
        navigation, facet = self._document_navigation, self.facet()
        if facet == "rules":
            self.activity_selector.choose(dict(state.extra).get("activity_reading"))
        basket_epoch, basket_read = self._local_basket_epoch, self._local_basket_read
        basket_restored = False
        activation = self._cache_activation
        admission = self._visible_data_admission()
        revisions = tuple(cache.source_revision(key.address, section) for section in ("guide", "powerplay"))

        def compatible() -> bool:
            return (
                self._cache_active_key == key
                and self._document_navigation == navigation
                and self.facet() == facet
                and self._cache_activation == activation
                and self._visible_data_admission() == admission
                and tuple(cache.source_revision(key.address, section) for section in ("guide", "powerplay"))
                == revisions
                and (
                    facet != "todo"
                    or (self._local_basket_epoch == basket_epoch and self._local_basket_read == basket_read)
                )
            )

        plan = _OuterReadingRestore(self, state.outer_scroll, compatible)
        self._cache_outer_restore = plan

        def restore() -> None:
            nonlocal basket_epoch, basket_restored
            if not plan.current():
                plan.cancel()
                return
            extra = dict(state.extra)
            if facet == "todo" and not basket_restored:
                scope = self._local_basket_scope_value()
                if extra.get("observed_basket_scope") == scope:
                    identity = extra.get("observed_basket_id")
                    projection = local_activity_present.basket_projection(self._local_activity_data, basket_id=identity)
                    if projection["selected_id"] == identity and type(identity) is str:
                        selected = next(
                            ((start, end) for name, start, end in state.text_selection if name == "todo"), (0, 0)
                        )
                        position = dict(state.inner_scroll).get("todo", 0)
                        self._local_basket_restore_target = (position, selected)
                        self._local_basket_scope = scope
                        self._local_basket_id = identity
                        self._local_basket_details_open = extra.get("observed_basket_details") is True
                        self._render_local_basket()
                basket_epoch = self._local_basket_epoch
                basket_restored = True
            texts = {**self.facet_texts, "powerplay_text": self.powerplay_panel.detail_text}
            for name, start, end in state.text_selection:
                view = texts.get(name)
                if view is not None and max(start, end) < view.document().characterCount():
                    cursor = view.textCursor()
                    cursor.setPosition(start)
                    cursor.setPosition(end, cursor.MoveMode.KeepAnchor)
                    view.setTextCursor(cursor)
            for name, position in state.inner_scroll:
                view = texts.get(name)
                if view is not None:
                    view.verticalScrollBar().setValue(position)
            self.readings_toggle.setChecked(bool(extra.get("readings_open")))
            self.banner_details_toggle.setChecked(bool(extra.get("banner_open")))
            if "split_sizes" in extra:
                self.here_splitter.setSizes(list(extra["split_sizes"]))
            if "powerplay_chart_scroll" in extra:
                self.powerplay_panel.charts_scroll.verticalScrollBar().setValue(extra["powerplay_chart_scroll"])
            if "powerplay_split_sizes" in extra:
                self.powerplay_panel.detail_split.setSizes(list(extra["powerplay_split_sizes"]))
            self.powerplay_panel.focus_box.fold.setChecked(bool(extra.get("powerplay_days_open")))
            self.here_focus_box.fold.setChecked(bool(extra.get("here_days_open")))
            plan.apply()
            if exposed(self.main.tabs, self):
                focus = self.facet_bar if state.focus_role == "facet_bar" else texts.get(state.focus_role)
                if state.focus_role == "observed_basket_selector":
                    focus = self._local_basket_combo or self.facet_bar
                elif state.focus_role == "observed_basket_details":
                    focus = self._local_basket_toggle or self.facet_bar
                elif state.focus_role == "activity_selector":
                    focus = self.activity_selector.box
                if focus is not None and focus.isVisible():
                    focus.setFocus(Qt.FocusReason.OtherFocusReason)

        restore()

        def deferred() -> None:
            restore()
            plan.finish_layout()

        QTimer.singleShot(0, self, deferred)

    def _cache_store_powerplay(self, address: int) -> None:
        cache, key = getattr(self.main, "sheet_cache", None), self._powerplay_cache_key()
        if cache is None or key is None or key.address != address:
            return
        saved = cache.put(
            key,
            "powerplay",
            {
                "detail": self._powerplay_details.get(address),
                "prose_key": self._powerplay_prose_key,
                "error": self._powerplay_errors.get(address),
                "source_revision": self._powerplay_value_revisions.get(address),
                "scope_revision": self.main._powerplay_scope_revision,
                "market_stamp": self.main._market_selection_stamp,
            },
            admission=(address, self._powerplay_seq),
            received_at=self._powerplay_requested_at.get(address),
        )
        self._trace_cache("powerplay_store", "stored" if saved else "refused", address)
        self._powerplay_cache_admission = (address, self._powerplay_seq) if saved else None

    def _cache_reply_current(self, result: dict[str, Any], section: str) -> bool:
        """Reject a real local reply computed before a source or context change."""
        cache = getattr(self.main, "sheet_cache", None)
        return cache is None or (
            (
                "cache_source_revision" not in result
                or result["cache_source_revision"] == cache.source_revision(result.get("address"), section)
            )
            and (
                "cache_projection_key" not in result
                or result["cache_projection_key"]
                == (self._powerplay_cache_key() if section == "powerplay" else self._cache_active_key)
            )
        )

    def _request_cached_local(self, name: str, section: str, address: int | None, compute: Any, apply: Any) -> None:
        """Fence existing local readers without changing their native result or receipt."""
        cache = getattr(self.main, "sheet_cache", None)
        revision = cache.source_revision(address, section) if cache is not None else None
        key, navigation = self._cache_active_key, self._document_navigation
        generation = self._cache_context_generation
        ticket = object()

        def compute_received() -> tuple[object, Any]:
            try:
                return ticket, compute()
            except Exception as exc:  # noqa: BLE001 - retain request identity for worker failures too
                log.exception("vue %s impossible", name)
                return ticket, exc

        def receive(receipt: Any) -> None:
            if type(receipt) is not tuple or len(receipt) != 2 or receipt[0] is not ticket:
                return
            if (
                navigation != self._document_navigation
                or generation != self._cache_context_generation
                or key != self._cache_active_key
                or (key is not None and key != self._cache_projection_key())
            ):
                return
            if cache is not None and revision != cache.source_revision(address, section):
                self._mark_here_stale()
                return
            apply(receipt[1])

        request = getattr(self.main, "_request_here_recap", None) if section == "recap" else None
        (request or self.main._request_view)(name, compute_received, receive)

    def _restore_cached_submodels(self) -> None:
        """Restore received values and original deadlines, never pending operations."""
        self._drop_powerplay_personal()
        self._powerplay_personal_reacquire = True
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        self._powerplay_details.clear()
        self._powerplay_prose_key = None
        self._powerplay_requested_at.clear()
        self._powerplay_errors.clear()
        self._powerplay_shown = None
        self._combat_data = None
        self._combat_address = None
        self._combat_power = None
        self._combat_error = False
        self._combat_stale = True
        if cache is None or key is None:
            return
        pp = cache.get(key, "powerplay", allow_dirty=True)
        if pp is not None:
            self._restore_powerplay_value(key, pp)
        combat = cache.get(key, "combat", allow_dirty=True)
        if combat is not None and combat.value["power"] == self.engine.power:
            self._combat_data = combat.value["data"]
            self._combat_address = key.address
            self._combat_power = combat.value["power"]
            self._combat_requested_at = combat.received_at or 0.0
            self._combat_error = bool(combat.value.get("error"))
            self._combat_stale = (
                self._combat_error
                or combat.dirty
                or time.monotonic() - self._combat_requested_at >= COMBAT_REFRESH_SECONDS
            )

    def _cached_powerplay_preload_ready(self) -> bool:
        """Reuse only a recently restored public receipt; private facts still require reacquisition."""
        cache = getattr(self.main, "sheet_cache", None)
        key = self._powerplay_cache_key()
        address = self._physical_target()[0]
        if (
            cache is None
            or key is None
            or key != self._cache_active_key
            or key != self._cache_projection_key()
            or address is None
            or key.address != address
            or address in self._powerplay_errors
        ):
            return False
        revision = self._powerplay_value_revisions.get(address)
        received_at = self._powerplay_requested_at.get(address)
        return bool(
            revision is not None
            and revision == cache.source_revision(address, "powerplay")
            and received_at is not None
            and 0 <= time.monotonic() - received_at < POWERPLAY_REFRESH_SECONDS
        )

    def _restore_cached_recap(self) -> None:
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is None or key is None:
            return
        recap = cache.get(key, "recap", allow_dirty=True)
        context = self._here_key_for(key.address)
        if getattr(self, "_here_merits_eligible_at", None) is not None:
            SystemSheet._show_here_pending(self)
            self._here_stale = True
        elif recap is not None and (recap.value["period"], recap.value.get("start")) == context[1:]:
            self._show_recap(recap.value["summary"])
            self._here_key = context
            self._here_projection_key = key
            self._here_at = recap.received_at or 0.0
            self._here_stale = recap.dirty or bool(recap.value.get("failed"))
        elif recap is not None and recap.value["period"] == context[1]:
            SystemSheet._show_here_pending(self)
            if exposed(self.main.tabs, self):
                self.refresh_here(recap_only=True, target_address=key.address)
        else:
            self._show_recap({"empty": tr("en attente d'un bilan local")})
        for section, apply in (("here_gauge", self._apply_here_gauge), ("here_focus", self._apply_here_focus)):
            received = cache.get(key, section, allow_dirty=True)
            if received is not None and received.dirty:
                self._here_stale = True
            active = self._cache_active_key
            self._cache_active_key = None
            try:
                apply(received.value if received is not None else None)
            finally:
                self._cache_active_key = active

    def _follow_task_link(self, link: dict[str, Any]) -> None:
        """Dispatch explicit navigation separately from the legacy session guidance link."""
        if self._history_guide_preview is not None:
            return
        action = link.get("action")
        if action == "open_ground":
            address = link.get("system_address")
            if isinstance(address, int) and not isinstance(address, bool) and address > 0:
                body = link.get("body_name")
                self.open_ground(address, link.get("system_name"), body if isinstance(body, str) else None)
        elif action is None and link.get("step") is not None:
            self.main.guide.go_to(link["step"])

    def open_ground(self, address: int, name: str | None, body: str | None = None) -> None:
        """Open this captured place locally, without creating a route or preparing a form."""
        target = self._guide_target()
        if (
            target is not None
            and target[0] == address == self.guide_address
            and (self._loading is None or self._loading[0] == address)
        ):
            self._local_guide_address = address
            self._ground_destination = (address, body) if body else None
            self.show_facet("ground")
            self._show_ground()  # an already selected tab does not emit currentChanged
            self.facet_bar.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.main.open_system(address, name, facet="ground", allow_enrichment=False, ground_body=body)
            self.main.tabs.currentWidget().facet_bar.setFocus(Qt.FocusReason.OtherFocusReason)

    def _guide_target(self) -> tuple[int, str | None] | None:
        """Capture a request's place on the UI thread, rather than resolving it later in the worker."""
        if not self.follow_current:
            return self.followed
        live = self.engine.live.snapshot(self.engine.clock())
        address = live.get("system_address")
        return (int(address), live.get("star_system")) if address is not None else None

    def guide_allows_enrichment(self) -> bool:
        """A local opening applies only to its own address, including after a jump on Here."""
        target = self._guide_target()
        return target is None or target[0] != self._local_guide_address

    def _show_loading_header(self, target: tuple[int, str | None] | None) -> str:
        """Show an observed location while the evaluation and its commands are pending."""
        address, name = target or (None, None)
        shown = (name or "…") if target is not None else tr("Aucun système")
        waiting = tr(LOADING_WORDS).format(shown) if target is not None else ""
        self.here_name.setText(shown)
        self._header_copy_identity = (
            (address, name) if address is not None and isinstance(name, str) and name.strip() else None
        )
        self._header_copy_navigation = target
        self.here_copy.setEnabled(self._header_copy_identity is not None)
        self.here_status.setVisible(False)
        self.here_line.setText(waiting)
        self.here_line.setToolTip("")
        self.evaluation_age.setVisible(False)
        for button in (self.here_target, self.here_share, self.here_pin):
            button.setEnabled(False)
        self._here_target_kind = None
        self._show_here_target()
        return waiting

    def _show_loading(self, address: int, name: str | None) -> None:
        """Clear actions belonging to the preceding system while the newly named sheet is loading."""
        self._cache_save_reading()
        self._hide_history_guide()
        self._retire_mining_quotes()
        self._retire_local_basket()
        self._cache_active_key = None
        self._cache_activation = None
        self._cache_failed_presentation = None
        SystemSheet._retire_guide_commands(self)
        self._local_consignes_projection = None
        self._rare_activity_display = None
        self._rare_activity_display_state = None
        previous_address = self._loading[0] if self._loading is not None else self.guide_address
        self._scenario_memory.invalidate(None)
        self._scenario_synthesis = None
        self.scenario_bar.receive(self._local_activity_evaluations, visible=self.facet() == "todo", loading=True)
        self._loading = (int(address), name)
        self._guide_without_history = False
        self._mining_opened_at = time.monotonic() if self.facet() == "mining" else None
        self._mining_paint_times = None
        self._failed_physical_rigs = None
        self._physical_guide_failed = False
        self._failed_rigs_seq += 1
        self._sync_failed_rig_watch()
        if previous_address != int(address):
            self._combat_seq += 1
            self._combat_pending = False
            self._combat_data = None
            self._combat_address = None
            self._combat_power = None
            self._combat_error = False
            self._combat_stale = True
        if previous_address != int(address):
            if self._powerplay_pending is not None:
                self._powerplay_requested_at.pop(self._powerplay_pending, None)
            self._advance_powerplay_request()
            self._powerplay_pending = None
        self._advance_document_navigation()
        if self.powerplay_panel.bgs_goal_panel is not None:
            self.powerplay_panel.bgs_goal_panel.show_system(
                int(address), name or str(address), self._document_navigation
            )
        self._facet_reference_generation += 1
        self._selling_signature = None
        self._facet_reference = None
        self._loading_seq = self._guide_seq + 1  # la demande qui suit : celles d'avant ne valent plus
        shown = name or "…"
        waiting = self._show_loading_header((int(address), name))
        self._apply_banner({"tone": "muted", "word": "…", "phrase": tr("calcul…")})
        self._apply_here_gauge(None)
        self._here_key = None  # « Ton bilan ici » se refait pour le nouveau système
        self._show_recap({"total": "", "lines": [], "last": "", "tip": "", "empty": tr("calcul…")})
        self.here_readings.setVisible(False)
        self.here_tasks.show_waiting(tr("calcul…"))
        self.here_tasks.setVisible(True)
        blocked = self.facet_bar.blockSignals(True)
        for index in range(self.facet_bar.count()):
            self.facet_bar.setTabEnabled(index, True)
        self.facet_bar.blockSignals(blocked)
        # la fiche entière, en attendant : un système que rien n'évalue retrouve l'écran vide à l'arrivée
        self._here_empty_holder.setVisible(False)
        self.here_splitter.setVisible(True)
        self.here_recap.setVisible(True)
        self._documents = {}
        self.activity_selector.receive({}, None, None)
        placeholder = f'<p style="color:{theme.color("muted")}">{html.escape(waiting)}</p>'
        for key in self.facet_texts:
            self._show_facet(key, placeholder)
        self.powerplay_panel.show_loading(placeholder)
        self._powerplay_global_notice.hide()
        self._invalidate_powerplay_decisions()
        self._powerplay_shown = None
        self._powerplay_shown_identity = None
        self._powerplay_previous = False
        self._powerplay_shown_html = ""
        self.ground_panel.show_waiting(shown)
        self.markets_panel.show_waiting(shown)
        self._sync_busy()
        if previous_address != self._loading[0]:
            self._guide_scroll.verticalScrollBar().setValue(0)
        self.rare_circuit.sync()

    def _end_loading(self) -> None:
        self._loading = None
        self._sync_busy()

    def _sync_busy(self) -> None:
        """La barre d'attente : la fiche change de système, ou « Powerplay et BGS » attend la première fiche Stratégie
        de ce système ; jamais pour une mise à jour du même système, qui remplace sans rien effacer."""
        address, _name = self._physical_target()
        waiting = self._loading is not None or (
            self.facet() == "powerplay"
            and address is not None
            and self._powerplay_pending == address
            and self._powerplay_shown != address
        )
        self.here_busy.setVisible(waiting)

    def _moved_to(self) -> tuple[int, str | None] | None:
        """Ici : le système où tu viens d'arriver, quand la fiche affichée a été calculée ailleurs (ta position, lue
        dans l'état en direct) ; None sinon, sans position connue, ou si sa fiche est déjà en calcul."""
        if not key_is_here(self) or self.guide_address is None or self._position is None:
            return None
        snapshot = self.engine.live.snapshot(self.engine.clock())
        address = snapshot.get("system_address")
        if address is None or int(address) == self._position:
            return None
        if self._loading is not None and self._loading[0] == int(address):
            return None
        return int(address), snapshot.get("star_system")

    def pin_target(self) -> tuple[int, str] | None:
        """Le système qu'« Épingler » garde, et son nom : celui que la fiche consultée consulte, ou ta position évaluée
        sur Ici ; None sans système."""
        if not key_is_here(self) and self.followed is not None:
            address, name = self.followed
            known = self.guide_system_name if self.guide_address == int(address) else None
            return int(address), str(name or known or address)
        if getattr(self, "_loading", None) is not None or getattr(self, "_physical_guide_failed", False):
            return None
        if self.guide_address is None:
            return None
        return int(self.guide_address), str(self.guide_system_name or self.guide_address)

    def toggle_pin(self) -> None:
        """« Épingler » : la fiche de ce système dans la barre des écrans, ou hors d'elle si elle y était (D221) ; Ici
        reste Ici."""
        pinned = _pins(self.main)
        if pinned is not None:
            pinned.toggle(self)

    # --- guide -------------------------------------------------------------------------------------------

    def _show_consulted(self) -> None:
        """La bande de la fiche consultée dit quel système tu consultes et où tu es, ou que tu y es arrivé (la fiche ne
        change pas d'écran d'elle-même, décision 14 : ses lignes en direct apparaissent) ; « Revenir à ma position »
        ramène à Ici. Rien de cela sur Ici, qui suit ta position. « Épingler » suit le système affiché."""
        consulted = not key_is_here(self)
        position = ((self.main._context or {}).get("system") or {}).get("name")
        shown = self.followed[1] if self.followed is not None else self.guide_system_name
        self.here_consulted.setText(frame_view.consulted_text(shown, position) if consulted else "")
        self.here_consulted.setVisible(consulted)
        self.here_back.setVisible(consulted)
        pinned = _pins(self.main)
        if pinned is not None:
            pinned.sheet_shown(self)  # pendant la construction de la fenêtre, la barre n'est pas encore là

    @staticmethod
    def _show_html(
        view: QTextBrowser,
        current: str | None,
        html_text: str,
        *,
        restore_plan: _BasketRestorePlan | None = None,
    ) -> str | None:
        """Remplace le contenu d'un panneau sans perdre la position de lecture ; renvoie le contenu affiché.

        Les panneaux sont recalculés toutes les 5 s et à chaque activité ; réécrire le texte remettait la vue
        en haut. Un contenu identique n'est pas réécrit ; sinon la position de la barre est rétablie tout de
        suite, puis une fois la mise en page terminée.
        """
        unchanged = html_text == current
        if unchanged and restore_plan is None:
            return current
        if unchanged and restore_plan is not None and not restore_plan.replacement:
            if restore_plan.anchor is not None:
                restore_plan.run(deferred=True)
            else:
                restore_plan.pending = False
            return current
        bar = view.verticalScrollBar()
        position = bar.value()
        cursor = view.textCursor()
        selection = (cursor.anchor(), cursor.position())
        if not unchanged:
            view.setHtml(rich(html_text))

        def restore(*, deferred: bool = False) -> None:
            if restore_plan is not None:
                restore_plan.run(deferred=deferred)
                return
            bar.setValue(min(position, bar.maximum()))
            maximum = max(0, view.document().characterCount() - 1)
            if max(selection) <= maximum:
                current = view.textCursor()
                current.setPosition(selection[0])
                current.setPosition(selection[1], current.MoveMode.KeepAnchor)
                view.setTextCursor(current)
                bar.setValue(min(position, bar.maximum()))

        restore()
        QTimer.singleShot(0, view, lambda: restore(deferred=True))
        return html_text

    def _show_rules_document(self, document: str) -> None:
        self._show_facet("rules", document)
        self._rules_document_ready = bool(document)
        if self.facet() == "rules":
            self._trace_content()

    def _show_facet(self, key: str, html_text: str) -> None:
        """Une facette en document, sans perdre sa position de lecture."""
        if key == "rules":
            self._rules_document_ready = False
        if key == "todo" and (links := getattr(self, "_activity_rule_links", None)):
            html_text = links.render(html_text, active=self._activity_rules_current())
        if key == "measures":
            self._measures_base_html = html_text
            if (
                self._combat_address == self.guide_address
                and self._combat_data is not None
                and self._combat_power == self.engine.power
            ):
                if isinstance(self._combat_data, sheet.Document):
                    summary = sheet.render_html_doc(self._combat_data, header=False, colors=theme.html_colors())
                else:
                    summary = combat_present.render_summary_html(self._combat_data, colors=theme.html_colors())
                html_text = summary + html_text
            elif self._combat_pending:
                html_text = "<p>" + html.escape(tr("Lecture locale des observations de combat…")) + "</p>" + html_text
            if self._combat_error:
                html_text = (
                    "<p>"
                    + html.escape(
                        tr(
                            "Observations de combat non actualisées. Rouvre Mes mesures pour réessayer ;"
                            " la date du dernier calcul reste indiquée."
                        )
                    )
                    + "</p>"
                    + html_text
                )
        if key == "todo":
            plan = self._local_basket_reading_plan(self.facet_texts[key], html_text)
            self._facet_html[key] = self._show_html(
                self.facet_texts[key],
                self._facet_html[key],
                html_text,
                restore_plan=plan,
            )
        else:
            self._facet_html[key] = self._show_html(self.facet_texts[key], self._facet_html[key], html_text)
        if key == "todo" and (restore := getattr(self.main, "restore_activity_rule_origin", None)):
            restore(self)

    def _show_todo_document(self, *, lang: i18n.Lang | None = None, canonical: str | None = None) -> None:
        """Paint admitted values and mark an earlier reading outside the table cells."""
        documents = self._documents
        projection = getattr(self, "_local_consignes_projection", None)
        if projection is not None and projection.document is None:
            cards = None
            if self._local_consignes_current(projection.capture):
                language = lang or i18n.interface()
                message = (
                    N_("Les conseils BGS n’ont pas pu être recalculés.")
                    if projection.failed
                    else N_("Nouvelles consignes BGS en cours de calcul…")
                )
                cards = self._bgs_consignes_notice(language.tr(message))
            else:
                canonical = None
            documents = {**documents, "cards": cards}
        state = getattr(self, "_rare_activity_display_state", None)
        retained = self._current_rare_activity_display() if getattr(self, "_rare_activity_display", None) else None
        remote_error = getattr(self, "_remote_rare_error", None)
        remote_reading = getattr(self, "_remote_rare", None)
        verification = getattr(self, "_remote_verification", None)
        personal_verification = getattr(self, "_personal_remote_verification", None)
        if (
            state in (None, "pending")
            and personal_verification is not None
            and remote_reading is not None
            and personal_verification[0] == remote_reading[0]
            and getattr(self, "_rare_activity_display_remote", False)
        ):
            state = "remote_pending"
        if (
            state in (None, "pending", "remote_pending")
            and verification is not None
            and remote_reading is not None
            and verification[0] == remote_reading[0]
            and getattr(self, "_rare_activity_display_remote", False)
        ):
            state = "remote_pending" if verification[1] == "pending" else "failed"
        if (
            state is None
            and retained is not None
            and remote_error
            and remote_reading
            and remote_error[0] == remote_reading[0]
        ):
            state = "failed"
        if retained is None and canonical is not None:
            self._show_facet("todo", canonical)
            return
        prose = {"lang": lang} if lang is not None else {}
        document = present.here_facets(documents, only="todo", **prose)["todo"]
        if retained is not None:
            if self._retire_changed_activity_table(retained):
                retained = self._rare_activity_display
            whole = retained.table_context is not None
            language = lang or i18n.interface()
            date = language.tr(N_("Évaluations du {0}") if whole else N_("Proposition rare du {0}")).format(
                present._fmt_moment(retained.at, lang=language)
            )
            statuses = {
                None: N_("Calcul reçu"),
                "pending": N_("Actualisation en cours"),
                "remote_pending": N_("Données de la proposition à revérifier."),
                "failed": N_("Échec de l’actualisation"),
            }
            present.replace_rare_activity_display(
                document,
                self._rare_activity_index(),
                date,
                language.tr(statuses[state]),
                cells=retained.cells if state is not None else (),
                detail=retained.detail,
                rows=retained.rows if whole and state is not None else (),
                full_detail=retained.full_detail if whole and state is not None else (),
            )
        elif getattr(self, "_remote_empty_visible", None) is not None:
            empty_key, at = self._remote_empty_visible
            if remote_reading is not None and remote_reading[0] == empty_key:
                language = lang or i18n.interface()
                date = language.tr(N_("Proposition rare du {0}")).format(present._fmt_moment(at, lang=language))
                label = (
                    N_("Échec de l’actualisation")
                    if remote_error and remote_error[0] == empty_key
                    else N_("Données de la proposition à revérifier.")
                    if verification and verification[0] == empty_key and verification[1] == "pending"
                    else N_("Calcul reçu")
                )
                present.replace_rare_activity_display(document, self._rare_activity_index(), date, language.tr(label))
        self._show_facet("todo", present.facet_html(document, "todo", theme.html_colors(), **prose))

    def combat_stale(self) -> None:
        """Invalidate personal facts on ingestion, without reading a hidden facet."""
        self._combat_stale = True

    def _show_combat(self, *, poll: bool = False) -> None:
        """Request only a visible sheet's local, bounded combat snapshot."""
        if (
            self._loading is not None
            or self._history_guide_preview is not None
            or self._physical_guide_failed
            or not exposed(self.main.tabs, self)
            or self.facet() != "measures"
        ):
            return
        address = self.guide_address
        if address is None or self._combat_pending or _defer_window_read(self, "combat"):
            return
        if not self._combat_stale and self._combat_address == address and self._combat_power == self.engine.power:
            if not poll or time.monotonic() - self._combat_requested_at < COMBAT_REFRESH_SECONDS:
                return
        self._combat_pending = True
        self._combat_stale = False
        self._combat_requested_at = time.monotonic()
        self._combat_seq += 1
        seq = self._combat_seq
        cache = getattr(self.main, "sheet_cache", None)
        source_revision = cache.source_revision(address, "combat") if cache is not None else None
        projection_key = self._cache_active_key
        power = self.engine.power
        name = self._view("combat")
        if self._combat_data is None or self._combat_address != address or self._combat_power != power:
            self._show_facet("measures", self._measures_base_html)

        def compute() -> dict[str, Any]:
            try:
                return {
                    "address": address,
                    "seq": seq,
                    "power": power,
                    "data": self.engine.combat(address),
                    "cache_source_revision": source_revision,
                    "cache_projection_key": projection_key,
                }
            except Exception:  # noqa: BLE001 - the view reports a local failure without leaking private paths
                return {
                    "address": address,
                    "seq": seq,
                    "power": power,
                    "error": True,
                    "cache_source_revision": source_revision,
                    "cache_projection_key": projection_key,
                }

        self.main._request_view(name, compute, self._apply_combat)
        self.main._hurry_view(name)

    def _apply_combat(self, result: Any) -> None:
        """Accept correlated personal facts; old sheets and power choices cannot receive them."""
        if not isinstance(result, dict) or result.get("seq") != self._combat_seq:
            return
        self._combat_pending = False
        if not self._cache_reply_current(result, "combat"):
            self._combat_stale = True
            return
        if result.get("address") != self.guide_address or result.get("power") != self.engine.power:
            self._combat_stale = True
            return
        self._combat_error = bool(result.get("error"))
        if not self._combat_error:
            self._combat_address = result["address"]
            self._combat_power = result["power"]
            self._combat_data = result["data"]
        else:
            self._combat_stale = True
        cache, key = getattr(self.main, "sheet_cache", None), self._cache_active_key
        if cache is not None and key is not None:

            def retain(data: dict[str, Any] | sheet.Document | None) -> bool:
                receipt = {"data": data, "power": self.engine.power}
                if self._combat_error:
                    receipt["error"] = True
                return cache.put(
                    key,
                    "combat",
                    receipt,
                    admission=(result["address"], result["seq"]),
                    received_at=self._combat_requested_at,
                )

            data = self._combat_data
            if isinstance(data, dict):
                if cache.combat_passages_exceed_budget(data) or not retain(data):
                    retain(combat_present.document(data, summary_only=True))
            else:
                retain(data)
            if self._combat_error:
                cache.invalidate(key.address, sections=("combat",))
        self._show_facet("measures", self._measures_base_html)

    def facet(self) -> str:
        """La facette affichée : « todo », « mining », « powerplay », « measures » ou « ground »."""
        return present.SHEET_FACETS[max(self.facet_bar.currentIndex(), 0)]

    def _cancel_quote_reveal(self) -> None:
        """Cancel a pending keyboard reveal when another user gesture intervenes."""
        if self._mining_quote_reveal is not None:
            self._mining_quote_reveal = None
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)

    def _schedule_quote_reveal(self, shown: QTextBrowser) -> None:
        """After Qt handles Tab, reveal only this admitted link in the outer viewport."""
        self._cancel_quote_reveal()
        capture = (
            self._mining_quote_context,
            self._document_navigation,
            self.guide_address,
            self._visible_data_admission(),
            shown.document(),
            self._guide_scroll.verticalScrollBar().value(),
        )
        self._mining_quote_reveal = capture
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        def reveal() -> None:
            if self._mining_quote_reveal is not capture:
                return
            self._cancel_quote_reveal()
            context, navigation, address, admission, document, old_scroll = capture
            cache = getattr(self.main, "sheet_cache", None)
            if (
                context is None
                or self._mining_quote_context != context
                or self._document_navigation != navigation
                or self.guide_address != address
                or self._visible_data_admission() != admission
                or self._loading is not None
                or self._guide_stale
                or not self._cache_commands_current
                or self._cache_projection_key() != context[5]
                or self._cache_active_key != context[5]
                or (cache is not None and cache.source_revision(address, "guide") != context[6])
                or not self.engine.ranking_epoch_matches(context[7])
                or self.facet() != "mining"
                or not exposed(self.main.tabs, self)
                or QApplication.focusWidget() is not shown
                or shown.document() is not document
                or shown.textCursor().charFormat().anchorHref() != context[0]
                or self._guide_scroll.verticalScrollBar().value() != old_scroll
            ):
                return
            self._reveal_document_link(shown, context[0])

        QTimer.singleShot(0, self, reveal)

    def _schedule_activity_rule_reveal(self, shown: QTextBrowser) -> None:
        links = self._activity_rule_links
        document = shown.document()
        outer_scroll = self._guide_scroll.verticalScrollBar().value()

        def reveal() -> None:
            if (
                links is self._activity_rule_links
                and exposed(self.main.tabs, self)
                and self.facet() == "todo"
                and shown.hasFocus()
                and shown.document() is document
                and self._guide_scroll.verticalScrollBar().value() == outer_scroll
            ):
                href = shown.textCursor().charFormat().anchorHref()
                if (receipt := links.actions.get(href)) and self.activity_rule_current(receipt):
                    self._reveal_document_link(shown, href)
                elif href in links.readings and self._activity_rules_current():
                    self._reveal_document_link(shown, href)

        QTimer.singleShot(0, self, reveal)

    def _reveal_document_link(self, shown: QTextBrowser, href: str) -> None:
        # This link is a single paragraph. Inspect its matching fragments only,
        # leaving the live cursor, selection and internal scroll untouched.
        block = shown.textCursor().block()
        positions: list[int] = []
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().anchorHref() == href:
                if len(positions) + fragment.length() + 1 > 1024:
                    return
                positions.extend(range(fragment.position(), fragment.position() + fragment.length() + 1))
            iterator += 1
        if not positions:
            return
        rects = []
        for position in positions:
            cursor = QTextCursor(shown.document())
            cursor.setPosition(position)
            rects.append(shown.cursorRect(cursor))
        inner = shown.viewport().rect()
        visible = [rect.intersected(inner) for rect in rects if rect.intersects(inner)]
        if not visible:
            return
        outer = self._guide_scroll.viewport()
        mapped = [shown.viewport().mapTo(outer, rect.topLeft()).y() for rect in visible]
        top = min(mapped)
        bottom = max(y + rect.height() - 1 for y, rect in zip(mapped, visible, strict=True))
        height = outer.height()
        if height <= 0:
            return
        if bottom - top + 1 > height or top < 0:
            delta = top
        elif bottom >= height:
            delta = bottom - height + 1
        else:
            return
        bar = self._guide_scroll.verticalScrollBar()
        bar.setValue(bar.value() + delta)

    def _retire_mining_quotes(self, *, expired: bool = False) -> None:
        """Revoke the local quote action and close its captured detail."""
        self._cancel_quote_reveal()
        context = self._mining_quote_context
        self._mining_quote_context = None
        dialog = self._mining_quote_dialog
        self._mining_quote_dialog = None
        if dialog is not None:
            dialog.close()
        if expired and context is not None:
            current = self._facet_html.get("mining") or ""
            prefix = f'<p style="margin:2px 0"><a href="{context[0]}"'
            start = current.find(prefix)
            end = current.find("</p>", start) if start >= 0 else -1
            if end >= 0:
                language = i18n.lang(context[1].ui_language)
                notice = (
                    "<p>"
                    + html.escape(language.tr("Détail des cotes indisponible : actualisation nécessaire."))
                    + "</p>"
                )
                self._show_facet("mining", current[:start] + notice + current[end + 4 :])

    def _bind_mining_quotes(
        self, facets: dict[str, str], model: dict[str, Any], admission: tuple[Any, ...]
    ) -> dict[str, str]:
        """Bind a fresh local action only to this admitted quote snapshot."""
        self._retire_mining_quotes()
        text = facets.get("mining", "")
        prefix = f'<p style="margin:2px 0"><a href="{sheet.MINING_QUOTE_PENDING_HREF}"'
        start = text.find(prefix)
        if start < 0 or text.find(prefix, start + len(prefix)) >= 0:
            return facets
        end = text.find("</p>", start)
        if end < 0:
            return facets
        documents = model.get("documents") or {}
        document = documents.get("sheet") if isinstance(documents, dict) else None
        details = (
            [
                payload
                for section in document.sections
                if section.key == "mining"
                for kind, payload in section.blocks
                if kind == "mining_quote_detail" and isinstance(payload, sheet.MiningQuoteDetail)
            ]
            if isinstance(document, sheet.Document)
            else []
        )
        cache = getattr(self.main, "sheet_cache", None)
        key = self._cache_projection_key()
        epoch = model.get("ranking_epoch")
        revision = model.get("cache_source_revision")
        valid = (
            len(details) == 1
            and bool(details[0].rows)
            and all(type(row) is str for row in details[0].rows)
            and present.valid_snapshot_time(details[0].captured_at)
            and details[0].ui_language == i18n.current()
            and details[0].terms_language == terms.current()
            and self._loading is None
            and self._cache_commands_current
            and not self._guide_stale
            and self.guide_address is not None
            and self._visible_data_admission() == admission
            and key == self._cache_active_key
            and self.engine.ranking_epoch_matches(epoch)
            and (
                cache is None
                or ("cache_source_revision" in model and revision == cache.source_revision(self.guide_address, "guide"))
            )
        )
        if valid:
            self._mining_quote_generation += 1
            href = f"emerit-mining-quotes:{self._mining_quote_generation}"
            self._mining_quote_context = (
                href,
                details[0],
                self.guide_address,
                admission,
                self._document_navigation,
                key,
                revision,
                epoch,
            )
            block = text[start : end + 4].replace(sheet.MINING_QUOTE_PENDING_HREF, href)
        else:
            captured = details[0].ui_language if len(details) == 1 else model.get("station_language")
            language = i18n.lang(captured or i18n.current())
            block = (
                "<p>" + html.escape(language.tr("Détail des cotes indisponible : actualisation nécessaire.")) + "</p>"
            )
        return {**facets, "mining": text[:start] + block + text[end + 4 :]}

    def _open_mining_quotes(self, shown: QTextBrowser) -> None:
        context = self._mining_quote_context
        if context is None or shown is not self.facet_texts.get("mining"):
            return
        _href, detail, address, admission, navigation, key, revision, epoch = context
        cache = getattr(self.main, "sheet_cache", None)
        if (
            self._loading is not None
            or not self._cache_commands_current
            or self._guide_stale
            or self.guide_address != address
            or self._visible_data_admission() != admission
            or self._document_navigation != navigation
            or self._cache_projection_key() != key
            or self._cache_active_key != key
            or (cache is not None and cache.source_revision(address, "guide") != revision)
            or not self.engine.ranking_epoch_matches(epoch)
            or i18n.current() != detail.ui_language
            or terms.current() != detail.terms_language
        ):
            self._retire_mining_quotes(expired=True)
            return
        if self._mining_quote_dialog is not None:
            self._mining_quote_dialog.raise_()
            self._mining_quote_dialog.activateWindow()
            return
        language = i18n.lang(detail.ui_language)
        section = sheet.Section("")
        section.note(
            language.tr("Cotes préparées le {0}.").format(sheet.quote_capture_time(detail.captured_at, lang=language))
        )
        section.bullets(list(detail.rows))
        document = sheet.Document(self.guide_system_name or "", "", [], [section])
        dialog = QDialog(self)
        dialog.setModal(False)
        dialog.setWindowTitle(language.tr("Autres minerais — prix à {0}").format(self.guide_system_name or ""))
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser(dialog)
        browser.setReadOnly(True)
        browser.setOpenLinks(False)
        browser.setOpenExternalLinks(False)
        install_text_tips(browser)
        browser.setHtml(sheet.render_html_doc(document, header=False, colors=theme.html_colors(), lang=language))
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(language.tr("Fermer"))
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)

        def closed() -> None:
            if self._mining_quote_dialog is dialog:
                self._mining_quote_dialog = None

            def restore_focus() -> None:
                if self._mining_quote_dialog is not None:
                    return
                if self._document_navigation != navigation or self.guide_address != address:
                    return
                if not self.window().isActiveWindow():
                    return
                focus = QApplication.focusWidget()
                if focus not in (None, shown):
                    if not shiboken6.isValid(dialog) or not dialog.isAncestorOf(focus):
                        return
                if self._mining_quote_context == context and shown.isVisible() and shown.isEnabled():
                    shown.setFocus(Qt.FocusReason.OtherFocusReason)
                elif (
                    self.isVisible()
                    and exposed(self.main.tabs, self)
                    and self.window().isActiveWindow()
                    and self.facet_bar.isVisible()
                    and self.facet_bar.isEnabled()
                ):
                    self.facet_bar.setFocus(Qt.FocusReason.OtherFocusReason)

            QTimer.singleShot(0, self, restore_focus)
            dialog.deleteLater()

        dialog.finished.connect(closed)
        self._mining_quote_dialog = dialog
        dialog.resize(640, 360)
        dialog.show()
        browser.setFocus(Qt.FocusReason.OtherFocusReason)

    def _retire_guide_commands(self) -> None:
        self._cache_commands_current = False
        links = getattr(self, "_activity_rule_links", None)
        if links is None:
            return
        self._activity_rule_admission = None
        if refresh := getattr(self.main, "refresh_activity_rule_context", None):
            refresh()
        displayed = self._facet_html.get("todo") or ""
        passive = links.render(displayed, active=False)
        if passive != displayed:
            # Only the link format changed. Keep the reader's selection and scroll exactly.
            self._facet_html["todo"] = self._show_html(self.facet_texts["todo"], displayed, passive)

    def _activity_rules_current(self) -> bool:
        cache = getattr(self.main, "sheet_cache", None)
        return bool(
            self._activity_rule_links
            and self._cache_commands_current
            and not self._guide_stale
            and self.guide_address is not None
            and self._visible_data_admission() == self._activity_rule_admission
            and self._cache_active_key == self._cache_projection_key()
            and (
                cache is None or cache.source_revision(self.guide_address, "guide") == self._cache_guide_source_revision
            )
        )

    def activity_rule_current(self, receipt: Any) -> bool:
        """Check the local evaluation again even when the Rules screen hides this sheet."""
        links = self._activity_rule_links
        return bool(
            links
            and any(item is receipt for item in links.actions.values())
            and receipt.address == self.guide_address
            and self._activity_rules_current()
        )

    def activity_rule_origin(self, receipt: Any) -> str | None:
        origin = self._activity_rule_origin
        return origin[1] if origin is not None and origin[0] is receipt else None

    def _follow_document_link(self, url: QUrl, shown: QTextBrowser) -> None:
        """Keep ordinary section anchors and admit only the received local facet reference."""
        if not url.scheme() and not url.path() and url.fragment():
            shown.scrollToAnchor(url.fragment())
            return
        if url.scheme() == "emerit-target-rule":
            links = self._activity_rule_links
            href = url.toString()
            receipt = links.actions.get(href) if links else None
            if (
                receipt is not None
                and exposed(self.main.tabs, self)
                and self.facet() == "todo"
                and shown is self.facet_texts["todo"]
                and self.activity_rule_current(receipt)
            ):
                self._activity_rule_origin = (receipt, links.origins[href])
                try:
                    self.main.open_rule(receipt.rule_id, context=receipt)
                finally:
                    self._activity_rule_origin = None
            return
        if url.scheme() == "emerit-activity-reading":
            links = self._activity_rule_links
            href = url.toString()
            key = links.readings.get(href) if links else None
            if (
                key in self.activity_selector.pages
                and exposed(self.main.tabs, self)
                and self.facet() == "todo"
                and shown is self.facet_texts["todo"]
                and self._activity_rules_current()
            ):
                self.main.open_activity_reading(self, key, links.origins[href])
            return
        if self._mining_quote_context is not None and url.toString() == self._mining_quote_context[0]:
            self._open_mining_quotes(shown)
            return
        reference = self._facet_reference
        if (
            reference is None
            or self._loading is not None
            or shown is not self.facet_texts.get("mining")
            or reference.address != self.guide_address
            or url.toString() != reference.href
            or not self.markets_panel.has_station_details(reference)
        ):
            return
        already_shown = self.facet() == reference.facet
        self.show_facet(reference.facet)
        if already_shown:
            self._show_markets()
        self.facet_bar.setFocus(Qt.FocusReason.OtherFocusReason)

    def read_activity(self, key: str) -> None:
        """Follow a received row, taking precedence over the previous reading position."""
        self.show_facet("rules")
        if self._cache_outer_restore is not None:
            self._cache_outer_restore.cancel()
        box = self.activity_selector.box
        self.activity_selector.choose(key)
        box.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._guide_scroll.ensureWidgetVisible(box)

    def sync_mining_profile(self) -> None:
        """Show the current activity choice alongside the relevant system observations."""
        facet = self.facet()
        self.mining_profile_note.setVisible(facet in ("mining", "ground", "markets") and not self.main._mining())
        self.all_market_goods.setVisible(facet == "markets" and self.markets_panel.scope != "all")

    def _show_all_market_goods(self) -> None:
        self.markets_panel.set_scope("all")
        self.markets_panel.scope_box.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_facet(self, key: str, *, quiet: bool = False) -> None:
        """Montre une facette (son onglet, sa page) ; une clé inconnue ne change rien. `quiet` : sans rien calculer
        encore, pour une fiche qui va changer de système (l'ouverture d'une fiche consultée)."""
        if key not in present.SHEET_FACETS:
            return
        index = present.SHEET_FACETS.index(key)
        if quiet:
            self._cancel_mining_check()
            self._mining_from_powerplay = (
                self._remote_mining_address() if key == "mining" and self.facet() == "powerplay" else None
            )
            self._cache_save_reading()
            self.facet_bar.blockSignals(True)
            self.facet_bar.setCurrentIndex(index)
            self.facet_bar.blockSignals(False)
            self.facet_stack.setCurrentIndex(index)
            self.sync_mining_profile()
            self._arrange_here()
            self._cache_reading_facet = self.facet()
            self._cache_quiet_navigation = True
            return
        self.facet_bar.setCurrentIndex(index)

    def on_facet_changed(self, index: int) -> None:
        """Une facette choisie : sa page, retenue d'un lancement à l'autre sur Ici (la fiche consultée garde la sienne
        jusqu'à sa fermeture) ; « Powerplay et BGS » et « Au sol » se calculent à ce moment-là, pas avant."""
        self._cache_save_reading()
        self._cancel_mining_check()
        self._retire_local_basket()
        leaving_history = (
            self.facet() not in ("todo", "rules")
            and self._history_guide_preview is not None
            and self._history_guide_preview.before_mining
        )
        if leaving_history:
            self._hide_history_guide()
        leaving_remote_detail = (
            self._cache_reading_facet == "powerplay"
            and self.facet() != "powerplay"
            and self._remote_mining_address() is not None
        )
        aged = time.monotonic() - self._guide_requested_at >= POWERPLAY_REFRESH_SECONDS
        if leaving_remote_detail and aged:
            self.invalidate_cache(self.guide_address, sections=("guide",), invalidate_shared=False)
        if self._cache_reading_facet == "powerplay" and self.facet() != "powerplay":
            self.leave_powerplay()
        if self.facet() == "markets":
            packet = self._take_markets_preload()
        else:
            # Retain a completed packet, but revoke an unfinished worker.
            self._markets_preload_epoch += 1
            self._markets_preload_arm = None
            packet = None
        self.facet_stack.setCurrentIndex(index)
        if hasattr(self.main, "_navigation_visit") and self.main.tabs.currentWidget() is self:
            self.main._navigation_visit = navigation_trace.select(
                self.main._navigation_visit,
                "guide" if self.follow_current else "consulted",
                self.facet(),
                self._physical_target()[0],
            )
        self.sync_mining_profile()
        self._cache_reading_facet = self.facet()
        self._cache_restore_reading()
        self._render_local_basket()
        self._sync_scenario_bar()
        self._arrange_here()
        if self.facet() == "todo" and self._powerplay_preload_arm is not None:
            self.here_docs_holder.update()
        if key_is_here(self):
            self.main._persist(HERE_FACET_KEY, self.facet())
        pinned = _pins(self.main)
        if pinned is not None:
            pinned.facet_changed(self)  # sa pastille la rouvrira dans cette facette (D221)
        if self.facet() == "powerplay":
            self._show_powerplay()
        if self.facet() == "ground":
            self._show_ground()
        if self.facet() == "markets":
            self._show_markets()
            self._apply_markets_preload(packet)
        if self.facet() == "measures":
            self._show_combat()
        projection = self._cache_projection_key()
        cache = getattr(self.main, "sheet_cache", None)
        address = projection.address if projection is not None else None
        source_revision = cache.source_revision(address, "guide") if cache is not None else None
        pending = self._guide_pending_for(projection, source_revision)
        retained = self._cache_guide_pending if pending else None
        if self.facet() != "mining":
            self._mining_opened_at = self._mining_paint_times = None
        if self.facet() in ("todo", "rules") and (
            self._guide_requested_without_history if pending else self._guide_without_history
        ):
            if (
                cache is None
                or projection is None
                or not cache.has_complete_guide(projection)
                or not self._try_cached_guide()
            ):
                self.refresh_guide()
        elif leaving_history or (
            self.facet() in ("mining", "powerplay")
            and not self._guide_without_history
            and cache is not None
            and projection is not None
            and cache.latest_guide_section(projection) == "guide:mining"
        ):
            if not self._try_cached_guide(opening_mining=leaving_remote_detail):
                self.refresh_guide()
        elif leaving_remote_detail and (self.facet() == "mining" or aged) and not pending:
            self.refresh_guide()
        elif (
            self.facet() == "mining"
            and self._needs_first_guide(address)
            and (not pending or not self._guide_requested_without_history)
        ):
            self.refresh_guide()
        elif self.facet() in ("todo", "rules") and projection is not None and not pending:
            self._refresh_changed_rule_guide(projection.address, source_revision, self._document_navigation)
        self._sync_busy()
        self._trace_content()
        if retained is not None and retained is self._cache_guide_pending and retained[2] == self._guide_seq:
            self._follow_retained_guide(address)
        if self.facet() == "todo" and exposed(self.main.tabs, self):
            self._ask_dashboard(opening_advice=True)

    def _follow_retained_guide(self, address: int | None) -> None:
        """A tab awaiting this guide may share its worker without changing the reply's owner."""
        reader, visit = self._retained_guide_read, self._trace_visit()
        if reader is None or visit is None or visit.address != address or not exposed(self.main.tabs, self):
            return
        needs_guide = visit.facet == "mining" or (
            visit.facet in ("todo", "rules") and not self._guide_requested_without_history
        )
        if needs_guide and visit.waiting_for_content:
            visit.window_visible(self.main.isVisible() and not self.main.isMinimized())
            self.engine.prioritize_retained_guide(visit, reader)

    def _show_ground(self) -> None:
        """« Au sol » : les emplacements d'extraction des corps du système affiché (D215) ; une fiche qui change de
        système attend la sienne."""
        if self._loading is not None:
            self.ground_panel.show_waiting(self._loading[1])
            return
        if _defer_window_read(self, "ground"):
            return
        destination = self._ground_destination
        self._ground_destination = None
        address, name = self._physical_target()
        if destination is not None and destination[0] == address:
            self.ground_panel.show_system(address, name, preferred_body=destination[1])
        else:
            self.ground_panel.show_system(address, name)

    def ground_changed(self, address: Any, *, revoke_form: bool = True, defer_read: bool = False) -> None:
        """Un emplacement noté ou retiré : la facette « Au sol » du même système se refait (montrée), ou à son
        affichage."""
        if revoke_form:
            self.ground_panel.revoke_form_identity(address)
        if address is not None and address == self._physical_target()[0]:
            self.ground_panel.mark_stale(revoke_form=False)
            if self.facet() == "ground" and exposed(self.main.tabs, self):
                if defer_read:
                    self.ground_panel.defer_stale_read()
                else:
                    self._show_ground()
            if self._physical_guide_failed:
                self._request_failed_rigs()

    def _show_markets(self) -> None:
        """Load quotes for the physical target using the confirmed station selection."""
        address, name = self._physical_target()
        if (self._loading is not None and self._loading[0] != address) or (
            address is not None and getattr(self.main, "_market_selection_stamp", None) is None
        ):
            self.markets_panel.show_waiting(name)
            return
        self.markets_panel.show_system(address, name)

    def projection_context_changed(self) -> None:
        """Retire work from a previous received context and wake the visible sheet once."""
        self._retire_mining_quotes(expired=True)
        self.personal_powerplay_context_changed()
        self._release_retained_guide()
        self._cache_context_generation += 1
        self._cache_context_observed_key = self._cache_projection_key()
        self._here_request_seq = getattr(self, "_here_request_seq", 0) + 1
        self._mark_here_stale()
        history_changed = bool(
            getattr(self, "_history_guide_preview", None) is not None and self._retire_changed_history()
        )
        if self._cache_active_key is None and self._cache_guide_pending is None:
            if history_changed:
                self._guide_event()
            return
        SystemSheet._retire_guide_commands(self)
        self._invalidate_acquisition_copy()
        self._guide_stale = True
        self._retire_mining_quotes(expired=True)
        if self._cache_context_wake_pending:
            return
        self._cache_context_wake_pending = True

        def wake() -> None:
            self._cache_context_wake_pending = False
            if self._guide_stale and exposed(self.main.tabs, self):
                self.refresh_guide()

        QTimer.singleShot(0, self, wake)

    def _observe_cache_context(self, key: sheet_cache.ProjectionKey | None) -> None:
        """Fence callbacks across distinct observed projections, including an ABA return."""
        if key != self._cache_context_observed_key:
            self._release_retained_guide()
            if self._powerplay_personal is not None or self._powerplay_pending is not None:
                self.personal_powerplay_context_changed()
            self._cache_context_generation += 1
            self._cache_context_observed_key = key

    def market_selection_changed(self, facts: dict[str, Any]) -> None:
        """Invalidate local calculations, including loops affected by a choice in another system."""
        self._market_selection_stamp = facts.get("stamp")
        self._invalidate_acquisition_copy()
        self._market_refresh_local = True
        self._guide_seq += 1
        self._guide_stale = True
        self._retire_mining_quotes(expired=True)
        if exposed(self.main.tabs, self) and self._guide_target() is not None:
            self._show_market_waiting(tr("Choix de marché enregistré · calcul local en cours…"))
            self.here_tasks.show_waiting(tr("Calcul avant le choix de marché · actualisation en cours…"))
        address, _name = self._physical_target()
        if facts.get("system_address") == address:
            self.markets_panel.selection_changed(facts)
        detail = self._powerplay_details.get(address)
        if isinstance(detail, dict) and isinstance(facts.get("stamp"), str):
            cleaned = strategy.without_personal_estimates(
                {"sections": [{"cards": detail.get("cards") or []}]}, facts["stamp"]
            )
            detail = {**detail, "cards": cleaned["sections"][0]["cards"]}
            if self.facet() == "powerplay" and exposed(self.main.tabs, self):
                self._render_powerplay(address, detail)
        self._guide_event()

    def _show_market_waiting(self, message: str) -> None:
        """Keep direct cargo and rig facts while withholding older market estimates."""
        previous = self._banner or {}
        direct = {key: previous[key] for key in ("hold", "rigs", "rigs_ground") if key in previous}
        self._apply_banner({**present.unevaluated_banner(message), **direct})

    def dashboard_stale(self) -> None:
        """Une tâche Powerplay ou d'historique a fini : les consignes de « Quoi faire » se refont une fois, tout de
        suite si la fiche est à l'écran, sinon à son affichage."""
        self._drop_powerplay_personal()
        self._powerplay_personal_reacquire = True
        if self._powerplay_pending is not None:
            self._advance_powerplay_request()
            self._powerplay_pending = None
        self._dashboard_due = True
        if exposed(self.main.tabs, self):
            self._ask_dashboard()

    def dashboard_changed(self) -> None:
        """Un tableau de bord est arrivé : « Quoi faire » reprend ses consignes, sans refaire la fiche (ses autres
        documents ne changent pas) ; la composition et le rendu d'une facette ne prennent que quelques millisecondes.
        Une fiche qui change de système attend la sienne."""
        if self._loading is not None or self.guide_address is None or not self._documents:
            return
        self._refresh_local_consignes(self._independent_strategy_view())

    def _independent_strategy_view(self) -> dict[str, Any] | None:
        """Receive only the RAM projection that does not depend on a ranking."""
        return self.engine.independent_strategy_view(getattr(self.main, "_market_selection_stamp", None))

    def _bgs_consignes_changed(self, address: int, *, invalidate: bool = True, shared: bool = True) -> None:
        """Refresh only private guidance after a goal receipt or a local facts change."""
        if invalidate:
            self.invalidate_cache(address, sections=("guide", "powerplay"), invalidate_shared=shared)
        if address == self.guide_address and self._loading is None and self._documents:
            if exposed(self.main.tabs, self):
                self._refresh_local_consignes(self._independent_strategy_view())
                if invalidate and self.facet() in ("todo", "rules"):
                    revision = self.main.sheet_cache.source_revision(address, "guide")
                    navigation = self._document_navigation
                    QTimer.singleShot(0, self, lambda: self._refresh_changed_rule_guide(address, revision, navigation))
            else:
                self._guide_stale = True
                self._retire_mining_quotes(expired=True)

    def _refresh_changed_rule_guide(self, address: int, revision: Any, navigation: int) -> None:
        """Revalidate the visible advice once for the newest source, keeping its text while the guide runs."""
        key = self._cache_active_key
        if (
            self._guide_origin_stopping
            or self.main.quitting
            or not exposed(self.main.tabs, self)
            or self.facet() not in ("todo", "rules")
            or self._loading is not None
            or navigation != self._document_navigation
            or key is None
            or self.guide_address != address
            or key.address != address
            or revision == self._cache_guide_source_revision
            or revision != self.main.sheet_cache.source_revision(address, "guide")
            or key != self._cache_projection_key()
            or self._guide_pending_for(key, revision)
        ):
            return
        self.refresh_guide()

    def _refresh_local_consignes(self, view: Any) -> None:
        address = self.guide_address
        if address is None:
            return
        if _defer_window_read(self, "consignes"):
            return
        local_capture = self._local_consignes_frame()
        controller = getattr(self.main, "bgs_goal_ui", None)
        if controller is None:
            prose_key = self._powerplay_projection_prose_key(self._cache_active_key)
            if prose_key is None:
                return
            language = i18n.lang(prose_key[0])
            self._documents["cards"] = present.consignes_document(
                view, address, self.engine.clock(), lang=language, terms_code=prose_key[1]
            )
            doc = present.here_facets(self._documents, only="todo", lang=language)["todo"]
            html_text = present.facet_html(doc, "todo", theme.html_colors(), lang=language)
            self._accept_local_consignes(_LocalConsignesProjection(local_capture, self._documents["cards"], html_text))
            SystemSheet._show_todo_document(self, lang=language, canonical=html_text)
            self._render_local_basket()
            return
        confirmed = controller.confirmed.get(address)
        document = confirmed or bgs_goals.GoalDocument(address)
        local = controller.context_for(address)
        read_error = controller.read_error_for(address)
        faction = document.selected_faction
        entry = document.entry(faction) if faction else None
        self._bgs_consignes_seq += 1
        capture = bgs_goals.RequestContext(
            address,
            faction or "",
            entry.revision if entry else 0,
            document.revision,
            faction,
            self._document_navigation,
            self._bgs_consignes_seq,
            controller.generation_for(address),
            i18n.current(),
            terms.current(),
        )
        self._bgs_consignes_capture = capture
        language = i18n.lang(capture.lang)
        now, colors, rules = self.engine.clock(), tuple(theme.html_colors().items()), self.rules
        other_documents = {key: value for key, value in self._documents.items() if key != "cards"}
        expected = getattr(self.main, "_market_selection_stamp", None)
        if view is not None and expected is not None and view.get("market_selection_stamp") != expected:
            view = None

        engine = self.engine

        def compute() -> _BgsConsignesReply:
            try:
                # An unopened Powerplay panel has no confirmation of its own.
                # Read the private goal before interpreting the strategy update.
                goal_context, goal_error = local, read_error
                if goal_context is None and confirmed is None and read_error is None:
                    try:
                        goal_context = engine.bgs_goal_context(address)
                    except Exception:  # noqa: BLE001 - public Powerplay and mining instructions are independent
                        log.exception("Unable to read the local BGS goal")
                        goal_error = "local_goal_unreadable"
                cards = present.local_consignes_document(
                    view,
                    address,
                    now,
                    goal_context or bgs_goals.GoalContext(address, document, None),
                    rules,
                    lang=language,
                    terms_code=capture.terms_code,
                    error=goal_error,
                )
                doc = present.here_facets({**other_documents, "cards": cards}, only="todo", lang=language)["todo"]
                return _BgsConsignesReply(capture, cards, present.facet_html(doc, "todo", dict(colors), lang=language))
            except Exception:  # noqa: BLE001 - failures retain the same immutable admission identity
                log.exception("Unable to compose local BGS guidance")
                return _BgsConsignesReply(capture, error="local_projection_failed")

        def apply(reply: Any) -> None:
            current = controller.confirmed.get(address)
            if (
                not isinstance(reply, _BgsConsignesReply)
                or reply.capture != self._bgs_consignes_capture
                or self.guide_address != address
                or self._loading is not None
                or self._document_navigation != capture.navigation_seq
                or current != confirmed
                or controller.generation_for(address) != capture.facts_generation
                or controller.read_error_for(address) != read_error
                or i18n.current() != capture.lang
                or terms.current() != capture.terms_code
                or not self._local_consignes_current(local_capture)
            ):
                return
            if reply.error is not None:
                failed = self._bgs_consignes_notice(language.tr(N_("Les conseils BGS n’ont pas pu être recalculés.")))
                failed_documents = {**other_documents, "cards": failed}
                failed_facet = present.here_facets(failed_documents, only="todo", lang=language)["todo"]
                canonical = present.facet_html(failed_facet, "todo", dict(colors), lang=language)
                projection = _LocalConsignesProjection(local_capture, None, canonical, failed=True)
            else:
                projection = _LocalConsignesProjection(local_capture, reply.document, reply.html)
                self._documents["cards"] = reply.document
            unchanged = other_documents == {key: value for key, value in self._documents.items() if key != "cards"}
            self._accept_local_consignes(projection)
            SystemSheet._show_todo_document(self, lang=language, canonical=projection.html if unchanged else None)
            self._render_local_basket()
            self._trace_content()

        self.main._request_view(self._view("bgs_consignes"), compute, apply)

    @staticmethod
    def _bgs_consignes_notice(message: str) -> sheet.Document:
        section = sheet.Section(tr("Objectif BGS"), [("note", message)], key="card:bgs_goal:notice")
        return sheet.Document("", "", [], [section], kind="cards")

    def _ask_dashboard(self, *, opening_advice: bool = False) -> None:
        """Leave the reader and CPU available for the first visible system estimate."""
        facet = self.facet()
        if facet in ("mining", "powerplay", "todo") and (
            self._needs_first_guide(self._physical_target()[0]) or (self._guide_without_history and not opening_advice)
        ):
            return
        if self._dashboard_due or (not self._dashboard_asked and self._independent_strategy_view() is None):
            if _defer_window_read(self, "dashboard"):
                return
            self._dashboard_asked = True
            self._dashboard_due = False
            self.main.strategy_page.refresh(force=True, dashboard_only=True)

    def facet_text(self, key: str) -> str:
        """Le texte brut d'une facette en document (tests, mesures)."""
        return self.facet_texts[key].toPlainText()

    def powerplay_stale(self) -> None:
        """Une donnée de Stratégie a changé (fin d'une tâche Powerplay ou d'historique, jour ciblé, cible) : les fiches
        Stratégie gardées ne valent plus ; celle de la facette affichée se refait tout de suite, l'ancienne restant à
        l'écran jusque-là. Une demande en cours portait les données d'avant : la suivante repart."""
        self._drop_powerplay_personal()
        cache = getattr(self.main, "sheet_cache", None)
        if cache is not None:
            cache.invalidate(sections=("powerplay",))
        self._invalidate_powerplay_decisions()
        address, _name = self._physical_target()
        if self._powerplay_shown_identity == self._powerplay_display_identity(address, self._powerplay_cache_key()):
            self._powerplay_previous = True
            self._show_previous_powerplay("previous")
        elif self._powerplay_shown is not None:
            self._powerplay_shown = None
            self._powerplay_shown_html = ""
            self._powerplay_shown_identity = None
            self._powerplay_previous = False
            self._powerplay_personal_dirty = True
        self._powerplay_details.clear()
        self._powerplay_prose_key = None
        self._powerplay_requested_at.clear()
        self._advance_powerplay_request()
        self._powerplay_pending = None
        if self.facet() == "powerplay" and exposed(self.main.tabs, self):
            self._show_powerplay()

    def _remote_mining_address(self) -> int | None:
        """Only a consulted system distinct from the player's known position can keep dated advice."""
        if self.follow_current or self.guide_address is None or self.guide_address != self._physical_target()[0]:
            return None
        position = self.engine.live.snapshot(self.engine.clock()).get("system_address")
        return self.guide_address if type(position) is int and position > 0 and position != self.guide_address else None

    def remote_mining_receipt(self) -> tuple[Any, ...] | None:
        """Keep the received local estimate while the independent detail checks incoming observations."""
        if (
            self.facet() not in ("mining", "powerplay")
            or self._remote_mining_source is None
            or self._guide_stale
            or not self._cache_commands_current
            or self._cache_failed_presentation is not None
            or self.main._market_strict_verification_required
            or self._remote_quote_guard_input() is not None
            or self._remote_mining_address() is None
        ):
            return None
        stamp, evaluated = self._remote_mining_source
        moment = self.engine.clock()
        if (
            moment < evaluated
            or powerplay.cycle_id(evaluated) != powerplay.cycle_id(moment)
            or self.rules.focus.day(evaluated) != self.rules.focus.day(moment)
            or self._cache_active_key != self._cache_projection_key()
            or not self.engine.ranking_epoch_matches(self._displayed_ranking_epoch)
            or self._cache_guide_source_revision != self.main.sheet_cache.source_revision(self.guide_address, "guide")
        ):
            return None
        admission = self._visible_data_admission()
        return (admission, stamp) if None not in admission else None

    def _cancel_mining_check(self) -> None:
        if self._mining_check is not None:
            self._mining_check.set()
            self._mining_check = None
        self._mining_check_after = 0.0

    def _apply_mining_check(self, address: int, receipt: tuple[Any, ...], observed: str | None) -> None:
        if self._cache_guide_pending is not None or receipt != self.remote_mining_receipt():
            return
        changed = observed != receipt[1]
        visit = self._trace_visit()
        if visit is not None:
            state = "unavailable" if observed is None else "changed" if changed else "unchanged"
            visit.note("verification", "mining_inputs", state)
        if changed:
            self.invalidate_cache(address, sections=("guide",))
            self.refresh_guide()

    def _poll_mining_inputs(self, receipt: tuple[Any, ...]) -> None:
        if self._mining_check is not None or time.monotonic() < self._mining_check_after:
            return
        address = self.guide_address
        if address is None:
            return
        visit = self._trace_visit()
        navigation = self._document_navigation
        cancel = self._mining_check = threading.Event()

        def compute() -> tuple[threading.Event, str | None]:
            try:
                stamp = None if cancel.is_set() else self.engine.remote_mining_inputs(address, cancel.is_set)
            except Exception:  # noqa: BLE001 - an unavailable receipt requires a full guide read
                stamp = None
            return cancel, stamp

        def receive(data: Any) -> None:
            if self._mining_check is not cancel or not isinstance(data, tuple) or data[0] is not cancel:
                return
            self._mining_check = None
            if (
                cancel.is_set()
                or not exposed(self.main.tabs, self)
                or self.facet() != "mining"
                or self._trace_visit() is not visit
                or self._document_navigation != navigation
                or self._physical_target()[0] != address
            ):
                return
            self._mining_check_after = time.monotonic() + POWERPLAY_REFRESH_SECONDS
            self._apply_mining_check(address, receipt, data[1])

        self.main._request_view(self._view("mining_inputs"), compute, receive)

    def resume_window_reads(self) -> None:
        """Recheck the sections of the current sheet that requested work during the window's absence."""
        due = self._window_reads_due
        if not due:
            return
        if "guide" in due:
            self.refresh_guide()
        if "here" in due:
            due.discard("here_recap")
            self.refresh_here(force=True)
        elif "here_recap" in due:
            self.refresh_here(force=True, recap_only=True, target_address=self._here_recap_target())
        facet = self.facet()
        if facet == "powerplay" and "powerplay" in due:
            self._show_powerplay()
        elif facet == "measures" and "combat" in due:
            self._show_combat()
        elif facet == "markets":
            if "markets" in due:
                self._show_markets()
            if not self.markets_panel._here_pending:
                if "markets_around" in due:
                    self.markets_panel.request_around()
                elif "markets_probe" in due:
                    self.markets_panel.request_around(cache_only=True)
        elif facet == "ground" and "ground" in due:
            self._show_ground()
        elif facet == "todo":
            if "fleet" in due:
                self.sync_advice_fleet()
            if "dashboard" in due:
                self._ask_dashboard()
            if "consignes" in due:
                self.dashboard_changed()
        if "failed_rigs" in due and self._physical_guide_failed:
            self._request_failed_rigs()
        if "clock" in due and not self.main._sheet_reads_suspended:
            self.main._refresh_sheet_clock(self)
        if not self.main._sheet_reads_suspended:
            due.clear()

    def refresh_clock_guide(self) -> None:
        """Keep a compatible read in flight when only the periodic timer has elapsed."""
        if self.facet() in ("mining", "powerplay") and not self.follow_current:
            receipt = self.remote_mining_receipt()
            if receipt is not None:
                if self.facet() == "mining" and self._cache_guide_pending is None and not self.main.isMinimized():
                    self._poll_mining_inputs(receipt)
                return
        pending = self._cache_guide_pending
        if pending is not None:
            key = self._cache_projection_key()
            if key is not None and self._guide_pending_for(
                key, self.main.sheet_cache.source_revision(key.address, "guide")
            ):
                requested, epoch = pending[5:]
                moment = self.engine.clock()
                if (
                    requested <= moment
                    and powerplay.cycle_id(requested) == powerplay.cycle_id(moment)
                    and self.rules.focus.day(requested) == self.rules.focus.day(moment)
                    and self.engine.ranking_epoch_matches(epoch)
                ):
                    return
        self.refresh_guide()

    def _show_powerplay(self, *, poll: bool = False, _context_retry: bool = False, preload: bool = False) -> None:
        """Read a visible system's committed detail at most once a minute, retaining its previous rendering.

        Guide/navigation changes also repaint cached facts for the current live context. Passive polls
        avoid that repaint. Pending requests keep their identity rather than restarting at every poll.
        """
        if self._powerplay_stopping or not exposed(self.main.tabs, self):
            return
        if _defer_window_read(self, "powerplay"):
            return
        if self._loading is not None and (
            preload or self.facet() != "powerplay" or self._loading_powerplay_key() is None
        ):
            return
        if preload and (not self.isVisible() or self.facet() != "todo" or self._guide_stale):
            return
        address, _name = self._physical_target()
        self._retire_stale_powerplay_value(address)
        if not preload and self._powerplay_personal_dirty:
            if self._powerplay_previous and address == self._powerplay_shown:
                self._show_previous_powerplay("previous")
            elif address == self._powerplay_shown:
                self.powerplay_panel.show_text(self._powerplay_shown_html)
            else:
                self.powerplay_panel.show_waiting(self._powerplay_html(None))
            self._powerplay_personal_dirty = False
        if self._powerplay_personal is not None and self._powerplay_personal.get("context") != (
            self._personal_powerplay_context()
        ):
            self.personal_powerplay_context_changed()
        if address is None:
            if not preload:
                self.powerplay_panel.show_waiting(self._powerplay_html(None))
                self._powerplay_shown = None
                self._sync_busy()
            return
        active = self._cache_active_key
        if active is not None and active.address == address and active != self._cache_projection_key():
            self.personal_powerplay_context_changed()
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            return
        if address not in self._powerplay_details:
            cache, key = getattr(self.main, "sheet_cache", None), self._powerplay_cache_key()
            retained = cache.get(key, "powerplay", allow_dirty=True) if cache is not None and key is not None else None
            if retained is not None:
                self._restore_powerplay_value(key, retained)
            else:
                self._trace_cache("powerplay", "miss", address)
        if not preload and address in self._powerplay_details and (not poll or self._powerplay_shown != address):
            self._render_powerplay(address, self._powerplay_details[address])
        if not preload and address not in self._powerplay_details and address in self._powerplay_errors:
            if self._powerplay_previous and self._powerplay_shown == address:
                self._show_previous_powerplay("failed", self._powerplay_errors[address])
            else:
                self.powerplay_panel.show_waiting(self._powerplay_errors[address] + self._powerplay_html(None))
        pending_context = getattr(self, "_powerplay_pending_context", None)
        context = self._personal_powerplay_context()
        comparable_context = (context[:6], context[7:])
        if self._powerplay_pending == address and pending_context is not None and pending_context != comparable_context:
            self.personal_powerplay_context_changed()
        if not preload and self._powerplay_pending == address:
            self.main._hurry_view(self._view("here_powerplay"))
            if self._powerplay_previous and self._powerplay_shown == address:
                self._show_previous_powerplay("updating")
            elif self._powerplay_shown != address:
                waiting = "<p>" + html.escape(tr("calcul de la fiche Powerplay…")) + "</p>"
                self.powerplay_panel.show_loading(waiting + self._powerplay_html(None))
            self._sync_busy()
        requested_at = self._powerplay_requested_at.get(address)
        if (
            not self._powerplay_personal_reacquire
            and requested_at is not None
            and time.monotonic() < max(requested_at + POWERPLAY_REFRESH_SECONDS, self._powerplay_poll_after)
        ):
            return
        if not preload and self._powerplay_shown != address:
            waiting = "<p>" + html.escape(tr("calcul de la fiche Powerplay…")) + "</p>"
            self.powerplay_panel.show_loading(waiting + self._powerplay_html(None))
        if self._powerplay_pending != address:
            projection_key = self._powerplay_cache_key()
            prose_key = self._powerplay_projection_prose_key(projection_key)
            if prose_key is None:
                return
            language = i18n.lang(prose_key[0])
            self._powerplay_pending = address
            self._powerplay_personal_reacquire = False
            self._powerplay_requested_at.clear()
            self._powerplay_requested_at[address] = time.monotonic()
            self._advance_powerplay_request()
            seq = self._powerplay_seq
            cancel = self._powerplay_cancel = threading.Event()
            cache = getattr(self.main, "sheet_cache", None)
            source_revision = cache.source_revision(address, "powerplay") if cache is not None else None
            navigation = self._document_navigation
            generation = self._cache_context_generation
            role_stamp = self.engine.role_context_stamp()
            personal_context = self._personal_powerplay_context()
            self._powerplay_pending_context = (personal_context[:6], personal_context[7:])
            ticket = object()
            name = self._view("here_powerplay")
            mining_receipt = self.remote_mining_receipt() if poll else None

            def compute() -> dict[str, Any]:
                try:
                    if cancel.is_set():
                        return {"address": address, "seq": seq, "ticket": ticket}
                    return {
                        "address": address,
                        "seq": seq,
                        "mining_inputs": self.engine.remote_mining_inputs(address, cancel.is_set)
                        if mining_receipt is not None
                        else None,
                        "local": self.engine.powerplay_local_snapshot(
                            address, lang=language, terms_code=prose_key[1], cancelled=cancel.is_set
                        ),
                        "ticket": ticket,
                        "prose_key": prose_key,
                        "cache_source_revision": source_revision,
                        "cache_projection_key": projection_key,
                        "physical_navigation": navigation,
                    }
                except Exception:  # noqa: BLE001 - never send exception text across the local bridge
                    return {
                        "address": address,
                        "seq": seq,
                        "error": True,
                        "ticket": ticket,
                        "prose_key": prose_key,
                        "cache_source_revision": source_revision,
                        "cache_projection_key": projection_key,
                        "physical_navigation": navigation,
                    }
                finally:
                    if cancel.is_set():
                        navigation_trace.refused("read_cancelled")

            def receive(data: Any) -> None:
                if self._powerplay_stopping:
                    return
                if not isinstance(data, dict):
                    self.personal_powerplay_context_changed()
                    return
                if data.get("ticket") is not ticket:
                    navigation_trace.refused("ticket")
                    return
                if seq != self._powerplay_seq or navigation != self._document_navigation:
                    navigation_trace.refused("superseded")
                    return
                effective_context = self._personal_powerplay_context()
                if (
                    generation != self._cache_context_generation
                    or role_stamp != self.engine.role_context_stamp()
                    or projection_key != self._powerplay_cache_key()
                    or personal_context[:6] != effective_context[:6]
                    or personal_context[7:] != effective_context[7:]
                ):
                    navigation_trace.refused("context_changed")
                    self.personal_powerplay_context_changed()
                    if not _context_retry:
                        retry_seq = self._powerplay_seq
                        retry_generation = self._cache_context_generation

                        def retry_visible() -> None:
                            if (
                                self._powerplay_stopping
                                or not exposed(self.main.tabs, self)
                                or self.facet() != "powerplay"
                                or self._physical_target()[0] != address
                                or self._document_navigation != navigation
                                or self._cache_context_generation != retry_generation
                                or self._powerplay_seq != retry_seq
                                or self._powerplay_pending is not None
                                or not self._powerplay_personal_reacquire
                            ):
                                return
                            self._show_powerplay(_context_retry=True)

                        QTimer.singleShot(0, self, retry_visible)
                    return
                self._powerplay_poll_after = time.monotonic() + POWERPLAY_REFRESH_SECONDS
                local = data.get("local")

                def check_mining() -> None:
                    if mining_receipt is not None:
                        self._apply_mining_check(address, mining_receipt, data.get("mining_inputs"))

                public_result = {
                    key: value for key, value in data.items() if key not in ("local", "ticket", "mining_inputs")
                }
                if not isinstance(local, dict) or local.get("independent_state") != "ready":
                    self._drop_powerplay_personal()
                    self._apply_powerplay({**public_result, "error": RuntimeError(tr("fiche Powerplay indisponible"))})
                    check_mining()
                    return
                independent = local["independent"]
                self._drop_powerplay_personal()
                if not self._apply_powerplay({**public_result, "detail": independent}):
                    self.personal_powerplay_context_changed()
                    return
                photo = local.get("personal")
                self._powerplay_personal_notice = bool(
                    local.get("personal_state") != "ready"
                    and isinstance(independent, dict)
                    and any(card.get("need_merits") for card in independent.get("cards", ()))
                )
                if (
                    isinstance(photo, dict)
                    and not self.main._market_strict_verification_required
                    and local.get("personal_state") == "ready"
                    and self.engine.ranking_epoch_matches(photo.get("ranking_epoch"))
                    and self._powerplay_details.get(address) is independent
                ):
                    self._powerplay_personal = {"address": address, "context": effective_context, "photo": photo}
                    if self.facet() == "powerplay" and exposed(self.main.tabs, self):
                        self._render_powerplay(address, independent)
                elif self._powerplay_personal_notice and self.facet() == "powerplay" and exposed(self.main.tabs, self):
                    self._render_powerplay(address, independent)
                check_mining()

            try:
                self.main._request_view(name, compute, receive)
            except Exception:  # noqa: BLE001 - a rejected enqueue must not expose exception text or stale callbacks
                if self._powerplay_seq == seq and self._powerplay_pending == address:
                    self._apply_powerplay(
                        {
                            "address": address,
                            "seq": seq,
                            "error": RuntimeError(tr("fiche Powerplay indisponible")),
                            "cache_source_revision": source_revision,
                            "cache_projection_key": projection_key,
                            "physical_navigation": navigation,
                        }
                    )
                    if self._powerplay_seq == seq and self._powerplay_pending is None:
                        self._advance_powerplay_request()
                        self._powerplay_pending_context = None
                return
            if (
                not preload
                and self._powerplay_seq == seq
                and self._powerplay_pending == address
                and self._powerplay_previous
                and self._powerplay_shown == address
            ):
                self._show_previous_powerplay("updating")
            if not preload:
                self.main._hurry_view(name)
        if not preload:
            self._sync_busy()

    def _apply_powerplay(self, data: Any) -> bool:
        """Admit a correlated detail; a failed refresh keeps the previous charts and explains the failure."""
        failure_revision = None
        if isinstance(data, dict):
            if "seq" in data and data["seq"] != self._powerplay_seq:
                return False
            if data.get("physical_navigation", self._document_navigation) != self._document_navigation:
                return False
            if not self._cache_reply_current(data, "powerplay"):
                navigation_trace.refused("source_revision")
                self._powerplay_pending = None
                self._powerplay_requested_at.pop(data.get("address"), None)
                return False
            if isinstance(data.get("error"), Exception):
                failure_revision = data.get("cache_source_revision")
                data = data["error"]
        if isinstance(data, Exception):
            address = self._powerplay_pending or self._physical_target()[0]
            self._powerplay_pending = None
            failed = "<p>" + html.escape(tr("fiche Powerplay impossible : {0}").format(data)) + "</p>"
            if address is not None:
                self._powerplay_errors.clear()
                self._powerplay_errors[address] = failed
                if address not in self._powerplay_details:
                    self._powerplay_value_revisions[address] = failure_revision
                self._cache_store_powerplay(address)
            visible = self.facet() == "powerplay" and exposed(self.main.tabs, self)
            if visible and self._loading is None and self._powerplay_previous and self._powerplay_shown == address:
                self._show_previous_powerplay("failed", failed)
            elif visible and self._loading is None and self._powerplay_shown != self._physical_target()[0]:
                self.powerplay_panel.show_waiting(failed + self._powerplay_html(None))
            else:
                log.warning("fiche Powerplay non mise à jour : %s", data)
                if visible and self._loading is None and address == self._physical_target()[0]:
                    self.powerplay_panel.show_text(failed + self._powerplay_shown_html)
            self._sync_busy()
            return False
        if not isinstance(data, dict):
            return False
        detail = data.get("detail")
        prose_key = data.get("prose_key")
        if not self._powerplay_context_matches(detail, prose_key, self._powerplay_cache_key()):
            navigation_trace.refused("prose")
            return False
        expected = getattr(self.main, "_market_selection_stamp", None)
        if isinstance(detail, dict) and expected is not None and detail.get("market_selection_stamp") != expected:
            navigation_trace.refused("market_selection")
            return False
        address = int(data["address"])
        if self._powerplay_pending == address:
            self._powerplay_pending = None
        self._powerplay_errors.pop(address, None)
        self._powerplay_details.clear()
        self._trace_powerplay_source = "received"
        self._trace_powerplay_read = navigation_trace.admitted("powerplay")
        self._powerplay_details[address] = data.get("detail")
        self._powerplay_value_revisions.clear()
        self._powerplay_value_revisions[address] = data.get("cache_source_revision")
        self._powerplay_prose_key = prose_key if detail is not None else None
        self._cache_store_powerplay(address)
        if address == self._physical_target()[0] and self.facet() == "powerplay" and exposed(self.main.tabs, self):
            self._render_powerplay(address, data.get("detail"), verified=True)
        self._sync_busy()
        return True

    def _powerplay_html(self, detail: Any, *, historical_prose: tuple[str, str, int] | None = None) -> str:
        """La facette « Powerplay et BGS » en HTML : les faits et les sections de la fiche Stratégie (`detail`), et ceux
        de la fiche du système qui vont avec ; sans fiche Stratégie, ces derniers seuls."""
        admitted = (
            historical_prose is None
            and self._cache_commands_current
            and self.guide_address == self._physical_target()[0]
        )
        prose_key = historical_prose or (
            self._powerplay_prose_key
            if detail is not None
            else self._powerplay_projection_prose_key(self._powerplay_cache_key())
        )
        if not self._valid_powerplay_prose_key(prose_key):
            return ""
        language = i18n.lang(prose_key[0])
        documents = {
            **(self._documents if admitted else {}),
            "strategy": (detail or {}).get("document"),
            # la faction et la population viennent de la fiche Stratégie : le fait « Système » n'en garde que
            # l'économie et la sécurité
            "economy": present.economy_document(
                getattr(self, "_guide_candidate", None), lang=language, terms_code=prose_key[1]
            )
            if detail and admitted
            else None,
        }
        doc = present.here_facets(documents, only="powerplay")["powerplay"]
        return present.facet_html(doc, "powerplay", theme.html_colors(), lang=language)

    def _drop_powerplay_personal(self) -> None:
        """Retire the volatile fragment without changing independent cached data."""
        if getattr(self, "_powerplay_personal", None) is None and not getattr(
            self, "_powerplay_personal_notice", False
        ):
            return
        self._powerplay_personal = None
        self._powerplay_personal_notice = False
        if hasattr(self, "powerplay_panel") and self.facet() == "powerplay" and exposed(self.main.tabs, self):
            if self._powerplay_previous:
                address = self._physical_target()[0]
                pending = self._powerplay_pending == address and address is not None
                error = self._powerplay_errors.get(address, "") if not pending else ""
                self._show_previous_powerplay("updating" if pending else "failed" if error else "previous", error)
            else:
                self.powerplay_panel.show_text(self._powerplay_shown_html)
            self._powerplay_personal_dirty = False
        else:
            self._powerplay_personal_dirty = True

    def _personal_powerplay_context(self) -> tuple[Any, ...]:
        """Capture locally observed owners, without treating them as proof of foreign writes."""
        address = self._physical_target()[0]
        cache = getattr(self.main, "sheet_cache", None)
        revision = cache.source_revision(address, "powerplay") if cache is not None else None
        return (
            address,
            self._document_navigation,
            self._cache_projection_key(),
            self._cache_context_generation,
            self.engine.role_context_stamp(),
            self.engine.estimate_ship_stamp,
            self.engine.ranking_epoch(),
            self.main._market_strict_verification_required,
            i18n.current(),
            terms.current(),
            revision,
        )

    def personal_powerplay_context_changed(self) -> None:
        """Retire a known old local photo and retry only through the existing view owner."""
        if not self._powerplay_evidence_current():
            self._invalidate_powerplay_decisions()
        self._drop_powerplay_personal()
        self._powerplay_personal_reacquire = True
        if self._powerplay_pending is not None:
            self._advance_powerplay_request()
            self._powerplay_pending = None
        self._powerplay_pending_context = None
        if self._powerplay_previous:
            self._show_previous_powerplay("previous")

    def retire_personal_powerplay_if_changed(self) -> None:
        """Revoke a displayed photo on a known projection change."""
        personal = getattr(self, "_powerplay_personal", None)
        if personal is not None and personal.get("context") != self._personal_powerplay_context():
            self.personal_powerplay_context_changed()

    def stop_personal_powerplay(self) -> None:
        """Release this sheet's private state before stopping its worker."""
        self._powerplay_stopping = True
        self._invalidate_powerplay_decisions()
        # Stopping cannot make an old photo current. Retire it without reading
        # live owners or repainting a previous result while the window closes.
        self._powerplay_personal = None
        self._powerplay_personal_notice = False
        self._powerplay_personal_reacquire = True
        if self._powerplay_pending is not None:
            self._advance_powerplay_request()
            self._powerplay_pending = None
        self._powerplay_pending_context = None
        self.main._appliers.pop(self._view("here_powerplay"), None)
        if hasattr(self, "powerplay_panel"):
            self.powerplay_panel.clear_on_stop()

    def _personal_powerplay_html(self, photo: dict[str, Any]) -> str:
        """Render the separate local photo with its dates and each selected role."""
        detail = deepcopy(photo["detail"])
        document = detail.get("document")
        if document is None:
            return ""
        language = i18n.lang(self._powerplay_prose_key[0])
        date_note = language.tr(
            N_("Estimation calculée le {0} à partir du classement du {1} · actualité non garantie")
        ).format(
            combat_present._stamp(photo["calculated_at"], lang=language),
            combat_present._stamp(photo["ranking_captured_at"], lang=language),
        )
        personal_blocks = [("note", date_note)]
        for binding in photo["bindings"]:
            activity = candidate_engine.activity_label({"key": binding["activity"]}, self._powerplay_prose_key[1])
            role = ship_role_view.option_role_text(
                {"role_context": binding["role_context"]}, lang=language, missing_model_as_unknown=True
            )
            personal_blocks.append(("p", language.tr(N_("{0} : {1}")).format(activity, role)))
        for section in document.sections:
            if section.key in (f"card:{photo['card_key']}", f"metrics:{photo['card_key']}"):
                section.blocks[0:0] = personal_blocks
                if section.key.startswith("metrics:"):
                    card = next(
                        (item for item in detail.get("cards", ()) if item.get("key") == photo["card_key"]), None
                    )
                    actions = card.get("private_actions", ()) if card is not None else ()
                    if actions:
                        section.blocks.append(("strong", language.tr(strategy.WHAT_TO_DO)))
                        section.blocks.append(
                            ("bullets", [say(action, language, self._powerplay_prose_key[1]) for action in actions])
                        )
        return self._powerplay_html(detail)

    def _render_powerplay(self, address: int, detail: Any, *, verified: bool = False) -> None:
        if self._loading is not None and (self._loading[0] != address or not detail):
            return
        if self._retire_stale_powerplay_value(address):
            return
        if detail is None and self._powerplay_previous and self._powerplay_shown == address:
            self._show_previous_powerplay("previous")
            return
        if self.main._market_strict_verification_required:
            self._drop_powerplay_personal()
            self._powerplay_personal_notice = True
        self._powerplay_shown_html = self._powerplay_html(detail)
        html_text = self._powerplay_errors.get(address, "") + self._powerplay_shown_html
        personal = self._powerplay_personal
        if personal is not None and personal.get("context") != self._personal_powerplay_context():
            self.personal_powerplay_context_changed()
            personal = None
        if self._loading is None and personal is not None and personal.get("address") == address:
            try:
                html_text = self._personal_powerplay_html(personal["photo"]) or html_text
            except Exception:  # noqa: BLE001 - the independent detail remains safe and visible
                self._drop_powerplay_personal()
                self._powerplay_personal_notice = True
        if self._powerplay_personal_notice:
            notice = html.escape(tr("Estimation personnelle indisponible pour ce classement."))
            html_text = "<p>" + notice + "</p>" + html_text
        if detail:
            if self._loading is None and self.powerplay_panel.focus_box._decisions_suspended:
                self.powerplay_panel.focus_box.resume_decisions()
                self.powerplay_panel._detail_render_key = None
            self.powerplay_panel.show_detail(detail, html_text)
            self._powerplay_global_notice.hide()
            key = self._powerplay_cache_key()
            if key is not None:
                self.main.sheet_cache.mark_presented(key, "powerplay", self._powerplay_cache_admission)
        else:
            self.powerplay_panel.show_waiting(html_text)
        self._powerplay_shown = address
        self._powerplay_previous = False
        self._powerplay_shown_identity = (
            self._powerplay_display_identity(address, self._powerplay_cache_key()) if detail else None
        )
        self._sync_busy()
        self._trace_content(powerplay_verified=verified)

    def _guide_origin_intent(self) -> tuple[Any, ...]:
        key = self._guide_key()
        projection = self._cache_projection_key()
        cache = getattr(self.main, "sheet_cache", None)
        target = key[4]
        revision = cache.source_revision(target[0] if target is not None else None, "guide") if cache else None
        return key, projection, revision, self._document_navigation, self._cache_context_generation

    def _market_verification_pending(self) -> None:
        """Retire market-dependent projections while retaining independent observations and drafts."""
        SystemSheet._retire_guide_commands(self)
        self._invalidate_acquisition_copy()
        self._guide_stale = True
        self._retire_mining_quotes(expired=True)
        self.personal_powerplay_context_changed()
        self._powerplay_personal_notice = True
        address, name = self._physical_target()
        self.markets_panel.invalidate_commands()
        self.markets_panel.show_waiting(name)
        self.rare_circuit.panel.hide()
        self._local_basket_bar.hide()
        self.scenario_bar.hide()
        if address is not None:
            self._show_pending_guide(tr(markets_view.HERE_WAIT))
            if self._powerplay_shown == address:
                self._render_powerplay(address, self._powerplay_details.get(address))

    def _show_pending_guide(self, message: str) -> None:
        """Explain the wait or failure where the player expects local advice."""
        self._show_market_waiting(message)
        self.here_tasks.show_waiting(message)
        waiting = "<p>" + html.escape(message) + "</p>"
        self._show_facet("todo", waiting)
        self._show_facet("mining", waiting)
        self.activity_selector.receive({}, None, None)
        self._show_facet("rules", waiting)

    def _market_verification_failed(self) -> None:
        """Replace pending advice with an honest error without clearing unrelated drafts."""
        if self._physical_target()[0] is None:
            return
        self._show_pending_guide(tr("Choix de marché indisponible."))

    def _set_market_strict_verification_required(self, required: bool) -> None:
        """Publish a strict-market transition after writing its authoritative state."""
        previous = getattr(self.main, "_market_strict_verification_required", False)
        self.main._market_strict_verification_required = required
        if previous != required:
            panel = getattr(self.main, "rare_nearby_panel", None)
            notify = getattr(panel, "market_verification_changed", None)
            if callable(notify):
                notify()

    def _market_origin_refresh_requested(self) -> None:
        """Retire market reads started before an observed newer request."""
        self.main._market_strict_refresh_generation += 1
        if not self.main._market_strict_verification_required:
            for each in self.main.sheets:
                each._market_verification_pending()
            self._set_market_strict_verification_required(True)

    def _prepare_guide_origin(self, *, followup: bool = False) -> None:
        if self._guide_origin_stopping or self.main.quitting or self.engine.stop_event.is_set():
            return
        moved = self._moved_to()
        if moved is not None:
            self._show_loading(*moved)
        intent = self._guide_origin_intent()
        if self._guide_origin_pending is not None and self._guide_origin_pending[1] == intent:
            return
        if _defer_window_read(self, "guide"):
            self._guide_stale = True
            return
        if not followup:
            self._guide_origin_retry_intent = None
        self._guide_origin_seq += 1
        ticket = self._guide_origin_seq
        self._guide_origin_pending = (ticket, intent)
        self._guide_seq += 1
        self._guide_stale = True
        self._retire_mining_quotes(expired=True)
        self._guide_requested_at = time.monotonic()

        need_market = (
            getattr(self.main, "_market_selection_stamp", None) is None
            or self.main._market_strict_verification_required
        )
        read_generation = [self.main._market_strict_refresh_generation]
        self._guide_origin_market = (ticket, read_generation, followup, need_market)
        if need_market:
            if not self.main._market_strict_verification_required:
                for each in self.main.sheets:
                    each._market_verification_pending()
            self._set_market_strict_verification_required(True)

        def prepare() -> tuple[int, bool, str, str | None, int]:
            try:
                with optional_ranking_read():
                    ready = self.engine.ranking_origin_ready() or self.engine.prepare_ranking_origin()
            except Exception:  # noqa: BLE001 - the regular guide still reports its own errors
                ready = False
            status, stamp = "not_requested", None
            read_stamp = getattr(self.engine, "initial_market_selection_stamp", None)
            read_order = 0
            if need_market and callable(read_stamp):
                # A queued ticket can start after another refresh: date its actual
                # read, not its dispatch, without changing the worker's payload.
                read_generation[0] = self.main._market_strict_refresh_generation
                try:
                    status, stamp = read_stamp()
                except Exception:  # noqa: BLE001 - unknown market choice stays unknown
                    status, stamp = "unavailable", None
                read_order = next(self.main._market_strict_read_order)
            return ticket, ready, status, stamp, read_order

        name = self._view("guide_origin")
        self.main._request_view(name, prepare, self._receive_guide_origin)
        self.main._hurry_view(name)

    def _superseded_market_origin(self, pending: tuple[int, tuple[Any, ...]]) -> bool:
        """Discard an older market read and allow at most one coalesced follow-up."""
        market = self._guide_origin_market
        if (
            market is None
            or market[0] != pending[0]
            or not market[3]
            or market[1][0] == self.main._market_strict_refresh_generation
        ):
            return False
        self._guide_origin_pending = None
        self._guide_origin_market = None
        self._guide_stale = True
        self._retire_mining_quotes(expired=True)
        if pending[1] != self._guide_origin_intent():
            self._guide_origin_retry_intent = None
            if exposed(self.main.tabs, self):
                self.refresh_guide()
            return True
        if not exposed(self.main.tabs, self):
            self._guide_origin_retry_intent = None
            return True
        if not self.main._market_strict_verification_required:
            # Another current read has already admitted the global choice.
            self._guide_origin_retry_intent = None
            self.refresh_guide()
        elif not market[2]:
            self._guide_origin_retry_intent = pending[1]
            self._prepare_guide_origin(followup=True)
        else:
            # A newer request also overtook the follow-up; do not spin.
            self._guide_origin_retry_intent = None
            for each in self.main.sheets:
                each._market_verification_failed()
            self._refresh_guide(
                skip_origin=True,
                ranking_unavailable=not self.engine.ranking_origin_ready(),
                market_unavailable=True,
            )
        return True

    def _receive_guide_origin(self, result: Any) -> None:
        if self._guide_origin_stopping or self.main.quitting or self.engine.stop_event.is_set():
            return
        pending = self._guide_origin_pending
        if pending is None:
            return
        if (
            not isinstance(result, tuple)
            or len(result) != 5
            or type(result[0]) is not int
            or type(result[1]) is not bool
            or not isinstance(result[2], str)
            or (result[3] is not None and not isinstance(result[3], str))
            or type(result[4]) is not int
            or result[4] < 0
        ):
            if self._guide_origin_recovery_pending != pending:
                self._guide_origin_recovery_pending = pending
                QTimer.singleShot(0, self, lambda: self._recover_guide_origin(pending))
            return
        if result[0] != pending[0]:
            return
        if self._superseded_market_origin(pending):
            return
        self._guide_origin_pending = None
        self._guide_origin_market = None
        market_received = result[2] in {"initial", "legacy", "received"} and isinstance(result[3], str)
        newest_market_read = result[2] != "not_requested" and result[4] > self.main._market_strict_last_receipt
        if newest_market_read:
            self.main._market_strict_last_receipt = result[4]
            if not market_received:
                self._set_market_strict_verification_required(True)
                for each in self.main.sheets:
                    each._market_verification_failed()
        if pending[1] != self._guide_origin_intent():
            self._guide_origin_retry_intent = None
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            if exposed(self.main.tabs, self):
                self.refresh_guide()
            return
        if newest_market_read and market_received:
            self._set_market_strict_verification_required(not self.main._receive_market_selection_stamp(result[3]))
            if not self.main._market_strict_verification_required:
                for each in self.main.sheets:
                    each._powerplay_personal_reacquire = True
            else:
                for each in self.main.sheets:
                    each._market_verification_failed()
        self._guide_origin_retry_intent = None
        self._refresh_guide(
            skip_origin=True,
            ranking_unavailable=not result[1],
            market_unavailable=(
                getattr(self.main, "_market_selection_stamp", None) is None
                or self.main._market_strict_verification_required
            ),
        )

    def _recover_guide_origin(self, pending: tuple[int, tuple[Any, ...]]) -> None:
        if self._guide_origin_recovery_pending != pending:
            return
        self._guide_origin_recovery_pending = None
        if (
            self._guide_origin_stopping
            or self.main.quitting
            or self.engine.stop_event.is_set()
            or self._guide_origin_pending != pending
        ):
            return
        if self._superseded_market_origin(pending):
            return
        self._guide_origin_pending = None
        self._guide_origin_market = None
        if pending[1] != self._guide_origin_intent():
            self._guide_origin_retry_intent = None
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            if exposed(self.main.tabs, self):
                self.refresh_guide()
            return
        if not exposed(self.main.tabs, self):
            self._guide_origin_retry_intent = None
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            return
        if self._guide_origin_retry_intent != pending[1]:
            self._guide_origin_retry_intent = pending[1]
            self._prepare_guide_origin(followup=True)
            return
        self._guide_origin_retry_intent = None
        if getattr(self.main, "_market_selection_stamp", None) is None:
            self._set_market_strict_verification_required(True)
        self._refresh_guide(
            skip_origin=True,
            ranking_unavailable=not self.engine.ranking_origin_ready(),
            market_unavailable=(
                getattr(self.main, "_market_selection_stamp", None) is None
                or self.main._market_strict_verification_required
            ),
        )

    def stop_guide_origin(self) -> None:
        self._guide_origin_stopping = True
        self._guide_origin_pending = None
        self._guide_origin_market = None
        self._guide_origin_recovery_pending = None
        self._guide_origin_retry_intent = None
        self.main._appliers.pop(self._view("guide_origin"), None)

    def _release_retained_guide(self) -> None:
        if self._retained_guide_read is not None:
            self._retained_guide_read.close()
            self._retained_guide_read = None

    def _advance_document_navigation(self) -> None:
        """Stop readers whose captured document will fail the navigation check on delivery."""
        self._release_retained_guide()
        self._document_replaced.set()
        self._document_replaced = threading.Event()
        self._document_navigation += 1

    def refresh_guide(self) -> None:
        self._refresh_guide(skip_origin=False, ranking_unavailable=False, market_unavailable=False)

    def _refresh_guide(self, *, skip_origin: bool, ranking_unavailable: bool, market_unavailable: bool) -> None:
        """Demande la fiche du guide : calculée hors de l'interface par `_compute_guide`, affichée par
        `_apply_guide`. Le suivi, le système choisi, le filtre et le tri des Destinations sont lus ici, dans le fil de
        l'interface."""
        self._retire_changed_history()
        self._invalidate_changed_scenarios()
        if _defer_window_read(self, "guide"):
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            return
        key = self._guide_key()
        acquisition_context = self._acquisition_context()
        projection_key = self._cache_projection_key()
        self._observe_cache_context(projection_key)
        context_generation = self._cache_context_generation
        if not self._acquisition_copy_current():
            self._invalidate_acquisition_copy()
        cache = getattr(self.main, "sheet_cache", None)
        request_target = key[4]
        first_here = (
            self.follow_current
            and self.guide_address is None
            and self._loading is None
            and not self._physical_guide_failed
        )
        if first_here and request_target != self._header_copy_navigation:
            self._show_loading_header(request_target)
        address = request_target[0] if request_target is not None else None
        source_revision, source_changed = cache.capture_guide_source(address) if cache is not None else (None, None)
        if not skip_origin and self._guide_origin_pending is not None:
            market = self._guide_origin_market
            if market is not None and market[0] == self._guide_origin_pending[0] and market[3]:
                self._market_origin_refresh_requested()
            if self._guide_origin_pending[1] == self._guide_origin_intent():
                return
            self._guide_origin_pending = None
            self._guide_origin_market = None
        ready = getattr(self.engine, "ranking_origin_ready", None)
        need_market = (
            getattr(self.main, "_market_selection_stamp", None) is None
            or self.main._market_strict_verification_required
        ) and callable(getattr(self.engine, "initial_market_selection_stamp", None))
        if not skip_origin and callable(ready) and (not ready() or need_market):
            self._prepare_guide_origin()
            return
        if first_here and request_target is not None and not need_market and not market_unavailable:
            self._show_pending_guide(tr(LOADING_WORDS).format(self.here_name.text()))
            self.refresh_observed_banner()
        ranking_epoch = self.engine.ranking_epoch()
        generation = getattr(self.engine, "role_editor_generation", None)
        self._guide_role_generation = generation() if callable(generation) else None
        prose = rank_prose.RankProseContext(i18n.interface(), terms.current())
        self._guide_stale = False
        self._guide_requested_at = time.monotonic()
        requested_at = self._guide_requested_at
        moved = self._moved_to()
        if moved is not None:
            self._show_loading(*moved)  # Ici : tu viens d'arriver ailleurs, la fiche le dit tout de suite
        if (
            self.facet() == "markets"
            and not market_unavailable
            and self._needs_first_guide(address)
            and (exposed(self.main.tabs, self) or (not self.follow_current and self.main._navigating))
        ):
            self._show_markets()
        self._guide_seq += 1
        seq = self._guide_seq
        document_replaced = self._document_replaced
        reader = navigation_trace.RetainedGuideRead()
        reference_context = (
            self._document_navigation,
            self._facet_reference_generation,
            self._selling_signature,
        )
        goal_controller = getattr(self.main, "bgs_goal_ui", None)
        target_address = key[4][0] if key[4] is not None else None
        bgs_generation = (
            goal_controller.generation_for(target_address)
            if goal_controller is not None and target_address is not None
            else 0
        )
        bgs_read_error = (
            goal_controller.read_error_for(target_address)
            if goal_controller is not None and target_address is not None
            else None
        )
        # les consignes de « Quoi faire » : les cartes du dernier tableau de bord, lu ici, dans le fil de l'interface
        view = self._independent_strategy_view()
        expected = getattr(self.main, "_market_selection_stamp", None)
        if view is not None and expected is not None and view.get("market_selection_stamp") != expected:
            view = None
        name = self._view("guide")
        remote_guard = self._remote_quote_guard_input()
        # A direct Markets opening already reads prices in parallel. Keep its full
        # guide available if the player switches to Rules while that read is running.
        facet = self.facet()
        first_guide = self._needs_first_guide(address)
        if facet in ("mining", "powerplay"):
            defer_history = (
                first_guide
                or self._guide_without_history
                or (address is not None and self._remote_mining_address() == address and remote_guard is None)
            )
        elif facet == "todo":
            defer_history = (
                first_guide
                and getattr(self.main, "guide_views", None) is not None
                and not (self._history_guide_preview is not None and self._history_guide_preview.before_mining)
            )
        else:
            defer_history = facet != "rules" and self._guide_without_history
        self._guide_requested_without_history = defer_history
        if self.facet() == "mining" and self._mining_opened_at is None and self._needs_first_guide(address):
            self._mining_opened_at = requested_at
        opening = self._mining_opened_at

        def failure(reason: str) -> dict[str, Any]:
            return {
                "key": key,
                "seq": seq,
                "activity_history_deferred": defer_history,
                "reference_navigation": reference_context[0],
                "market_selection_stamp": expected,
                "bgs_facts_generation": bgs_generation,
                "bgs_read_error": bgs_read_error,
                "cache_projection_key": projection_key,
                "cache_requested_at": requested_at,
                "cache_source_revision": source_revision,
                "ranking_epoch": ranking_epoch,
                "cache_context_generation": context_generation,
                "strict_market_error": market_unavailable,
                "error": reason,
            }

        def compute() -> dict[str, Any]:
            if market_unavailable:
                return failure(prose.lang.tr("Choix de marché indisponible."))
            try:
                started = time.monotonic() if opening is not None else None
                with navigation_trace.watching_guide_source(source_changed, document_replaced), reader.working():
                    computed = self._compute_guide(
                        key,
                        view,
                        seq,
                        reference_context,
                        prose,
                        expected,
                        acquisition_context,
                        bgs_generation,
                        bgs_read_error,
                        **({"defer_activity_history": True} if defer_history else {}),
                        **({"ranking_unavailable": True} if ranking_unavailable else {}),
                        **({"remote_purchase_guard": remote_guard} if remote_guard is not None else {}),
                    )
                computed["cache_projection_key"] = projection_key
                computed["cache_requested_at"] = requested_at
                computed["cache_source_revision"] = source_revision
                computed["ranking_epoch"] = ranking_epoch
                computed["cache_context_generation"] = context_generation
                local, comparison = computed.pop("_guide_read_seconds", (0.0, 0.0))
                if started is not None:
                    computed["mining_read_times"] = (
                        opening,
                        started - requested_at,
                        time.monotonic() - started,
                        local,
                        comparison,
                    )
                return computed
            except navigation_trace.ReadCancelled as exc:
                return {**failure(""), "guide_cancelled": exc.reason}
            except Exception as exc:  # noqa: BLE001 - correlate failures from every part of the composition
                try:
                    log.exception("Unable to calculate the system sheet")
                except Exception:  # noqa: BLE001 - a logging handler must not strip request identity
                    pass
                try:
                    reason = str(exc)
                except Exception:  # noqa: BLE001 - even an unprintable error must retain its request identity
                    reason = type(exc).__name__
                return failure(reason or type(exc).__name__)

        def apply(payload: Any) -> None:
            # Payload identity, navigation, loading and the last admitted order
            # guard the owner. A newer identical poll does not discard useful work.
            if isinstance(payload, Exception):
                # A bare worker failure has no request identity and may have
                # been posted for a callback that has since been replaced. Keep
                # the displayed sheet, and let the normal poll retry once.
                self._guide_stale = True
                self._retire_mining_quotes(expired=True)
                SystemSheet._retire_guide_commands(self)
                self._invalidate_acquisition_copy()
                return
            self._apply_guide(payload)

        self._release_retained_guide()
        self._retained_guide_read = reader
        self._cache_guide_pending = (
            projection_key,
            self._document_navigation,
            seq,
            source_revision,
            context_generation,
            self.engine.clock(),
            ranking_epoch,
        )
        self.main._request_view(name, compute, apply)
        if self._loading is not None:
            self.main._hurry_view(name)  # la fiche que tu attends passe devant les autres calculs
            if facet == "powerplay" and not market_unavailable:
                self._show_powerplay()

    def _guide_event(self) -> None:
        """Un évènement qui touche la fiche : refaite tout de suite si elle est affichée, à son affichage sinon (aucun
        calcul pour une fiche que tu ne regardes pas, ni pour une fiche consultée sans système)."""
        if not key_is_here(self) and self.followed is None:
            return
        if exposed(self.main.tabs, self):
            self.refresh_guide()
        else:
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)

    def guide_reads_latest_fleet(self) -> bool:
        """A delayed fleet notice can arrive after a replacement guide has already started."""
        if (
            self._cache_guide_pending is None
            or not exposed(self.main.tabs, self)
            or self._guide_stale
            or self._role_retry_waiting
            or self._guide_origin_pending is not None
            or self._guide_role_generation != self.engine.role_editor_generation()
            or self.engine.role_snapshot() is None
        ):
            return False
        key = self._cache_projection_key()
        if key is None or not self._guide_pending_for(key, self.main.sheet_cache.source_revision(key.address, "guide")):
            return False
        if visit := self._trace_visit():
            visit.note("reuse", "guide", "fleet_already_requested")
        return True

    def role_receipt_needed(self) -> bool:
        """Wake a visible waiting owner, not every guide after an unchanged book."""
        if not exposed(self.main.tabs, self) or self._guide_target() is None:
            return False
        if getattr(self, "_role_retry_waiting", False):
            return True
        generation = getattr(self.engine, "role_editor_generation", None)
        requested = getattr(self, "_guide_role_generation", None)
        if (
            self._cache_guide_pending is not None
            and requested is not None
            and callable(generation)
            and requested != generation()
        ):
            return True

        def was_pending(key: Any) -> bool:
            return (
                type(key) is tuple
                and len(key) == 9
                and type(key[7]) is tuple
                and bool(key[7])
                and key[7][0] == "pending"
            )

        admission = getattr(self, "_guide_admitted_key", None)
        if admission is None or was_pending(admission[0]):
            return True
        if self._cache_failed_presentation is not None:
            return True
        pending = self._cache_guide_pending
        projection = pending[0] if pending is not None else None
        return bool(
            isinstance(projection, sheet_cache.ProjectionKey)
            and projection.context
            and was_pending(projection.context[0])
        )

    def _retry_role_guide(self, navigation: int, seq: int) -> None:
        """Recover a receipt that arrived before its waiting sheet was applied."""
        if (
            self._role_retry_waiting
            and not self._guide_origin_stopping
            and not self.main.quitting
            and not self.engine.stop_event.is_set()
            and navigation == self._document_navigation
            and seq == self._guide_seq
            and exposed(self.main.tabs, self)
        ):
            self._guide_event()

    def _guide_key(self) -> tuple[Any, ...]:
        """Ce que suit l'écran Ici, lu dans le fil de l'interface : le suivi, le système choisi, et le filtre et le tri
        de l'écran Destinations, dont la première ligne fait « Mieux ailleurs ». Ce filtre ne choisit que cette ligne :
        la fiche et l'évaluation suivent ce que tu évalues (le pad de ton vaisseau, pas le filtre « pad »). La recherche
        par nom n'en est pas : taper un nom pour trouver une ligne ne change pas ce que « Mieux ailleurs » propose."""
        target = self._guide_target()
        role_context_stamp = getattr(self.engine, "role_context_stamp", None)
        return (
            self.follow_current,
            self.followed,
            replace(self.main._current_filter(), search=""),
            self.main.sort_spec,
            target,
            rank_prose.RankProseContext(i18n.interface(), terms.current()).key,
            getattr(self.engine, "estimate_ship_stamp", None),
            role_context_stamp() if callable(role_context_stamp) else None,
            (target is None or target[0] != self._local_guide_address) and not self._market_refresh_local,
        )

    def _compute_guide(
        self,
        key: tuple[Any, ...],
        view: dict[str, Any] | None = None,
        seq: int = 0,
        reference_context: tuple[int, int, tuple[Any, ...] | None] | None = None,
        prose: rank_prose.RankProseContext | None = None,
        expected_stamp: str | None = None,
        acquisition_context: tuple[Any, ...] | None = None,
        bgs_generation: int | None = None,
        bgs_read_error: str | None = None,
        *,
        ranking_unavailable: bool = False,
        defer_activity_history: bool = False,
        remote_purchase_guard: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Tout ce que l'écran Ici affiche, calculé sans toucher aux widgets : en-tête (A), bandeau de verdict (B, un
        dictionnaire lu dans l'évaluation : `present.here_banner`), relevés (D), « À faire ici » (E,
        `present.here_todo`), synthèse et fiche du système (F), filtrées de ce que les zones portent
        (`present.here_documents`) puis rendues en HTML ; sans système, ce que dit l'écran vide. « Ton bilan ici » (C) a
        son propre calcul (`refresh_here`). `seq` : le numéro de la demande (`refresh_guide`)."""
        _follow_current, _followed, spec, sort, target = key[:5]
        allow_enrichment = key[-1]
        context = prose or (
            rank_prose.RankProseContext(i18n.lang(key[5][0]), key[5][1], key[5][2])
            if len(key) > 6
            else rank_prose.RankProseContext(i18n.interface(), terms.current())
        )
        payload: dict[str, Any] = {
            "key": key,
            "seq": seq,
            "activity_history_deferred": defer_activity_history,
            "acquisition_context": (
                acquisition_context if acquisition_context is not None else self._acquisition_context()
            ),
            "bgs_facts_generation": bgs_generation,
            "bgs_read_error": bgs_read_error,
        }
        if prose is not None:
            # The request owns failures too. A later navigation or market choice
            # must not admit an old error before the successful reply arrives.
            payload["reference_navigation"] = reference_context[0] if reference_context else self._document_navigation
            payload["market_selection_stamp"] = expected_stamp
        retry_context = getattr(self.engine, "_role_retry_context", lambda: None)()
        local_started = time.monotonic()
        try:
            if target is not None:
                visit = navigation_trace.guide_visit(target[0])
                if visit is not None:
                    visit.check_target()
                requested_roles = key[7] if len(key) == 9 else None
                verify_roles = getattr(self.engine, "guide_roles_match", None)
                if requested_roles is not None and callable(verify_roles):
                    with navigation_trace.phase("guide_fleet"):
                        if not verify_roles(requested_roles):
                            payload["roles_superseded_before_guide"] = True
                            return payload
                with navigation_trace.phase("local_guide"):
                    guide = self.engine.guide(
                        target[0],
                        target[1],
                        allow_enrichment=allow_enrichment,
                        prose=context,
                        include_rare_plan=False,
                        **({"include_activity_history": False} if defer_activity_history else {}),
                        document_lang=context.lang,
                        document_terms_code=context.terms_code,
                        **(
                            {"remote_purchase_guard": remote_purchase_guard}
                            if remote_purchase_guard is not None
                            else {}
                        ),
                    )
            else:
                guide = None
        except navigation_trace.ReadCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - l'interface doit rester vivante
            transient = isinstance(exc, (RoleRetryPending, RoleContextChanged)) or (
                isinstance(exc, ship_role_reader.RoleReadFailure)
                and exc.args in (("role_source_changed",), ("role_source_unstable",))
            )
            if transient:
                _log_role_retry(exc)
                if isinstance(exc, ship_role_reader.RoleReadFailure):
                    payload["role_retry_error"] = exc
                    payload["role_retry_context"] = retry_context
                payload["role_retry_pending"] = True
                payload["error"] = tr("Vérification des vaisseaux en cours. Nouvelle tentative automatique.")
            else:
                log.exception("fiche impossible")
                payload["error"] = (
                    tr("Le profil de vaisseaux conservé n'est pas lisible.")
                    if isinstance(exc, ship_role_reader.RoleReadFailure)
                    else str(exc)
                )
            payload["physical_rigs"] = self._failed_rig_reading(
                target, payload.get("reference_navigation", self._document_navigation)
            )
            return payload
        local_seconds = time.monotonic() - local_started
        now = self.engine.clock()
        snapshot = self.engine.with_rig_recovery(self.engine.live.snapshot(now))
        state: dict[str, Any] | None = snapshot
        if guide is not None and snapshot.get("system_address") != guide.get("system_address"):
            state = None
        current = guide.get("system_name") if guide else None
        if current is None:
            current = snapshot.get("star_system")
        address = int(guide["system_address"]) if guide and guide.get("system_address") is not None else None
        # A known consulted place owns its title even without a candidate. With no guide address,
        # preserve the existing live-name and empty-state contract.
        header_state = (
            state
            if state is not None
            else ({"system_address": address, "star_system": current} if address is not None else snapshot)
        )
        candidate = (guide or {}).get("candidate") or {}
        if guide is not None and guide.get("local_activities"):
            from emerit.app.local_activities import retain_references

            guide["local_activities"] = retain_references(
                guide["local_activities"], getattr(self, "_local_activity_data", [])
            )
        penalties_info = present.penalties_info_text(candidate, now, lang=context.lang, terms_code=context.terms_code)
        top = row = None
        comparison_started = time.monotonic()
        possible = getattr(self.engine, "ranking_comparison_possible", None)
        if candidate and not ranking_unavailable and (possible is None or possible()):
            with navigation_trace.phase("destination_comparison"):
                with optional_ranking_read():
                    top = self._top_candidate(address, spec, sort, prose=context)
                    try:
                        row = self.engine.table_row(address, prose=context)
                    except Exception:  # noqa: BLE001 - the optional tooltip does not own the local document
                        pass
        payload["_guide_read_seconds"] = local_seconds, time.monotonic() - comparison_started
        # ce que la collecte fera pour ce système : l'écran ne promet que ce qui viendra vraiment
        collect = self.engine.collection_state(address)
        target_rules = (guide or {}).get("activity_target_rules") or {}
        activity_keys = [score["key"] for score in candidate.get("activity_scores") or () if score.get("key")]
        synthesis = present.synthesis(
            guide,
            state,
            self.rules,
            top,
            observed=True,
            lang=context.lang,
            terms_code=context.terms_code,
            activity_rule_anchors=activity_rule_links.row_anchors((*target_rules, *activity_keys)),
        )
        document = (guide or {}).get("document")
        stations = present.station_details(document if isinstance(document, sheet.Document) else None)
        shown = present.here_documents(
            document if isinstance(document, sheet.Document) else None,
            synthesis,
            candidate,
            collect,
            observed=True,
            lang=context.lang,
        )
        tasks = present.here_tasks(
            guide,
            state,
            self.rules,
            activities=self.engine.activities,
            collect=collect,
            lang=context.lang,
            terms_code=context.terms_code,
        )
        # « dans le système » : la session de jeu est en cours et c'est le système affiché (décision 14)
        in_system = state is not None and present.session_live(snapshot, now)
        readings = (
            present.readings_state(
                candidate,
                in_system=in_system,
                activities=self.engine.activities,
                now=now,
                lang=context.lang,
                terms_code=context.terms_code,
            )
            if guide is not None and candidate
            else None
        )
        try:
            squadron = self.engine.squadron()
        except Exception:  # noqa: BLE001 - sans base lisible : pas d'escadron connu
            squadron = {}
        colors = theme.html_colors()
        # F : les facettes en document, composées des documents filtrés ; « Powerplay et BGS »
        # attend d'être montrée pour sa fiche Stratégie, ses faits de la fiche du système suffisent jusque-là
        bgs_context = None
        bgs_error = bgs_read_error
        if address is not None:
            try:
                with navigation_trace.phase("bgs_goals"):
                    bgs_context = self.engine.bgs_goal_context(address)
            except Exception:  # noqa: BLE001 - keep other activities when the local goal cannot be read
                log.exception("Unable to read the local BGS goal")
                bgs_error = "local_goal_unreadable"
        documents = {
            "sheet": shown["sheet"],
            "synthesis": shown["synthesis"],
            "cards": present.local_consignes_document(
                view,
                address,
                now,
                bgs_context,
                self.rules,
                lang=context.lang,
                terms_code=context.terms_code,
                error=bgs_error,
            )
            if address is not None
            else None,
        }
        if defer_activity_history:
            documents["activity_history"] = present.activity_history_notice(context.lang)
        facet_documents = present.here_facets(
            documents, mining_candidate=candidate, lang=context.lang, terms_code=context.terms_code
        )
        readings_by_activity = (
            {}
            if defer_activity_history
            else present.activity_readings(
                candidate,
                facet_documents["rules"],
                target_rules,
                colors,
                lang=context.lang,
                terms_code=context.terms_code,
                guide=guide,
                rules=self.rules,
            )
        )
        available_facets = {"ground", "markets", "powerplay", "measures"} if address is not None else set()
        available_facets.update(
            key for key, doc in facet_documents.items() if doc.facts or any(section.blocks for section in doc.sections)
        )
        facets_html: dict[str, str] = {}
        if shown["sheet"] is not None or shown["synthesis"] is not None or documents["cards"] is not None:
            for key, doc in facet_documents.items():
                if key != "powerplay":
                    facets_html[key] = present.facet_html(
                        doc, key, colors, lang=context.lang, interactive_quotes=key == "mining"
                    )
        elif guide is not None:
            facets_html = {"mining": f"<pre>{html.escape(guide.get('text') or '')}</pre>"}
        elif current:  # une position sans évaluation : le bandeau dit pourquoi
            facets_html = {"todo": "<p>" + html.escape(tr("Fiche : en attente d'un système évalué.")) + "</p>"}
        if candidate.get("status") == "exclu":
            reason = candidate_engine.exclusion_reason(candidate, lang=context.lang, terms_code=context.terms_code)
            facets_html["rules"] = "<p>" + html.escape(reason or context.lang.tr("raison non précisée")) + "</p>"
        if defer_activity_history:
            # This packet can later be restored as a dated guide. Keep even
            # its stored HTML and rule selector explicit about the missing read.
            waiting = html.escape(context.lang.tr(LOADING_WORDS).format(current or "…"))
            facets_html["rules"] = waiting
        fallback_facets_html = dict(facets_html)
        navigation, generation, previous_signature = reference_context or (
            self._document_navigation,
            self._facet_reference_generation,
            self._selling_signature,
        )
        reference = None
        selling_signature = None
        if address is not None and stations.state != "unavailable":
            selling_signature = (
                address,
                stations.state,
                str(stations.block),
                facets_html.get("mining"),
                context.lang.tr(present.SELLING_MARKETS_LINK),
                context.lang.tr(present.SELLING_PRICE_NOTE),
            )
            if selling_signature != previous_signature:
                generation += 1
            reference = sheet.FacetReference(address, generation, context.lang.tr(present.SELLING_MARKETS_LINK))
            compact = present.here_facets(
                documents,
                only="mining",
                selling_reference=reference,
                mining_candidate=candidate,
                lang=context.lang,
                terms_code=context.terms_code,
            )
            facets_html["mining"] = present.facet_html(
                compact["mining"], "mining", colors, lang=context.lang, interactive_quotes=True
            )
        known = bool(guide and candidate) or bool(snapshot.get("star_system"))
        rigs, rigs_access, rigs_status = self._rig_reading(address, current) if state else (None, None, None)
        rigs_now = self.engine.clock()
        banner = present.here_banner(
            guide,
            state,
            self.rules,
            top,
            row,
            rigs=rigs,
            now=rigs_now,
            position_age=surface_guide.position_age(rigs_status, rigs_now),
            observed=True,
        )
        if banner is not None:
            banner["rigs_ground"] = rigs_access
        header = present.here_header(
            guide, header_state, self.engine.power, lang=context.lang, terms_code=context.terms_code
        )
        header_identity = _received_header_identity(target, header, guide, snapshot)
        payload.update(
            remote_purchase_guard=remote_purchase_guard,
            remote_quote_guard=(guide or {}).get("remote_purchase_guard"),
            market_selection_stamp=(
                ((guide or {}).get("market_selection") or {}).get("stamp")
                if guide is not None
                else self.engine.market_selection_stamp()
            ),
            # ta puissance telle que le moteur la tient (la mémorisée, celle du premier lancement) : jamais celle des
            # réglages de départ, que le moteur remplace
            header=header,
            header_copy_identity=header_identity,
            banner=banner,
            readings=readings,
            default_target=present.default_target_kind(squadron),
            current=current,
            address=address,
            candidate=candidate,
            penalties_info=penalties_info,
            res_key=present.res_form_key(candidate),
            res_notes=present.res_notes_text(candidate, lang=context.lang, terms_code=context.terms_code),
            # la ligne « Session de minage » propose l'emplacement à exploiter le plus proche, là où tu es (D220)
            todo=guide_qt.mining_link(
                present.here_todo(tasks, shown["gaps"], candidate, lang=context.lang),
                self.engine,
                address if state else None,
                current,
            ),
            empty=(
                present.here_unevaluated_empty()
                if known and not candidate
                else present.here_empty(self.engine.journal_status(), first=not self._here_oriented)
            ),
            facets_html=facets_html,
            fallback_facets_html=fallback_facets_html,
            station_details=stations,
            station_language=context.lang.code,
            activity_target_rules=target_rules,
            activity_readings=readings_by_activity,
            default_activity_reading=next((key for key, page in readings_by_activity.items() if page.selected), None),
            facet_reference=reference,
            selling_signature=selling_signature,
            reference_navigation=navigation,
            available_facets=available_facets,
            documents=documents,
            bgs_goal_context=bgs_context,
            local_context_stamp=(guide or {}).get("local_context_stamp"),
            ship_role_context_stamp=(guide or {}).get("ship_role_context_stamp"),
            local_activities=(guide or {}).get("local_activities") or [],
            local_activity_evaluations=(guide or {}).get("local_activity_evaluations") or [],
            fleet=(guide or {}).get("fleet") or {},
            evaluation_snapshot_at=(guide or {}).get("generated_at"),
            remote_mining_inputs=(guide or {}).get("remote_mining_inputs"),
            position=snapshot.get("system_address"),  # ta position au calcul : Ici sait quand tu en changes
        )
        return payload

    def _guide_source_replaced(self, payload: dict[str, Any]) -> None:
        """Let a cold visible sheet retry. A late callback cannot retire a newer read."""
        navigation_trace.refused("source_revision")
        seq = payload.get("seq")
        if seq is not None and seq != self._guide_seq:
            return
        self._cache_guide_pending = None
        self._guide_stale = True
        self._retire_mining_quotes(expired=True)
        target = payload["key"][4]
        if (
            target is not None
            and target == self._guide_target()
            and self._needs_first_guide(target[0])
            and not self._guide_origin_stopping
            and not self.main.quitting
            and exposed(self.main.tabs, self)
        ):
            self._guide_event()

    def _apply_guide(self, payload: Any) -> None:
        """Affiche une fiche calculée, si elle correspond encore à ce que suit le guide."""
        if isinstance(payload, Exception):
            self._retire_mining_quotes(expired=True)
            self._end_loading()
            reason = tr("fiche impossible : {0}").format(i18n.reason(payload))
            if getattr(self, "_rare_activity_display", None) is None or not self._show_failed_rare_refresh(
                clear_cards=True
            ):
                self._show_facet("todo", f"<p>{html.escape(reason)}</p>")
            self._apply_banner(present.unevaluated_banner(reason))
            self.refresh_observed_banner()
            return
        if payload.get("guide_cancelled") == "source_revision":
            self._guide_source_replaced(payload)
            return
        if payload.get("guide_cancelled") == "document_replaced":
            navigation_trace.refused("document_replaced")
            return
        if payload.get("guide_cancelled") or payload.get("roles_superseded_before_guide"):
            navigation_trace.refused(payload.get("guide_cancelled") or "fleet_changed_before_read")
            if payload.get("seq") == self._guide_seq and not self._guide_origin_stopping and not self.main.quitting:
                self._cache_guide_pending = None
                self._guide_event()
            return
        if self.main._market_strict_verification_required and not payload.get("strict_market_error"):
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            SystemSheet._retire_guide_commands(self)
            self._invalidate_acquisition_copy()
            return
        if not self.engine.ranking_epoch_matches(payload.get("ranking_epoch")):
            navigation_trace.refused("ranking_revision")
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            return
        if (
            "cache_context_generation" in payload
            and payload["cache_context_generation"] != self._cache_context_generation
        ):
            navigation_trace.refused("cache_context")
            return
        if payload.get("candidate") and not present.valid_snapshot_time(payload.get("evaluation_snapshot_at")):
            payload = {**payload, "error": tr("Date de l'évaluation locale indisponible")}
        if payload.get("key") != self._guide_key():
            navigation_trace.refused("guide_target")
            return  # demandée pour un autre système ou un autre filtre : la bonne fiche est en route
        if payload.get("activity_history_deferred") and (
            self.facet() == "rules"
            or (
                self.facet() == "todo"
                and (
                    (self._history_guide_preview is not None and self._history_guide_preview.before_mining)
                    or (not self._guide_without_history and not self._needs_first_guide(self._physical_target()[0]))
                )
            )
        ):
            navigation_trace.refused("history_required")
            if self._cache_guide_pending is not None and self._cache_guide_pending[2] == payload.get("seq"):
                self._cache_guide_pending = None
            return
        role_stamp = payload.get("ship_role_context_stamp")
        if role_stamp is not None:
            current_role_stamp = getattr(self.engine, "role_context_stamp", None)
            if not callable(current_role_stamp) or role_stamp != current_role_stamp():
                navigation_trace.refused("fleet_revision")
                self._guide_stale = True
                self._retire_mining_quotes(expired=True)
                return
        cache = getattr(self.main, "sheet_cache", None)
        request_target = payload["key"][4]
        address = request_target[0] if request_target is not None else None
        if (
            cache is not None
            and "cache_source_revision" in payload
            and payload["cache_source_revision"] != cache.source_revision(address, "guide")
        ):
            self._guide_source_replaced(payload)
            return
        if "cache_projection_key" in payload and payload["cache_projection_key"] != self._cache_projection_key():
            navigation_trace.refused("projection")
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            return
        stamp = payload.get("local_context_stamp")
        if stamp is not None:
            from emerit.app.local_activities import context_stamp

            current = self.engine.live.snapshot(self.engine.clock())
            if hasattr(self.engine, "estimate_ship_stamp"):
                current["estimate_ship_stamp"] = self.engine.estimate_ship_stamp
            if stamp != context_stamp(current, self.engine.power):
                navigation_trace.refused("activity_context")
                self._guide_stale = True
                self._retire_mining_quotes(expired=True)
                self._invalidate_changed_scenarios()
                return
        if payload.get("reference_navigation", self._document_navigation) != self._document_navigation:
            navigation_trace.refused("navigation")
            return
        if (
            self._market_selection_stamp is not None
            and ("market_selection_stamp" in payload or not payload.get("error"))
            and payload.get("market_selection_stamp") != self._market_selection_stamp
        ):
            self._guide_stale = True
            self._retire_mining_quotes(expired=True)
            return
        if (
            self._loading is not None or self._history_guide_preview is not None or self._physical_guide_failed
        ) and int(payload.get("seq") or 0) < self._loading_seq:
            return  # demandée avant que la fiche change de système : la sienne est en route
        if payload.get("error"):
            controller = getattr(self.main, "bgs_goal_ui", None)
            request_target = payload["key"][4]
            address = request_target[0] if request_target is not None else None
            if (
                controller is not None
                and address is not None
                and (
                    (
                        payload.get("bgs_facts_generation") is not None
                        and payload["bgs_facts_generation"] != controller.generation_for(address)
                    )
                    or ("bgs_read_error" in payload and payload["bgs_read_error"] != controller.read_error_for(address))
                )
            ):
                return
        admitted_key = (payload.get("key"), payload.get("reference_navigation", self._document_navigation))
        received_seq = int(payload.get("seq") or 0)
        admissions = getattr(self, "_guide_admissions", {})
        remembered = admissions.get(admitted_key)
        evicted_seq = getattr(self, "_guide_evicted_seq", -1)
        if remembered is None and getattr(self, "_guide_admitted_key", None) == admitted_key:
            remembered = getattr(self, "_guide_admitted_seq", 0)
        if (remembered is not None and received_seq < remembered) or (
            remembered is None and received_seq <= evicted_seq
        ):
            return
        retained_origin = self._visible_data_admission()
        activation = self._cache_activation
        if payload.get("error") and retained_origin == (None, None) and activation is not None:
            original, navigation, languages = activation
            original_target = original[0][0][4] if original[0] is not None else None
            if (
                navigation == self._document_navigation
                and languages == (i18n.current(), terms.current())
                and original_target is not None
                and original_target[0] == address
                and original[1] is not None
            ):
                retained_origin = original
        strict_market_error = bool(payload.get("strict_market_error"))
        retain_failed = (
            bool(payload.get("error"))
            and not strict_market_error
            and not self._market_refresh_local
            and self._cache_active_key is not None
            and self._cache_active_key.address == address == self.guide_address
            and bool(self._documents)
            and retained_origin[0] is not None
            and retained_origin[1] is not None
            and self.engine.ranking_epoch_matches(getattr(self, "_displayed_ranking_epoch", None))
        )
        # Preserve A's effective receipt across B, without treating the newest
        # pending request or B's receipt as A's success. Forgotten keys alone
        # receive a conservative floor derived from actual LRU evictions.
        admissions.pop(admitted_key, None)
        admissions[admitted_key] = received_seq
        while len(admissions) > 32:
            evicted_seq = max(evicted_seq, admissions.pop(next(iter(admissions))))
        self._guide_admissions, self._guide_evicted_seq = admissions, evicted_seq
        if getattr(self, "_guide_admitted_key", None) != admitted_key:
            self._role_busy_retries = 0
        self._guide_admitted_key, self._guide_admitted_seq = admitted_key, received_seq
        pending = self._cache_guide_pending
        if pending is not None and pending[1:3] == (self._document_navigation, received_seq):
            self._cache_guide_pending = None
        self._observed_admission = (
            admitted_key,
            received_seq,
            self._document_navigation,
            i18n.current(),
            terms.current(),
        )
        if not payload.get("error"):
            self._guide_stale = False
        self._role_retry_waiting = bool(payload.get("role_retry_pending"))
        retry_error = payload.get("role_retry_error")
        retry_delay = ROLE_RETRY_SECONDS[0]
        if isinstance(retry_error, RoleReadBusy) and self.engine.role_snapshot() is not None:
            retry_delay = ROLE_RETRY_SECONDS[self._role_busy_retries]
            self._role_busy_retries = min(self._role_busy_retries + 1, len(ROLE_RETRY_SECONDS) - 1)
        else:
            self._role_busy_retries = 0
            if retry_error is not None and not self.engine._role_retry_remaining():
                self.engine._arm_role_retry(retry_error, expected=payload.get("role_retry_context"))
        if self._role_retry_waiting:
            self._guide_stale = True
            if self.engine.role_snapshot() is not None:
                navigation = self._document_navigation
                seq = int(payload.get("seq") or 0)
                QTimer.singleShot(int(retry_delay * 1000), self, lambda: self._retry_role_guide(navigation, seq))
        if (
            payload.get("error")
            and (
                payload.get("role_retry_pending")
                or (self._history_guide_preview is not None and self._history_guide_preview.before_mining)
            )
            and self._history_preview_current()
        ):
            self._guide_stale = True
            SystemSheet._retire_guide_commands(self)
            self._invalidate_acquisition_copy()
            self._receive_failed_physical(payload)
            status = (
                tr("Données conservées · actualité inconnue · nouvelle tentative automatique")
                if payload.get("role_retry_pending")
                else tr(CACHE_FAILED_WORDS)
            )
            self.here_line.setText(status)
            if self._history_guide_preview.before_mining:
                notice = "\n".join(filter(None, (status, self.evaluation_age.text())))
                for label in self._history_facet_notices.values():
                    label.setText(notice)
            return
        history_choice = None
        if self._history_guide_preview is not None:
            if self._history_guide_preview.before_mining:
                history_choice = self._history_activity_selector.choice
            self._hide_history_guide()
        self._end_loading()
        self._position = payload.get("position")
        if payload.get("error"):
            self._retire_mining_quotes(expired=True)
            navigation_trace.refused("calculation_error")
            self._cache_activation = None
            self._cache_failed_presentation = None
            SystemSheet._retire_guide_commands(self)
            cache, cache_key = getattr(self.main, "sheet_cache", None), self._cache_active_key
            if cache is not None and cache_key is not None:
                cache.invalidate(cache_key.address, sections=("guide",))
            if self._market_refresh_local and not strict_market_error:
                self._show_acquisition_advice(None)
                self._show_market_waiting(tr("Choix enregistré · calcul local non actualisé. Marchés propose Relire."))
                target = self._guide_target()
                if target is not None and self._market_selection_stamp is not None:
                    self.markets_panel.local_calculation_failed(self._market_selection_stamp, address=target[0])
                self._guide_stale = True
                self._retire_mining_quotes(expired=True)
                self._receive_failed_physical(payload)
                return
            if retain_failed:
                if self._guide_without_history and not payload.get("activity_history_deferred"):
                    self._documents["activity_history"] = present.activity_history_notice(i18n.interface(), failed=True)
                    self._show_todo_document()
                self._cache_failed_presentation = (
                    retained_origin,
                    (admitted_key, received_seq),
                    self._document_navigation,
                    (i18n.current(), terms.current()),
                )
                self._observed_admission = (
                    *retained_origin,
                    self._document_navigation,
                    i18n.current(),
                    terms.current(),
                )
                self.here_line.setText(
                    tr("Données conservées · actualité inconnue · nouvelle tentative automatique")
                    if payload.get("role_retry_pending")
                    else tr(CACHE_FAILED_WORDS)
                )
                self._guide_stale = True
                self._retire_mining_quotes(expired=True)
                self._invalidate_acquisition_copy()
                if getattr(self, "_rare_activity_display", None) is not None:
                    self._show_failed_rare_refresh()
                self.refresh_observed_banner()
                self._receive_failed_physical(payload)
                return
            self._show_acquisition_advice(None)
            retire_basket = getattr(self, "_retire_local_basket", None)
            if callable(retire_basket):
                retire_basket()
            error_text = (
                payload["error"]
                if strict_market_error or payload.get("role_retry_pending")
                else tr("fiche impossible : {0}").format(payload["error"])
            )
            self.here_line.setText(error_text)
            if strict_market_error:
                self._show_pending_guide(error_text)
            else:
                if getattr(self, "_rare_activity_display", None) is None or not self._show_failed_rare_refresh(
                    clear_cards=True
                ):
                    self._show_facet("todo", f"<p>{html.escape(str(error_text))}</p>")
                if not self._documents and getattr(self, "_rare_activity_display", None) is None:
                    self._show_facet("mining", f"<p>{html.escape(str(error_text))}</p>")
                    self._show_facet("rules", f"<p>{html.escape(str(error_text))}</p>")
            banner = present.unevaluated_banner(error_text)
            wait_key = (
                (self._document_navigation, i18n.current(), terms.current(), error_text)
                if payload.get("role_retry_pending")
                else None
            )
            if wait_key is None or wait_key != self._role_wait_banner_key or banner != self._banner:
                self._apply_banner(banner)
            self.refresh_observed_banner()
            self._role_wait_banner_key = wait_key
            self._receive_failed_physical(payload)
            return
        expected_remote = payload.get("remote_purchase_guard")
        observed_remote = payload.get("remote_quote_guard")
        if (
            isinstance(expected_remote, Mapping)
            and expected_remote == self._remote_quote_guard_input()
            and isinstance(observed_remote, Mapping)
            and (
                any(
                    isinstance(observed_remote.get(side), Mapping)
                    and observed_remote[side].get("status") == "changed"
                    and observed_remote[side].get("identity")
                    == {key: expected_remote[side].get(key) for key in ("market_id", "commodity", "obs_id")}
                    for side in ("purchase", "sale")
                    if isinstance(expected_remote.get(side), Mapping)
                )
                or (
                    isinstance(expected_remote.get("powerplay"), Mapping)
                    and isinstance(observed_remote.get("powerplay"), Mapping)
                    and observed_remote["powerplay"].get("status") == "changed"
                    and observed_remote["powerplay"].get("identity") == expected_remote["powerplay"]
                )
                or (
                    isinstance(expected_remote.get("personal_sale"), Mapping)
                    and isinstance(observed_remote.get("personal_sale"), Mapping)
                    and observed_remote["personal_sale"].get("status") == "changed"
                    and _same_personal_sale_identity(
                        observed_remote["personal_sale"].get("identity"), expected_remote["personal_sale"].get("quote")
                    )
                )
            )
        ):
            current_remote = getattr(self, "_remote_rare", None)
            if current_remote is not None:
                self.rare_circuit.retire_changed_remote(current_remote[0])
        elif (
            isinstance(expected_remote, Mapping)
            and expected_remote == self._remote_quote_guard_input()
            and isinstance(expected_remote.get("personal_sale"), Mapping)
            and getattr(self, "_remote_rare", None) is not None
        ):
            personal = observed_remote.get("personal_sale") if isinstance(observed_remote, Mapping) else None
            if (
                not isinstance(personal, Mapping)
                or personal.get("status") != "unchanged"
                or not _same_personal_sale_identity(
                    personal.get("identity"), expected_remote["personal_sale"].get("quote")
                )
            ):
                self._set_personal_remote_verification(self._remote_rare[0], expected_remote)
            elif getattr(self, "_personal_remote_verification", None) == (self._remote_rare[0], expected_remote):
                self.confirm_personal_remote_reading(self._remote_rare[0], fresh=False)
        rarity = observed_remote.get("rarity") if isinstance(observed_remote, Mapping) else None
        if (
            isinstance(rarity, Mapping)
            and rarity.get("status") in {"changed", "recheck"}
            and isinstance(expected_remote, Mapping)
            and expected_remote == self._remote_quote_guard_input()
            and rarity.get("identity") == expected_remote.get("rarity")
            and getattr(self, "_remote_rare", None) is not None
        ):
            self.rare_circuit.verify_remote_rarity(self._remote_rare[0], rarity.get("window_id"))
        self._cache_activation = None
        self._cache_failed_presentation = None
        self._cache_commands_current = True
        self._physical_guide_failed = False
        self._failed_physical_rigs = None
        self._cache_active_key = self._cache_projection_key()
        self._cache_guide_source_revision = payload.get(
            "cache_source_revision", cache.source_revision(address, "guide") if cache is not None else None
        )
        self._render_received_guide(payload, (admitted_key, received_seq))
        if history_choice is not None:
            self.activity_selector.choose(history_choice)
        timings = payload.get("mining_read_times")
        if timings is not None and timings[0] == self._mining_opened_at and self.facet() == "mining":
            self._mining_paint_times = timings
            self._mining_opened_at = None
        self._cache_store_guide(payload, (admitted_key, received_seq))

    def _render_received_guide(
        self, model: dict[str, Any], admission: tuple[Any, ...], *, cached: bool = False
    ) -> None:
        """Paint admitted values without replaying a worker or changing its receipt."""
        self._trace_guide_source = (
            ("cache" if self._cache_commands_current else "dated_cache") if cached else "received"
        )
        self._trace_guide_read = 0 if cached else navigation_trace.admitted("guide")
        self._trace_guide_visit = None if cached else navigation_trace.guide_visit(model.get("address") or 0)
        self._trace_guide_admission = admission
        self._guide_without_history = bool(model.get("activity_history_deferred"))
        if cached:
            # Restoring a warm guide must not issue a new speculative read.
            # A packet from another navigation cannot bypass its original context.
            self._markets_preload_arm = None
            self._markets_preload_attempted = None
            self._markets_preload_epoch += 1
            self._markets_preload_packet = None
        self._powerplay_preload_arm = None
        admitted_key, received_seq = admission
        projection = self._cache_active_key
        reading_pages = model.get("activity_readings") or {}
        self._activity_rule_links = (
            activity_rule_links.ActivityRuleLinks.for_rows(
                model.get("activity_target_rules") or {},
                i18n.lang(projection.language),
                projection.terms_language,
                reading_pages,
            )
            if projection
            else None
        )
        self._activity_rule_admission = admission
        if refresh := getattr(self.main, "refresh_activity_rule_context", None):
            refresh()
        self._displayed_ranking_epoch = model.get("ranking_epoch")
        evaluation_at = model.get("evaluation_snapshot_at")
        inputs = model.get("remote_mining_inputs")
        self._remote_mining_source = None
        if present.valid_snapshot_time(evaluation_at):
            if isinstance(inputs, str):
                evaluated = powerplay.parse_timestamp(evaluation_at)
                self._remote_mining_source = inputs, evaluated
            self.evaluation_age.setText(
                tr("Évaluations locales du {0} · actualité non garantie").format(present._fmt_moment(evaluation_at))
            )
            self.evaluation_age.setVisible(True)
        else:
            self.evaluation_age.setText("")
            self.evaluation_age.setVisible(False)
        self._physical_guide_failed = False
        self._failed_physical_rigs = None
        self._sync_failed_rig_watch()
        self._local_consignes_projection = None
        self._local_activity_data = model.get("local_activities") or []
        self.guide_system_name = model["current"]
        previous_address = self.guide_address
        self.guide_address = model["address"]
        if self.powerplay_panel.bgs_goal_panel is not None:
            self.powerplay_panel.bgs_goal_panel.show_system(
                self.guide_address,
                self.guide_system_name or "",
                self._document_navigation,
                reuse_confirmed=cached and self._cache_commands_current,
            )
        if previous_address != self.guide_address and exposed(self.main.tabs, self):
            self.main._sync_powerplay_interest()
        self._market_refresh_local = False
        self._show_consulted()
        stamp = model.get("market_selection_stamp")
        if not cached and isinstance(stamp, str) and self.guide_address is not None:
            self.markets_panel.local_calculation_ready(stamp, address=self.guide_address)
        self._header_copy_identity = model.get("header_copy_identity")
        key = admitted_key[0] if isinstance(admitted_key, tuple) and admitted_key else None
        self._header_copy_navigation = key[4] if isinstance(key, tuple) and len(key) > 4 else None
        self._apply_header(model["header"], model["default_target"])
        self._acquisition_admission = (
            admitted_key,
            received_seq,
            model.get("acquisition_context"),
            model.get("market_selection_stamp"),
        )
        self._acquisition_effective_key = (self._guide_key(), self._document_navigation)
        self._apply_banner(model["banner"], received=cached)
        # aucun système : la phrase d'attente et ses deux boutons à la place de B à F ; un système que rien n'évalue :
        # le bandeau dit pourquoi, et les deux boutons remplacent C à F, qui n'auraient rien à montrer
        known = self.guide_address is not None or bool(model["header"].get("known"))
        evaluated = known and bool(model["candidate"])
        local_known = self.guide_address is not None
        if known and not self._here_oriented:
            # les lignes d'orientation ne reviennent plus, ni dans l'autre fiche, ni relancé
            for each in getattr(self.main, "sheets", (self,)):
                each._here_oriented = True
            self.main._persist(HERE_ORIENTED_KEY, "1")
        self.here_empty.show_empty(model["empty"])
        # Local panels and documents with actual content remain available without a candidate.
        # Keep the existing verdict's explanation outside the empty-state mask.
        blocked = self.facet_bar.blockSignals(True)
        for index, key in enumerate(present.SHEET_FACETS):
            enabled = evaluated or (
                local_known and key in model.get("available_facets", {"ground", "markets", "powerplay"})
            )
            self.facet_bar.setTabEnabled(index, enabled)
            self.facet_bar.setTabToolTip(
                index, tr(present.FACET_TIPS[key]) if enabled else tr("Fiche : en attente d'un système évalué.")
            )
        self.facet_bar.blockSignals(blocked)
        if local_known and not evaluated and not self.facet_bar.isTabEnabled(self.facet_bar.currentIndex()):
            self.show_facet("ground", quiet=True)
        self._here_empty_holder.setVisible(not (evaluated or local_known))
        self.here_splitter.setVisible(evaluated or local_known)
        self.here_tasks.setVisible(evaluated)
        self.here_recap.setVisible(evaluated)
        candidate = model["candidate"]
        penalties_key = (self.guide_address, candidate.get("ssp"), candidate.get("bfp"))
        if penalties_key != self._penalties_key:
            for box, value in ((self.ssp_box, penalties_key[1]), (self.bfp_box, penalties_key[2])):
                box.blockSignals(True)
                box.setCurrentIndex(max(box.findData(value), 0) if value else 0)
                box.blockSignals(False)
            self._penalties_key = penalties_key
        # l'estimation s'affiche dans la liste sans être choisie : « ? (~Moderate) » reste « non relevé »
        for box, key in ((self.ssp_box, "ssp"), (self.bfp_box, "bfp")):
            guess = None if candidate.get(key) else candidate.get(f"{key}_estimated")
            box.setItemText(0, f"? (~{present.penalty_level(guess)})" if guess else "?")
        # le formulaire n'est proposé que là où ces pénalités pèsent ; ailleurs la ligne dit « sans objet ici »
        offered = present.penalty_form_offered(candidate)
        for widget in self.penalty_form_widgets:
            widget.setVisible(offered)
        self.penalties_intro.setVisible(offered)
        # le ciblage n'est pas une pénalité : ses jours se décochent dans l'encadré des jours, jamais par ce bouton
        self.forget_penalties_button.setVisible(not offered and bool(candidate.get("ssp") or candidate.get("bfp")))
        self.penalties_info.setText(model["penalties_info"])
        self._guide_candidate = candidate
        res_key = model["res_key"]
        if res_key != self._res_form_key:
            if self._res_form_key is None or res_key[0] != self._res_form_key[0]:
                # autre système : le hotspot et le niveau choisis pour le précédent ne valent pas pour lui
                for box in (self.res_material_box, self.res_level_box):
                    box.blockSignals(True)
                    box.setCurrentIndex(0)
                    box.blockSignals(False)
            self._res_form_key = res_key
            self._refresh_res_rings()
            self._refresh_res_materials()
        self.res_note_info.setText(model["res_notes"])
        self._apply_readings(model["readings"], model["address"])
        self.here_tasks.show_todo(model["todo"])
        reference = model.get("facet_reference")
        station_language = model.get("station_language")
        station_options = {} if station_language is None else {"lang": i18n.lang(station_language)}
        received = (
            isinstance(reference, sheet.FacetReference)
            and reference.address == self.guide_address
            and self.markets_panel.receive_stations(
                reference.address,
                self.guide_system_name,
                reference.generation,
                model["station_details"],
                **station_options,
            )
        )
        if received:
            self._facet_reference = reference
            self._facet_reference_generation = reference.generation
            self._selling_signature = model["selling_signature"]
        else:
            self._facet_reference = None
            self._selling_signature = None
            self.markets_panel.clear_station_details()
        facets_html = model["facets_html"] if received else model.get("fallback_facets_html", model["facets_html"])
        self._documents = dict(model["documents"])
        facets_html = self._bind_mining_quotes(facets_html, model, admission)
        controller = getattr(self.main, "bgs_goal_ui", None)
        local = None if cached else model.get("bgs_goal_context")
        confirmed = controller.confirmed.get(self.guide_address) if controller is not None else None
        actual_generation = (
            controller.generation_for(self.guide_address)
            if controller is not None and self.guide_address is not None
            else None
        )
        actual_read_error = (
            controller.read_error_for(self.guide_address)
            if controller is not None and self.guide_address is not None
            else None
        )
        bgs_stale = (
            (local is not None and confirmed is not None and local.document != confirmed)
            or (
                model.get("bgs_facts_generation") is not None
                and actual_generation is not None
                and model["bgs_facts_generation"] != actual_generation
            )
            or ("bgs_read_error" in model and model["bgs_read_error"] != actual_read_error)
        )
        evaluations = model.get("local_activity_evaluations") or []
        if [item.get("conditions") for item in evaluations] != [
            item.get("conditions") for item in self._local_activity_evaluations
        ]:
            self._scenario_memory.invalidate(None)
        self._local_activity_evaluations = evaluations
        self._scenario_synthesis = self._documents.get("synthesis")
        self._scenario_memory.invalidate(
            self._local_activity_evaluations[0]["context"] if self._local_activity_evaluations else None
        )
        selected = (model.get("fleet") or {}).get("selected") or {}
        writer_pending = "journal_commit_pending" in (selected.get("reasons") or ())
        if writer_pending and self._current_rare_activity_display() is not None:
            self._rare_activity_display_state = "pending"
        else:
            self._rare_activity_display = None
            self._rare_activity_display_state = None
        render_scenarios = self._scenario_synthesis is not None and bool(evaluations)
        if not cached and model["address"] is not None:
            self._ask_dashboard()
        projection = self._local_consignes_projection
        cached_failure = cached and model.get("local_consignes_failed") is True
        # A warm return can keep its last successful cards readable while the refresh is pending.
        pending_notice = bgs_stale and (not cached or cached_failure)
        if projection is None and (pending_notice or cached_failure):
            capture = self._local_consignes_frame()
            if pending_notice:
                projection = _LocalConsignesProjection(capture, None, "")
            else:
                # Restore the failure only under its original guide admission and source revision.
                capture = (admission, capture[1], model.get("cache_source_revision"), *capture[3:])
                projection = _LocalConsignesProjection(capture, None, facets_html.get("todo", ""), failed=True)
            self._local_consignes_projection = projection
        notice = projection is not None and projection.document is None
        render_todo = notice or render_scenarios
        self.activity_selector.receive(reading_pages, self.guide_address, model.get("default_activity_reading"))
        for key in self.facet_texts:
            if key == "rules":
                self._show_rules_document(self.activity_selector.document(facets_html.get(key, "")))
            elif key != "todo" or not render_todo:
                self._show_facet(key, facets_html.get(key, ""))
        if notice and not render_scenarios:
            self._show_todo_document(canonical=projection.html or None)
        elif projection is not None and not render_todo and self._local_consignes_current(projection.capture):
            self._show_facet("todo", projection.html)
        if bgs_stale:
            self._refresh_local_consignes(self._independent_strategy_view())
        self._render_scenarios(rare_receipt=(selected, evaluation_at))
        self._render_local_basket()
        self._sync_scenario_bar()
        if self.facet() == "powerplay":
            self._show_powerplay()  # la facette à l'écran d'abord : sa fiche Stratégie passe devant « Ton bilan ici »
        elif self.facet() == "ground":
            self._show_ground()
        elif self.facet() == "markets":
            self._show_markets()
        elif self.facet() == "measures":
            self._show_combat()
        if not cached:
            self.refresh_here()
        else:
            self._restore_cached_recap()
        self._sync_busy()
        self.refresh_observed_banner()
        if self._guide_without_history and self.facet() == "todo" and self.guide_address is not None:
            self._schedule_activity_history()
            self._trace_content()
            return
        if not cached and self.facet() == "todo" and self.guide_address is not None:
            market_capture = (
                self._visible_data_admission(),
                self._document_navigation,
                self._cache_context_generation,
                self._cache_active_key,
                self._physical_target()[0],
            )
            if market_capture != self._markets_preload_attempted:
                self._markets_preload_arm = market_capture
                self.facet_texts["todo"].viewport().update()
        if (
            self.facet() == "todo"
            and self.guide_address is not None
            and not (cached and self._cached_powerplay_preload_ready())
        ):
            capture = (
                self._visible_data_admission(),
                self._document_navigation,
                self._cache_context_generation,
                self._cache_projection_key(),
                self._physical_target()[0],
            )
            if capture != self._powerplay_preload_attempted:
                self._powerplay_preload_arm = capture
                self.facet_texts["todo"].viewport().update()
                self.here_docs_holder.update()
        self._trace_content()

    def _schedule_activity_history(self) -> None:
        """Complete the selected guide after its local facts have reached the UI."""
        key = self._cache_active_key
        navigation = self._document_navigation
        generation = self._cache_context_generation

        def complete() -> None:
            if (
                self._guide_origin_stopping
                or self.main.quitting
                or not exposed(self.main.tabs, self)
                or self.facet() != "todo"
                or not self._guide_without_history
                or self._loading is not None
                or key is None
                or key != self._cache_projection_key()
                or navigation != self._document_navigation
                or generation != self._cache_context_generation
            ):
                return
            revision = self.main.sheet_cache.source_revision(key.address, "guide")
            if not self._guide_pending_for(key, revision) or self._guide_requested_without_history:
                self.refresh_guide()

        QTimer.singleShot(0, self, complete)

    def refresh_observed_banner(self) -> None:
        """Paint the received action after admission, without revisiting another owner's calculation."""
        capture = self._observed_admission
        if capture is None or self._loading is not None:
            return
        current_capture = (
            *self._visible_data_admission(),
            self._document_navigation,
            i18n.current(),
            terms.current(),
        )
        if capture != current_capture:
            return
        target = capture[0][0][4]
        address = target[0] if target is not None else None
        if address is None and not self.follow_current:
            return
        native_banner = self._banner
        received = self.engine.activity_snapshot()
        actions = observed_activity.matching_actions(received, address, allow_unlocated=self.follow_current)
        view = present.observed_banner(received, address, self.engine.clock(), allow_unlocated=self.follow_current)
        if (
            self.engine.activity_snapshot() is not received
            or self._banner is not native_banner
            or self._observed_admission != capture
            or (
                self._loading is not None
                or self._document_navigation != capture[2]
                or (i18n.current(), terms.current()) != capture[3:]
                or self._visible_data_admission() != capture[:2]
            )
        ):
            return
        if address is None and not actions:
            self._restore_unlocated_banner(native_banner)
            return
        self._observed_banner = view
        self.here_banner_frame.setVisible(True)
        self._restyle(
            self.here_banner_frame,
            self._banner_styles,
            "frame",
            theme.frame_style("hereVerdict", accent=theme.color(view["tone"]), hover=False),
        )
        self.verdict_word.setText(view["word"])
        self.verdict_word.setToolTip(view["limit"])
        self.verdict_phrase.setText(view["phrase"])
        self.verdict_phrase.setToolTip(view["phrase"] + "\n" + view["limit"])
        self.verdict_phrase.hide()
        self.observed_phrase.setText(view["phrase"])
        self.observed_phrase.setToolTip(view["phrase"] + "\n" + view["limit"])
        self.observed_phrase.show()
        self.verdict_yield.setText(view["limit"])
        self.verdict_yield.setToolTip(view["limit"])
        self.verdict_yield.setVisible(True)
        self._restyle(self.verdict_word, self._banner_styles, "word", f"color: {theme.color(view['tone'])};")
        hold = view["hold"]
        self.hold_text.hide()
        self.hold_text.setText(hold["text"] if hold is not None else "")
        self.hold_text.setToolTip(hold["tip"] if hold is not None else "")
        self.observed_hold.setVisible(hold is not None)
        self.observed_hold.setText(hold["text"] if hold is not None else "")
        self.observed_hold.setToolTip(hold["tip"] if hold is not None else "")
        self._toggle_banner_details(self.banner_details_toggle.isChecked())
        gauge = (
            hold is not None
            and hold["capacity"] is not None
            and 0 < hold["capacity"] <= 2**31 - 1
            and (hold["used"] is not None)
        )
        self.hold_gauge.setVisible(gauge)
        if gauge:
            self.hold_gauge.setRange(0, hold["capacity"])
            self.hold_gauge.setValue(hold["used"])
            self.hold_gauge.setToolTip(hold["tip"])
            fill = theme.color("danger" if hold["full"] else "accent")
            self._restyle(
                self.hold_gauge,
                self._banner_styles,
                "gauge",
                (
                    f"QProgressBar {{ border: 1px solid {theme.color('border')}; border-radius: 3px; }}"
                    f" QProgressBar::chunk {{ background: {fill}; }}"
                ),
            )

    def _restore_unlocated_banner(self, banner: dict[str, Any] | None) -> None:
        """Restore received orientation locally when no located target or action can be shown."""
        self._observed_banner = None
        self.observed_phrase.hide()
        self.observed_phrase.setText("")
        self.observed_hold.hide()
        self.observed_hold.setText("")
        self.verdict_phrase.show()
        self.here_banner_frame.setVisible(banner is not None)
        self.banner_details_toggle.setVisible(bool(banner and banner.get("observed")))
        self.banner_details.setVisible(
            not banner or not banner.get("observed") or self.banner_details_toggle.isChecked()
        )
        native = banner or {}
        ink = theme.color(str(native.get("tone") or "muted"))
        self._restyle(
            self.here_banner_frame,
            self._banner_styles,
            "frame",
            theme.frame_style("hereVerdict", accent=ink, hover=False),
        )
        self.verdict_word.setText(str(native.get("word") or ""))
        self.verdict_word.setToolTip(str(native.get("help") or ""))
        self._restyle(self.verdict_word, self._banner_styles, "word", f"color: {ink};")
        self.verdict_phrase.setText(str(native.get("phrase") or ""))
        self.verdict_phrase.setToolTip(
            "\n\n".join(str(native[key]) for key in ("text", "detail", "past") if native.get(key))
        )
        self.verdict_yield.setText(str(native.get("yield_text") or ""))
        self.verdict_yield.setToolTip(str(native.get("yield_tip") or ""))
        self.verdict_yield.setVisible(bool(native.get("yield_text")))
        hold = native.get("hold")
        self.hold_text.setVisible(hold is not None)
        self.hold_text.setText(str((hold or {}).get("text") or ""))
        self.hold_text.setToolTip(str((hold or {}).get("tip") or ""))
        gauge = hold is not None and bool(hold.get("capacity")) and hold.get("used") is not None
        self.hold_gauge.setVisible(gauge)
        if gauge:
            self.hold_gauge.setRange(0, int(hold["capacity"]))
            self.hold_gauge.setValue(min(int(hold["used"]), int(hold["capacity"])))
            self.hold_gauge.setToolTip(str(hold.get("tip") or ""))

    def _scenario_live_context(self) -> tuple[Any, ...] | None:
        """Read only the volatile snapshot used to correlate local hypotheses."""
        from emerit.app.local_activities import context_stamp

        moment = self.engine.clock()
        state = self.engine.live.snapshot(moment)
        if hasattr(self.engine, "estimate_ship_stamp"):
            state["estimate_ship_stamp"] = self.engine.estimate_ship_stamp
        address = state.get("system_address") if self.follow_current else (self.followed or (None,))[0]
        if address is None or address != self.guide_address or self._loading is not None:
            return None
        return (address, self.engine.power, context_stamp(state, self.engine.power))

    def _remote_quote_guard_input(self) -> dict[str, Any] | None:
        """Capture exact dated quote identities in RAM for the next guide read."""
        reading = getattr(self, "_remote_rare", None)
        if reading is None:
            return None
        packet = reading[1]
        best = packet.get("best") or {}
        purchase = best.get("purchase") or packet.get("purchase") or {}
        buy = purchase.get("quote")
        sale = (best.get("offer") or {}).get("quote")
        powerplay = (best.get("offer") or {}).get("powerplay_guard")
        projected_sale = (best.get("forecast") or {}).get("sale_quote") or {}
        target = (best.get("offer") or {}).get("port") or {}
        ship_key = packet.get("ship_key")
        if not isinstance(buy, Mapping):
            return None
        result = {
            "purchase": deepcopy(buy),
            "sale": deepcopy(sale) if isinstance(sale, Mapping) else None,
            "powerplay": deepcopy(powerplay) if isinstance(powerplay, Mapping) else None,
        }
        if "commodity_identity" in purchase:
            result["rarity"] = {
                "commodity": buy.get("commodity"),
                "identity": deepcopy(purchase["commodity_identity"]),
                "window_id": purchase.get("identity_window"),
                "source_at": packet.get("source_at"),
            }
        if isinstance(projected_sale, Mapping) and projected_sale.get("source") == "native_personal_sale":
            result["personal_generation"] = self.engine.rare_circuit_context_stamp
            result["personal_owner"] = deepcopy(reading[0])
            result["personal_nonce"] = self._personal_remote_nonce
            result["personal_sale"] = {
                "quote": deepcopy(projected_sale),
                "scope": ship_key[1] if isinstance(ship_key, (tuple, list)) and len(ship_key) == 4 else None,
                "system_address": target.get("system_address") if isinstance(target, Mapping) else None,
                "proof": deepcopy(best.get("personal_sale_proof")),
                "receipt": deepcopy(packet.get("personal_receipt")),
                "current_personal": deepcopy(getattr(self.engine, "rare_personal_receipt_state", None)),
            }
        return result

    def receive_remote_rare(
        self, packet: Mapping[str, Any] | None, address: int, context_stamp: tuple[Any, ...]
    ) -> None:
        """Receive a dated remote proposal only from the admitted rare worker."""
        previous = getattr(self, "_remote_rare", None)
        previous_error = getattr(self, "_remote_rare_error", None)
        if packet is None:
            self._remote_rare = None
            self._remote_rare_error = None
            self._remote_verification = None
        else:
            mode = self.engine.rare_plan_source
            navigation = (self._document_navigation, self.rare_circuit._navigation())
            key = rare_circuit_qt.remote_context_key(
                address, navigation, context_stamp, mode, getattr(self.main, "_market_selection_stamp", None)
            )
            if key is None or address != self.guide_address or context_stamp != self.engine.rare_circuit_context_stamp:
                return
            reading = (key, deepcopy(packet))
            if previous != reading and self._rare_activity_display_state is None:
                self._rare_activity_display = None
            self._remote_rare = reading
            self._remote_rare_error = None
        if (
            previous != self._remote_rare or previous_error != self._remote_rare_error
        ) and self._scenario_synthesis is not None:
            fleet = getattr(self, "_fleet_snapshot", None) or {}
            selected = fleet.get("selected") or {}
            at = packet.get("source_at") if packet is not None else None
            receipt = (selected, at) if selected.get("status") == "received" and at is not None else None
            self._render_scenarios(rare_receipt=receipt)
            if self._rare_activity_display_state is not None:
                self._sync_scenario_bar()

    def remote_rare_failed(self, reason: str, address: int, context_stamp: tuple[Any, ...]) -> None:
        """Retain a compatible dated reading and expose a bounded worker failure."""
        if reason not in {
            "remote_deadline",
            "remote_read_failed",
            "remote_ship_unavailable",
            "remote_unavailable",
            "remote_quote_changed",
        }:
            return
        navigation = (self._document_navigation, self.rare_circuit._navigation())
        key = rare_circuit_qt.remote_context_key(
            address,
            navigation,
            context_stamp,
            self.engine.rare_plan_source,
            getattr(self.main, "_market_selection_stamp", None),
        )
        if key is None or address != self.guide_address or context_stamp != self.engine.rare_circuit_context_stamp:
            return
        if reason == "remote_quote_changed" and getattr(self, "_rare_activity_display_remote", False):
            self._rare_activity_display = None
            self._rare_activity_display_remote = False
        self._remote_rare_error = (key, reason)
        if self._scenario_synthesis is not None:
            self._render_scenarios()
        if reason == "remote_quote_changed":
            self.scenario_bar.buttons["sell_rare_goods"].setEnabled(False)

    def _remote_quote_revoked(self) -> bool:
        error = getattr(self, "_remote_rare_error", None)
        controller = getattr(self, "rare_circuit", None)
        return bool(
            error is not None
            and error[1] == "remote_quote_changed"
            and error[0] == getattr(controller, "_remote_identity", None)
        )

    def _set_personal_remote_verification(self, key: tuple[Any, ...], guard: Mapping[str, Any]) -> None:
        """Keep a personal proof failure separate from EDDN's verification state."""
        reading = getattr(self, "_remote_rare", None)
        if reading is None or reading[0] != key or guard != self._remote_quote_guard_input():
            return
        self._personal_remote_verification = (key, deepcopy(guard))
        if self._scenario_synthesis is not None:
            self._show_todo_document()
        self.scenario_bar.buttons["sell_rare_goods"].setEnabled(False)
        self.rare_circuit._update_retry_button()

    def _personal_remote_waiting(self) -> bool:
        verification = getattr(self, "_personal_remote_verification", None)
        reading = getattr(self, "_remote_rare", None)
        return bool(verification is not None and reading is not None and verification[0] == reading[0])

    def confirm_personal_remote_reading(self, key: tuple[Any, ...], *, fresh: bool = True) -> None:
        """Fence old callbacks when a new remote worker is admitted."""
        reading = getattr(self, "_remote_rare", None)
        if reading is None or reading[0] != key:
            return
        if fresh:
            self._personal_remote_nonce += 1
        if self._personal_remote_waiting():
            self._personal_remote_verification = None
            if self._scenario_synthesis is not None:
                self._show_todo_document()
            self.rare_circuit._update_retry_button()

    def set_remote_verification(self, key: tuple[Any, ...], state: str | None) -> None:
        """Qualify only the current remote reading while its inputs are fenced."""
        reading = getattr(self, "_remote_rare", None)
        if state not in (None, "pending", "failed") or reading is None or reading[0] != key:
            return
        value = (key, state) if state is not None else None
        if value == self._remote_verification:
            return
        self._remote_verification = value
        if self._scenario_synthesis is not None:
            self._show_todo_document()
        self.scenario_bar.receive(
            self._local_activity_evaluations,
            visible=self.facet() == "todo",
            loading=self._scenario_live_context() != self._scenario_memory.context or self._activity_scenario_waiting(),
        )
        if (
            self._rare_activity_display_state is not None
            or self._remote_verification is not None
            or self._personal_remote_waiting()
        ):
            self.scenario_bar.buttons["sell_rare_goods"].setEnabled(False)

    def _rare_activity_index(self) -> int:
        return next(
            (
                index
                for index, item in enumerate(self._local_activity_evaluations)
                if item["activity_key"] == "sell_rare_goods"
            ),
            -1,
        )

    def _rare_activity_owner(self) -> tuple[tuple[Any, ...], int] | None:
        target = self._guide_target()
        if self._loading is not None or target is None or target[0] != self.guide_address:
            return None
        fleet_context = getattr(self.engine, "advice_fleet_context_stamp", None)
        if fleet_context is None or self.main._market_strict_verification_required:
            return None
        selection, database_generation, rules_identity = fleet_context
        return (
            (
                target[0],
                self._document_navigation,
                self.engine.power,
                database_generation,
                rules_identity,
                self._market_selection_stamp,
                getattr(self.main, "_market_selection_stamp", None),
                i18n.current(),
                terms.current(),
                selection[:2],
            ),
            selection[2],
        )

    def _current_rare_activity_display(self) -> _RareActivityDisplay | None:
        retained = self._rare_activity_display
        if retained is None:
            return None
        if getattr(getattr(self, "engine", None), "rare_plan_source", "session") == "role":
            owner = self._role_rare_activity_owner()
            return retained if owner is not None and retained.role_owner == owner else None
        if retained.role_owner is not None:
            return None
        owner = self._rare_activity_owner()
        if owner is None or owner[0] != retained.owner:
            return None
        if retained.active:
            ship = self.engine.live.rare_activity_ship()
            if ship is None or ship[:3] != (*retained.ship_key[1:3], retained.travel_signature):
                return None
        elif owner[1] != retained.fleet_revision:
            # The live ship cannot qualify a newly observed configuration of a stored ship.
            return None
        return retained

    def _role_rare_activity_owner(self) -> tuple[Any, ...] | None:
        """Bind a future role reading without attributing it to the session fleet."""
        if getattr(getattr(self, "engine", None), "rare_plan_source", "session") != "role":
            return None
        remote = getattr(self, "_remote_rare", None)
        target = self._guide_target()
        if (
            self._loading is not None
            or target is None
            or target[0] != self.guide_address
            or self.main._market_strict_verification_required
            or not isinstance(remote, tuple)
            or len(remote) != 2
            or not isinstance(remote[1], Mapping)
        ):
            return None
        stamp = self.engine.rare_circuit_context_stamp
        semantic = self.engine.rare_circuit_semantic_key
        if not isinstance(stamp, tuple) or len(stamp) != 11:
            return None
        identity = remote[1].get("role_identity")
        if (
            remote[1].get("source_kind") != "role"
            or remote[1].get("ship_key") is not None
            or not isinstance(identity, tuple)
            or not identity
        ):
            return None
        revisions = stamp[8]
        if not isinstance(revisions, tuple) or len(revisions) != 2 or revisions[0] != revisions[1]:
            return None
        if semantic is None:
            if getattr(self.engine, "rare_eddn_state", None) not in {"pending", "error"}:
                return None
        elif not isinstance(semantic, tuple) or len(semantic) < 2 or semantic[:2] != ("role", identity):
            return None
        navigation = (self._document_navigation, self.rare_circuit._navigation())
        key = rare_circuit_qt.remote_context_key(
            self.guide_address,
            navigation,
            stamp,
            "role",
            getattr(self.main, "_market_selection_stamp", None),
        )
        if key is None or remote[0] != key or stamp != self.engine.rare_circuit_context_stamp:
            return None
        return key, identity, self._market_selection_stamp, i18n.current(), terms.current()

    def _remember_role_rare_activity_display(self, evaluation: Mapping[str, Any]) -> None:
        """Retain only an admitted positive role result for its exact role owner."""
        owner = self._role_rare_activity_owner()
        if owner is None:
            return
        remote = self._remote_rare[1]
        if not present.valid_snapshot_time(remote.get("source_at")):
            return
        if not (
            activity_scenario_present.admitted_remote(evaluation) is not None
            or activity_scenario_present.admitted_remote_first(evaluation) is not None
            or activity_scenario_present.admitted_remote_unestimated(evaluation) is not None
        ):
            return
        display = present.rare_activity_display(self._documents["synthesis"], self._rare_activity_index())
        if display is not None:
            self._rare_activity_display = _RareActivityDisplay(
                (), None, None, False, 0, remote["source_at"], *display, None, role_owner=owner
            )
            self._rare_activity_display_remote = True

    def _activity_table_context(self) -> tuple[tuple[Any, ...], tuple[Any, ...]] | None:
        ship = self.engine.live.rare_activity_ship()
        if ship is None or ship[3] is None:
            return None
        state = self.engine.live.snapshot(self.engine.clock())
        facts = (
            ship,
            state.get("system_address"),
            state.get("powerplay_state"),
            state.get("controlling_power"),
            state.get("hold_known"),
            state.get("cargo_count"),
            tuple(sorted((state.get("hold") or {}).items())),
            self.engine.settings.required_pad,
        )
        return facts, self.engine.role_context_stamp()

    def _retire_changed_activity_table(self, retained: _RareActivityDisplay) -> bool:
        if retained.table_context is None:
            return False
        before, role = retained.table_context
        current = self._activity_table_context()
        if current is not None and current[0] == before and (current[1] == role or current[1][0] == "pending"):
            return False
        self._rare_activity_display = replace(retained, table_context=None)
        return True

    def _remember_rare_activity_display(
        self, selected: Mapping[str, Any], at: Any, *, whole_table: bool, evaluation: Mapping[str, Any] | None = None
    ) -> None:
        index = self._rare_activity_index()
        owner = self._rare_activity_owner()
        if index < 0 or owner is None or selected.get("status") != "received" or not present.valid_snapshot_time(at):
            return
        evaluation = evaluation if evaluation is not None else self._local_activity_evaluations[index]
        automatic = evaluation.get("automatic") or {}
        forecast, conditions = automatic.get("forecast") or {}, evaluation.get("conditions") or {}
        remote = activity_scenario_present.admitted_remote(evaluation)
        remote_reading = (
            remote is not None
            or activity_scenario_present.admitted_remote_first(evaluation) is not None
            or activity_scenario_present.admitted_remote_unestimated(evaluation) is not None
        )
        if remote is not None:
            forecast = remote.get("forecast") or {}
        key, signature = selected.get("selection_key"), selected.get("travel_signature")
        if (
            type(key) is not tuple
            or len(key) != 4
            or not signature
            or (not remote_reading and forecast.get("status") != "conditional")
            or (not remote_reading and forecast.get("duration_seconds") is None)
            or (not remote_reading and conditions.get("rare_eligibility") != "eligible")
            or (not remote_reading and conditions.get("status") == "blocked")
        ):
            return
        display = present.rare_activity_display(self._documents["synthesis"], index)
        if display is not None:
            active = selected.get("is_current") is True
            table_context = self._activity_table_context() if whole_table and active else None
            if table_context is not None:
                ship = (*key[1:3], signature, selected.get("configuration_signature"))
                if table_context[0][0] != ship or table_context[1][0] != "received":
                    table_context = None
            self._rare_activity_display = _RareActivityDisplay(
                owner[0], key, signature, active, owner[1], at, *display, table_context
            )
            self._rare_activity_display_remote = remote_reading

    def _show_failed_rare_refresh(self, *, clear_cards: bool = False) -> bool:
        if self._current_rare_activity_display() is None:
            return False
        if clear_cards:
            cards, projection = self._documents.get("cards"), self._local_consignes_projection
            empty_cards = cards is not None and all(section.key == "card:none" for section in cards.sections)
            if not empty_cards and (projection is None or not self._local_consignes_current(projection.capture)):
                self._documents["cards"] = None
        SystemSheet._retire_guide_commands(self)
        self._rare_activity_display_state = "failed"
        self._render_scenarios(stale=True)
        self._sync_scenario_bar()
        return True

    def _sync_scenario_bar(self) -> None:
        if self.main._market_strict_verification_required or self._history_guide_preview is not None:
            self.scenario_bar.hide()
            self.rare_circuit.panel.hide()
            return
        self.rare_circuit.sync()
        self.sync_advice_fleet()
        self.scenario_bar.receive(
            self._local_activity_evaluations,
            visible=self.facet() == "todo",
            loading=self._scenario_live_context() != self._scenario_memory.context or self._activity_scenario_waiting(),
        )
        if (
            self._rare_activity_display_state is not None
            or getattr(self, "_remote_verification", None) is not None
            or self._personal_remote_waiting()
            or self._remote_quote_revoked()
        ):
            self.scenario_bar.buttons["sell_rare_goods"].setEnabled(False)

    def _activity_scenario_waiting(self, family: str | None = None) -> bool:
        retained = self._rare_activity_display
        return (
            self._rare_activity_display_state is not None
            or getattr(self, "_remote_verification", None) is not None
            or self._personal_remote_waiting()
            or self._remote_quote_revoked()
        ) and (family == "sell_rare_goods" or (retained is not None and retained.table_context is not None))

    def _invalidate_changed_scenarios(self) -> None:
        """Discard a projection on context change without re-reading a database."""
        current = self._scenario_live_context()
        retained = self._current_rare_activity_display()
        owner_changed = self._rare_activity_display is not None and retained is None
        table_changed = retained is not None and self._retire_changed_activity_table(retained)
        if owner_changed:
            self._rare_activity_display = None
            self._rare_activity_display_state = None
        context_changed = self._scenario_memory.context is not None and current != self._scenario_memory.context
        if owner_changed or table_changed or context_changed:
            self._scenario_memory.invalidate(None)
            if self._rare_activity_display is not None:
                self._rare_activity_display_state = self._rare_activity_display_state or "pending"
            self._render_scenarios(stale=True)
            self._sync_scenario_bar()

    def _render_scenarios(
        self, *, stale: bool = False, rare_receipt: tuple[Mapping[str, Any], Any] | None = None
    ) -> None:
        """Replace only the local activity projection in the received document."""
        if self.main._market_strict_verification_required:
            self._local_basket_bar.hide()
            self.scenario_bar.hide()
            return
        from copy import deepcopy

        from emerit.app.local_activities import historical_references

        if self._scenario_synthesis is None or not self._local_activity_evaluations:
            render_basket = getattr(self, "_render_local_basket", None)
            if callable(render_basket):
                render_basket()
            return
        stale = (
            stale
            or self._scenario_memory.context is None
            or self._scenario_live_context() != self._scenario_memory.context
        )
        if stale:
            if self._current_rare_activity_display() is not None and self._rare_activity_display_state is None:
                self._rare_activity_display_state = "pending"
            self._scenario_memory.invalidate(None)
        evaluations = self._scenario_memory.overlay(self._local_activity_evaluations)
        if getattr(getattr(self, "engine", None), "rare_plan_source", "session") == "role":
            # Session measurements do not belong to a declared future role.
            for evaluation in evaluations:
                automatic = evaluation.get("automatic")
                if evaluation.get("activity_key") == "sell_rare_goods" and isinstance(automatic, Mapping):
                    automatic = dict(automatic)
                    for field in ("forecast", "plan", "personal_reference", "reward_reference", "effort_reference"):
                        automatic.pop(field, None)
                    automatic["merits_per_hour"] = None
                    semantic = self.engine.rare_circuit_semantic_key
                    if isinstance(semantic, tuple) and len(semantic) > 1 and semantic[0] == "role":
                        automatic["role_identity"] = semantic[1]
                    evaluation["automatic"] = automatic
                    break
        local = self._local_activity_data
        remote = getattr(self, "_remote_rare", None)
        if not stale and remote is not None:
            navigation = (self._document_navigation, self.rare_circuit._navigation())
            key = rare_circuit_qt.remote_context_key(
                self.guide_address,
                navigation,
                self.engine.rare_circuit_context_stamp,
                self.engine.rare_plan_source,
                getattr(self.main, "_market_selection_stamp", None),
            )
            if key == remote[0]:
                for evaluation in evaluations:
                    if evaluation.get("activity_key") == "sell_rare_goods" and evaluation.get("automatic") is not None:
                        evaluation["automatic"] = {**evaluation["automatic"], "remote": deepcopy(remote[1])}
                        break
            else:
                self._remote_rare = None
        error = getattr(self, "_remote_rare_error", None)
        if not stale and error is not None:
            navigation = (self._document_navigation, self.rare_circuit._navigation())
            key = rare_circuit_qt.remote_context_key(
                self.guide_address,
                navigation,
                self.engine.rare_circuit_context_stamp,
                self.engine.rare_plan_source,
                getattr(self.main, "_market_selection_stamp", None),
            )
            if key == error[0]:
                for evaluation in evaluations:
                    if evaluation.get("activity_key") == "sell_rare_goods" and evaluation.get("automatic") is not None:
                        evaluation["automatic"] = {**evaluation["automatic"], "remote_error": error[1]}
                        break
            else:
                self._remote_rare_error = None
        if stale:
            local = historical_references(local, reason="scenario_context_changed")
            for item in evaluations:
                item["conditions"] = deepcopy(item["conditions"])
                item["conditions"]["status"] = "verify"
                item["conditions"]["reason_codes"] = ["scenario_context_changed"]
                if item.get("automatic") is not None:
                    item["automatic"] = {
                        **item["automatic"],
                        "stale": True,
                        "merits_per_hour": None,
                        "plan": None,
                        "forecast": None,
                    }
                    item["automatic"].pop("reward_reference", None)
                    item["automatic"].pop("effort_reference", None)
        passive = next(
            (
                item
                for item in evaluations
                if activity_scenario_present.admitted_remote_empty(item)
                or activity_scenario_present.admitted_remote_purchase(item) is not None
            ),
            None,
        )
        self._remote_empty_visible = (remote[0], remote[1].get("source_at")) if passive is not None and remote else None
        key = getattr(self, "_cache_active_key", None)
        options = {"lang": i18n.lang(key.language), "terms_code": key.terms_language} if key is not None else {}
        if links := getattr(self, "_activity_rule_links", None):
            options["activity_rule_anchors"] = links.anchors
        activity = present.activities_section(
            self._guide_candidate,
            candidate_engine.exclusion_reason(self._guide_candidate),
            local=local,
            evaluations=evaluations,
            observed=True,
            **options,
        )
        preserve_rare_summary = any(
            activity_scenario_present.admitted_role_budget_refusal(item) is not None for item in evaluations
        )
        local_detail = (
            {
                section.key: section
                for section in local_activity_present.details(
                    local,
                    **({"evaluations": evaluations} if preserve_rare_summary else {}),
                    **({"lang": i18n.lang(key.language), "terms_code": key.terms_language} if key is not None else {}),
                )
            }
            if stale or preserve_rare_summary
            else {}
        )
        sections = [
            activity if old.key == "activities" else local_detail.get(old.key, old)
            for old in self._scenario_synthesis.sections
            if old.key != activity_scenario_present.DETAIL_KEY
        ]
        sections.extend(
            activity_scenario_present.details(
                evaluations,
                **({"lang": i18n.lang(key.language), "terms_code": key.terms_language} if key is not None else {}),
            )
        )
        self._documents["synthesis"] = present.qualify_local_advice_verdict(
            replace(self._scenario_synthesis, sections=sections),
            evaluations,
            **({"lang": i18n.lang(key.language)} if key is not None else {}),
        )
        if not stale and getattr(getattr(self, "engine", None), "rare_plan_source", "session") == "role":
            index = self._rare_activity_index()
            if index >= 0 and not evaluations[index].get("scenario"):
                self._remember_role_rare_activity_display(evaluations[index])
        elif rare_receipt is not None and not stale:
            index = self._rare_activity_index()
            if index >= 0 and not evaluations[index].get("scenario"):
                self._remember_rare_activity_display(
                    *rare_receipt,
                    whole_table=not any(item.get("scenario") for item in evaluations),
                    evaluation=evaluations[index],
                )
        SystemSheet._show_todo_document(self, lang=i18n.lang(key.language) if key is not None else None)
        render_basket = getattr(self, "_render_local_basket", None)
        if callable(render_basket):
            render_basket()

    def _open_scenario(self, family: str) -> None:
        """Open a three-field native entry tied to this admitted place and ship."""
        if self._history_guide_preview is not None:
            return
        self._invalidate_changed_scenarios()
        if self._activity_scenario_waiting(family):
            return
        context = self._scenario_live_context()
        if context is None or context != self._scenario_memory.context:
            self._sync_scenario_bar()
            return
        evaluations = self._scenario_memory.overlay(self._local_activity_evaluations)
        evaluation = next((item for item in evaluations if item["activity_key"] == family), None)
        if evaluation is None:
            return
        navigation = self._document_navigation

        def admit(result: dict[str, Any]) -> bool:
            received = next((item for item in self._local_activity_evaluations if item["activity_key"] == family), None)
            if (
                navigation != self._document_navigation
                or self._activity_scenario_waiting(family)
                or self._scenario_live_context() != context
                or received is None
                or received.get("conditions") != result.get("evaluation_identity")
            ):
                self._scenario_memory.invalidate(None)
                self._render_scenarios(stale=True)
                self._sync_scenario_bar()
                return False
            if not self._scenario_memory.admit(result):
                return False
            retained = self._rare_activity_display
            if retained is not None:
                self._rare_activity_display = (
                    None if family == "sell_rare_goods" else replace(retained, table_context=None)
                )
            self._render_scenarios()
            return True

        dialog = activity_scenarios_qt.ScenarioDialog(
            evaluation,
            system_name=self.guide_system_name or str(self.guide_address),
            entered_at=self.engine.clock().isoformat(),
            admit=admit,
            parent=self,
        )
        self._scenario_dialog = dialog
        button = self.scenario_bar.buttons[family]
        dialog.finished.connect(
            lambda _code: (
                button.setFocus(Qt.FocusReason.OtherFocusReason)
                if button.isVisible() and button.isEnabled()
                else self.facet_bar.setFocus(Qt.FocusReason.OtherFocusReason)
            )
        )
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()

    # --- écran Ici : en-tête, bandeau, relevés -----------------------------------------------------------------

    @staticmethod
    def _restyle(widget: QWidget, styles: dict[str, str], key: str, style: str) -> None:
        """Pose une feuille de style seulement quand elle change : l'écran se rafraîchit toutes les cinq secondes."""
        if styles.get(key) != style:
            styles[key] = style
            widget.setStyleSheet(style)

    def _apply_header(self, header: dict[str, Any], default_target: str) -> None:
        """Zone A : le nom, la pastille de statut (couleur de sa clé), la ligne en clair, la sorte de cible."""
        self.here_name.setText(str(header["name"]))
        chip = str(header.get("chip") or "")
        self.here_status.setText(chip)
        self.here_status.setVisible(bool(chip))
        self.here_status.setToolTip(str(header.get("chip_tip") or ""))
        ink = theme.status(header["status"]) if header.get("status") else theme.color("muted")
        style = theme.chip_style(ink)
        if style != self._here_status_style:
            self._here_status_style = style
            self.here_status.setStyleSheet(style)
        self.here_line.setText(str(header.get("line") or ""))
        self.here_line.setToolTip(str(header.get("line_tip") or ""))
        self._here_target_kind = header.get("target")
        self._here_default_target = default_target
        self._show_here_target()
        evaluated = self.guide_address is not None
        self.here_target.setEnabled(evaluated)
        self.here_share.setEnabled(evaluated)
        self.here_copy.setEnabled(self._header_copy_identity is not None)

    def _show_here_target(self) -> None:
        """« ★ Cible d'escadron », « ☆ Cible perso », ou « Cibler » avec la sorte que le clic créera (décision 9)."""
        kind = self._here_target_kind
        if kind in TARGET_LABELS:
            self.here_target.setText(f"{TARGET_MARKS[kind]} {tr(TARGET_LABELS[kind])}")
            self.here_target.setToolTip(tr("Clic ou flèche : changer la sorte de cible, ou la retirer"))
        elif self._here_default_target == "squad":
            self.here_target.setText(tr("Cibler"))
            self.here_target.setToolTip(
                tr("Créer une cible d’escadron (★). La flèche permet de choisir une cible perso (☆).")
            )
        else:
            self.here_target.setText(tr("Cibler"))
            self.here_target.setToolTip(
                tr("Créer une cible perso (☆). La flèche permet de choisir une cible d’escadron (★).")
            )

    def on_here_target_clicked(self) -> None:
        """Le clic sur « Cible » : un système déjà ciblé ouvre le menu ; sinon la cible de la sorte par défaut."""
        if self.guide_address is None or self._physical_guide_failed:
            self.main.statusBar().showMessage(tr("aucun système évalué dans l'écran Ici"), 6000)
            return
        if self._here_target_kind:
            self.here_target_menu.popup(self.here_target.mapToGlobal(QPoint(0, self.here_target.height())))
            return
        # décision 9 : l'escadron se lit au moment du geste, les journaux l'écrivent sans prévenir la fenêtre
        self.target_here(present.default_target_kind(self.engine.squadron()))

    def target_here(self, kind: str | None) -> None:
        """Cible le système affiché (`kind` : « squad », « perso ») ou le retire des cibles (None)."""
        address, name = self.guide_address, self.guide_system_name
        if address is None or self._physical_guide_failed:
            self.main.statusBar().showMessage(tr("aucun système évalué dans l'écran Ici"), 6000)
            return
        try:
            _address, label = self.engine.target_system(name or str(address), kind, address=address)
        except Exception as exc:  # noqa: BLE001 - l'interface dit pourquoi
            self.main.statusBar().showMessage(tr("cible impossible : {0}").format(exc), 8000)
            return
        said = tr(TARGET_LABELS[kind]).lower() if kind else tr("retiré des cibles")
        self.main.statusBar().showMessage(tr("{0} : {1}").format(label, said), 6000)
        self._here_target_kind = kind
        self._show_here_target()
        self.main.strategy_page.mark_stale()

    def _fill_here_target_menu(self) -> None:
        """Le menu de « Cible » : les deux sortes, cochées selon la cible ; sans escadron, l'invitation (décision 9)."""
        self.here_target_menu.clear()
        tips = strategy_qt.squad_tips(self.engine.squadron())  # les mêmes que les trois menus de l'écran Stratégie
        strategy_qt.target_actions(self.here_target_menu, self._here_target_kind, self.target_here, tips)

    def _fill_here_share_menu(self) -> None:
        """Le menu de « Partager » : les cartes de ce système, calculées au premier clic puis gardées une minute."""
        if self._physical_guide_failed:
            self._populate_here_share_menu()
            return
        address = self.guide_address
        cached = self._here_share_cache
        fresh = (
            cached is not None and cached[0] == address and time.monotonic() - cached[2] <= strategy_qt.REFRESH_SECONDS
        )
        if address is not None and not fresh:
            self._here_share_cache = None
            name = self._view("here_share")
            self.main._request_view(name, lambda: self.engine.system_cards(address), self._apply_here_share)
        self._populate_here_share_menu()

    def _apply_here_share(self, data: Any) -> None:
        if isinstance(data, Exception):
            self._here_share_cache = (self.guide_address, {"error": str(data)}, time.monotonic())
        elif isinstance(data, dict):
            self._here_share_cache = (int(data["address"]), data, time.monotonic())
        else:  # système absent de la table des systèmes Powerplay : aucune carte
            self._here_share_cache = (self.guide_address, {}, time.monotonic())
        if self.here_share_menu.isVisible():
            self._populate_here_share_menu()

    def _populate_here_share_menu(self) -> None:
        menu = self.here_share_menu
        menu.clear()
        cached = self._here_share_cache
        if (
            self._physical_guide_failed
            or self.guide_address is None
            or cached is None
            or cached[0] != self.guide_address
        ):
            waiting = QAction(tr("calcul des cartes de ce système…"), menu)
            waiting.setEnabled(False)
            menu.addAction(waiting)
            return
        detail = cached[1]
        if detail.get("error"):
            failed = QAction(tr("partage impossible : {0}").format(detail["error"]), menu)
            failed.setEnabled(False)
            menu.addAction(failed)
            return
        for card in detail.get("cards") or []:
            label = share.kind_label(share.card_kind(card), i18n.interface())
            headline = say(card["headline"], i18n.interface(), terms.language())
            action = QAction(tr("{0} : {1}").format(label, headline), menu)
            address, navigation = self.guide_address, self._document_navigation
            action.triggered.connect(
                lambda _checked=False, c=card, d=detail, a=address, n=navigation: self._share_here_card(c, d, a, n)
            )
            menu.addAction(action)
        if not menu.actions():
            empty = QAction(tr("aucune carte à partager pour ce système"), menu)
            empty.setEnabled(False)
            menu.addAction(empty)

    def _share_here_card(self, card: Any, detail: Any, address: int | None, navigation: int) -> None:
        """Revalidate a retained menu action before handing it to the sharing owner."""
        if (
            self._physical_guide_failed
            or not self._cache_commands_current
            or address != self.guide_address
            or navigation != self._document_navigation
        ):
            return
        self.main.strategy_page.share_card(card, detail)

    def open_elsewhere(self) -> None:
        """« Voir {destination} » de « Mieux ailleurs » : la destination, dans l'écran Ici."""
        target = (self._banner or {}).get("elsewhere") or {}
        if target.get("address") is not None:
            self.main.open_system(int(target["address"]), target.get("name"), facet="mining")

    def _apply_banner(self, banner: dict[str, Any] | None, *, received: bool = False) -> None:
        """Zone B : le bandeau tel que `present.here_banner` l'a lu ; masqué sans système."""
        self._banner = banner
        self.observed_phrase.hide()
        self.observed_hold.hide()
        self.verdict_phrase.show()
        self.banner_details_toggle.setVisible(bool(banner and banner.get("observed")))
        self.banner_details.setVisible(
            not banner or not banner.get("observed") or self.banner_details_toggle.isChecked()
        )
        self._show_acquisition_advice((banner or {}).get("acquisition_advice"))
        self.here_banner_frame.setVisible(banner is not None)
        if banner is None:
            return
        styles = self._banner_styles
        ink = theme.color(str(banner.get("tone") or "muted"))
        self._restyle(
            self.here_banner_frame, styles, "frame", theme.frame_style("hereVerdict", accent=ink, hover=False)
        )
        self.verdict_word.setText(str(banner["word"]))
        self._restyle(self.verdict_word, styles, "word", f"color: {ink};")
        self.verdict_word.setToolTip(str(banner.get("help") or ""))
        self.verdict_phrase.setText(str(banner.get("phrase") or ""))
        # la ligne entière, d'où vient le chiffre d'une activité, puis le verdict sur l'anneau quand un autre l'emporte
        # (en direct : l'anneau où tu es ; sinon celui de ton dernier drop)
        parts = (str(banner.get("text") or ""), str(banner.get("detail") or ""), str(banner.get("past") or ""))
        self.verdict_phrase.setToolTip("\n\n".join(part for part in parts if part))
        self.verdict_yield.setText(str(banner.get("yield_text") or ""))
        self.verdict_yield.setToolTip(str(banner.get("yield_tip") or ""))
        self.verdict_yield.setVisible(bool(banner.get("yield_text")))
        sale = banner.get("sale")
        self.verdict_sale.setVisible(sale is not None)
        self.verdict_sale.setText(str((sale or {}).get("text") or ""))
        if sale is not None and banner.get("observed"):
            self.verdict_sale.setText(tr("Conseil de vente : {0}").format((sale or {}).get("text") or ""))
        self.verdict_sale.setToolTip(str((sale or {}).get("tip") or ""))
        hold = banner.get("hold")
        self.hold_text.setVisible(hold is not None)
        self.hold_text.setText(str((hold or {}).get("text") or ""))
        self.hold_text.setToolTip(str((hold or {}).get("tip") or ""))
        gauge = hold is not None and bool(hold.get("capacity")) and hold.get("used") is not None
        self.hold_gauge.setVisible(gauge)
        if hold is not None and gauge:
            capacity = int(hold["capacity"])
            self.hold_gauge.setRange(0, capacity)
            self.hold_gauge.setValue(min(int(hold["used"]), capacity))
            self.hold_gauge.setToolTip(str(hold.get("tip") or ""))
            fill = theme.color("danger" if hold.get("full") else "accent")
            self._restyle(
                self.hold_gauge,
                styles,
                "gauge",
                f"QProgressBar {{ border: 1px solid {theme.color('border')}; border-radius: 3px; }}"
                f" QProgressBar::chunk {{ background: {fill}; }}",
            )
        if received:
            line = banner.get("rigs")
            self.verdict_rigs.setVisible(line is not None)
            self.verdict_rigs_row.setVisible(line is not None)
            guide_qt.show_rigs_recovered_action(self.rigs_recovered, False)
            self._show_rigs_ground(banner.get("rigs_ground"))
            if line is not None:
                self.verdict_rigs.setText(str(line["text"]))
                self.verdict_rigs.setToolTip(str(line["tip"]))
                if not self._rigs_timer.isActive():
                    self._rigs_timer.start()
            else:
                self._rigs_timer.stop()
        else:
            self._show_rigs(banner.get("rigs"), access=banner.get("rigs_ground"), captured="rigs_ground" in banner)
        warning = str(banner.get("warning") or "")
        if warning and banner.get("observed"):
            warning = tr("Conseil de juridiction : {0}").format(warning)
        self.verdict_warning.setVisible(bool(warning))
        self.verdict_warning.setText(warning)
        self._restyle(self.verdict_warning, styles, "warning", f"color: {theme.color('warn')};")
        elsewhere = banner.get("elsewhere")
        for widget in (self.elsewhere_label, self.elsewhere_open):
            widget.setVisible(elsewhere is not None)
        # le bouton nomme la destination qu'il ouvre ; un nom long se coupe par « … », entier dans l'infobulle
        name = str((elsewhere or {}).get("name") or "?")
        short = self.elsewhere_open.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, ELSEWHERE_NAME_WIDTH)
        self.elsewhere_open.setText(tr("Voir {0}").format(short))
        self.elsewhere_open.setToolTip(
            tr(
                "Ouvre dans l'écran Ici la fiche de {0}, la première destination de ton classement (écran Destinations)"
            ).format(name)
        )
        self.elsewhere_label.setText(str((elsewhere or {}).get("text") or ""))
        self.elsewhere_label.setToolTip(str((elsewhere or {}).get("tip") or ""))
        strong = bool((elsewhere or {}).get("strong"))
        theme.set_font(self.elsewhere_label, "body", bold=strong)
        self._restyle(self.elsewhere_label, styles, "elsewhere", f"color: {theme.color('accent')};" if strong else "")

    def _acquisition_context(self) -> tuple[Any, ...]:
        """Capture existing profile and live identities without reading a database or changing the departure."""
        from emerit.app.local_activities import context_stamp

        engine = self.engine
        state = engine.live.snapshot(engine.clock())
        return (
            engine.power,
            frozenset(engine.activities),
            frozenset(engine.mining_methods),
            engine.reference_system,
            engine.settings.required_pad,
            engine.mining_capacity,
            context_stamp(state, engine.power),
        )

    def _acquisition_copy_current(self) -> bool:
        """Keep clipboard access tied to the visible guide's admitted identity and calculation context."""
        advice, received = self._acquisition_advice, self._acquisition_admission
        if advice is None or advice.copy_name is None or received is None or self._loading is not None:
            return False
        admitted_key, seq, context, market_stamp = received
        cache = getattr(self.main, "sheet_cache", None)
        return (
            advice.target_address == self.guide_address
            and (admitted_key, seq) == self._visible_data_admission()
            and self._cache_commands_current
            and (
                cache is None
                or self._cache_guide_source_revision == cache.source_revision(advice.target_address, "guide")
            )
            and self._acquisition_effective_key == (self._guide_key(), self._document_navigation)
            and (self._market_selection_stamp is None or market_stamp == self._market_selection_stamp)
            and context is not None
            and context == self._acquisition_context()
        )

    def _invalidate_acquisition_copy(self) -> None:
        """Keep dated advice readable while refusing its clipboard action after a context change."""
        self.acquisition_advice_copy.setEnabled(False)
        advice = self._acquisition_advice
        self.acquisition_advice_age.setVisible(advice is not None and advice.copy_name is not None)
        self.acquisition_advice_age.setText(present.acquisition_stale_text(advice) if advice is not None else "")

    def _show_acquisition_advice(self, advice: Any) -> None:
        """Reuse the same native controls and a captured name; no live action is inferred from this advice."""
        self._acquisition_advice = advice if isinstance(advice, present.AcquisitionMiningAdvice) else None
        if self._acquisition_advice is None:
            self._acquisition_admission = None
            self._acquisition_effective_key = None
            self.acquisition_advice_row.setVisible(False)
            self.acquisition_advice_age.setVisible(False)
            self.acquisition_advice_age.setText("")
            self.acquisition_advice_line.setText("")
            self.acquisition_advice_copy.setToolTip("")
            self.acquisition_advice_copy.setAccessibleName(tr(present.ACQUISITION_COPY))
            self.acquisition_advice_copy.setEnabled(False)
            return
        advice = self._acquisition_advice
        self.acquisition_advice_line.setText(sheet.acquisition_advice_text(advice))
        self.acquisition_advice_row.setVisible(True)
        self.acquisition_advice_copy.setText(tr(present.ACQUISITION_COPY))
        self.acquisition_advice_copy.setVisible(advice.copy_name is not None)
        tip = tr(present.ACQUISITION_COPY_TIP).format(advice.copy_name) if advice.copy_name is not None else ""
        self.acquisition_advice_copy.setToolTip(tip)
        self.acquisition_advice_copy.setAccessibleName(tip)
        current = self._acquisition_copy_current()
        self.acquisition_advice_copy.setEnabled(current)
        self.acquisition_advice_age.setStyleSheet(theme.muted_style())
        self.acquisition_advice_age.setVisible(not current and advice.copy_name is not None)
        self.acquisition_advice_age.setText(present.acquisition_stale_text(advice) if not current else "")

    def copy_acquisition_name(self) -> None:
        """Copy the exact displayed support, refusing stale captures without querying another owner."""
        if not self._acquisition_copy_current() or self.acquisition_advice_row.isHidden():
            self._invalidate_acquisition_copy()
            return
        advice = self._acquisition_advice
        if advice is not None and advice.copy_name is not None:
            self.main._copy_name(advice.copy_name)

    def _rig_range(self) -> Any:
        """La portée de tes foreuses dans le Rhino (`AppEngine.rig_range`, D229) ; None ailleurs, ou illisible."""
        try:
            if (
                self.guide_address is None
                or self.engine.live.snapshot(self.engine.clock()).get("system_address") != self.guide_address
            ):
                return None
            return self.engine.rig_range()
        except Exception:  # noqa: BLE001 - la portée n'est qu'une aide : le bandeau reste
            log.debug("portée des foreuses illisible", exc_info=True)
            return None

    def _rig_reading(
        self, address: int | None, name: str | None
    ) -> tuple[Any, present.GroundAccess | None, surface_guide.SurfaceStatus | None]:
        """Pair the range with a captured position, refusing a sortie that changed during the read."""
        try:
            snapshot = self.engine.live.snapshot(self.engine.clock())
            if address is None or snapshot.get("system_address") != address:
                return None, None, None
            sortie = self.engine.live.sortie()
            status = self.engine.surface_status()
            rigs = self.engine.rig_range(status=status) if status is not None else None
            access = present.rig_ground_access(snapshot, sortie, status, address, name, self.rules)
            after = self.engine.live.snapshot(self.engine.clock())
            if access is not None and after.get("system_address") != snapshot.get("system_address"):
                access = present.GroundAccess(None, tr("Au sol indisponible : système inconnu"))
            elif access is not None and self.engine.live.sortie() != sortie:
                access = present.GroundAccess(None, tr("Au sol indisponible : corps incertain"))
            return rigs, access, status
        except Exception:  # noqa: BLE001 - an unreadable optional range never breaks the sheet
            log.debug("rig consultation context unreadable", exc_info=True)
            return None, None, None

    def _failed_rig_reading(self, target: Any, navigation: int) -> dict[str, Any] | None:
        """Read optional physical facts on a worker after a refused calculation."""
        if target is None:
            return None
        generation, sortie = self._failed_rigs_seq, self.engine.live.sortie()
        rigs, access, status = self._rig_reading(*target)
        try:
            recovered = bool(status is not None and self.engine.rigs_recovered())
        except Exception:  # noqa: BLE001 - keep the calculation's original failure
            recovered = False
        heads: tuple[Any, ...] = ()
        if rigs is not None and status is not None and sortie is not None:
            scope = (target[0], status.body, sortie.get("launched_at"))
            with self.engine._rigs_lock:
                cached = self.engine._rigs
                if cached is not None and cached[0][:3] == scope:
                    observed = tuple(cached[2])
                    if tuple((head.latitude, head.longitude) for head, _last in observed) == rigs.positions:
                        heads = observed
        return {
            "target": target,
            "navigation": navigation,
            "generation": generation,
            "sortie": sortie,
            "rigs": rigs,
            "access": access,
            "status": status,
            "recovered": recovered,
            "heads": heads,
        }

    def _receive_failed_physical(self, payload: dict[str, Any]) -> None:
        """Expose physical navigation without granting any authority to the failed guide."""
        self._physical_guide_failed = True
        self.here_share_menu.close()
        self.here_target_menu.close()
        self._here_share_cache = None
        for button in (self.here_target, self.here_share):
            button.setEnabled(False)
        self.here_readings.setVisible(False)
        reading = payload.get("physical_rigs")
        if isinstance(reading, dict) and reading.get("generation") == self._failed_rigs_seq:
            self._failed_physical_rigs = reading
        self._render_failed_rigs()
        address, name = self._physical_target()
        navigation = (address, name) if address is not None else None
        previous = self._header_copy_identity
        if not name and address is not None and previous is not None and previous[0] == address:
            name = previous[1]
        if address is not None:
            preview = self._history_guide_preview
            cached_name = preview.system_name if preview is not None and preview.source.address == address else None
            self.here_name.setText(name or cached_name or str(address))
        self._header_copy_identity = (
            (address, name) if address is not None and isinstance(name, str) and name.strip() else None
        )
        self._header_copy_navigation = navigation
        self.here_copy.setEnabled(self._header_copy_identity is not None)
        if address is not None and self.powerplay_panel.bgs_goal_panel is not None:
            self.powerplay_panel.bgs_goal_panel.show_system(address, name or str(address), self._document_navigation)
        if exposed(self.main.tabs, self):
            if self.facet() == "markets":
                self._show_markets()
            elif self.facet() == "ground":
                self._show_ground()
            elif self.facet() == "powerplay":
                self._show_powerplay()

    def _request_failed_rigs(self) -> None:
        """Refresh a failed guide's optional facts on a committed ground event, never its timer."""
        if _defer_window_read(self, "failed_rigs"):
            return
        target, navigation = self._guide_target(), self._document_navigation
        self._failed_rigs_seq += 1
        seq = self._failed_rigs_seq

        def receive(reading: Any) -> None:
            if (
                not self._physical_guide_failed
                or target != self._guide_target()
                or navigation != self._document_navigation
                or seq != self._failed_rigs_seq
            ):
                return
            self._failed_physical_rigs = reading
            self._render_failed_rigs()

        self.main._request_view(
            self._view("physical_rigs"), lambda: self._failed_rig_reading(target, navigation), receive
        )

    def _render_failed_rigs(self) -> None:
        """Paint only a received, dated physical reading using RAM identity guards."""
        self._sync_failed_rig_watch()
        reading = self._failed_physical_rigs
        target = self._guide_target()
        current = self.engine.live.snapshot(self.engine.clock())
        if (
            not isinstance(reading, dict)
            or target is None
            or reading["target"] != target
            or reading["navigation"] != self._document_navigation
            or reading["generation"] != self._failed_rigs_seq
            or current.get("system_address") != target[0]
            or reading["sortie"] != self.engine.live.sortie()
        ):
            self._show_rigs(None, captured=True, recovered=False, physical_target=self._physical_target())
            return
        now = self.engine.clock()
        status = self._received_surface_position()
        prepared = reading["status"]
        stamp = surface_guide.moment(status.at) if status is not None else None
        prepared_stamp = surface_guide.moment(prepared.at) if prepared is not None else None
        heads = reading.get("heads") or ()
        admitted = (
            prepared is not None
            and surface_guide.located(status)
            and status.vehicle == "srv"
            and surface_guide.same_body(status.body, prepared.body)
            and surface_guide.position_system_address(status, current) == target[0]
            and stamp is not None
            and prepared_stamp is not None
            and prepared_stamp.tzinfo is not None
            and stamp >= prepared_stamp
            and (reading["rigs"] is None or bool(heads))
        )
        if not admitted:
            text = present.position_age_text(None)
            self._show_rigs(
                {"text": text, "tip": text, "tone": "muted"} if reading["rigs"] is not None else None,
                access=present.GroundAccess(None, tr("Au sol indisponible : corps incertain")),
                captured=True,
                recovered=False,
                physical_target=target,
            )
            return
        assert status is not None
        rigs = ground.rig_range(
            [head for head, _last in heads],
            status.latitude,
            status.longitude,
            status.radius,
            self.rules.rhino,
            [last for _head, last in heads],
        )
        self._show_rigs(
            present.rig_range_line(rigs, now, position_age=surface_guide.position_age(status, now)),
            access=present.rig_ground_access(current, reading["sortie"], status, *target, self.rules),
            captured=True,
            recovered=reading["recovered"],
            physical_target=target,
        )

    def _received_surface_position(self) -> surface_guide.SurfaceStatus | None:
        """Use native RAM receipts only; never poll the game's file from this timer."""
        watcher = getattr(self.engine, "_status_watcher", None)
        latest = getattr(watcher, "latest", None)
        trail = getattr(self.engine, "_trail", ())
        shown = getattr(getattr(self.main, "guide", None), "view", None)
        readings = ((3, latest), (2, trail[-1] if trail else None), (1, getattr(shown, "status", None)))
        dated = []
        for priority, status in readings:
            if not isinstance(status, surface_guide.SurfaceStatus):
                continue
            stamp = surface_guide.moment(status.at)
            if stamp is None or stamp.tzinfo is None:
                if priority == 3:
                    return None
                continue
            dated.append((stamp, priority, status))
        return max(dated, key=lambda item: (item[0], item[1]))[2] if dated else None

    def _sync_failed_rig_watch(self) -> None:
        """Let the existing guidance owner feed RAM positions only while this failed sheet needs them."""
        controller = getattr(self.main, "guide", None)
        if controller is None:
            return
        reading, target = self._failed_physical_rigs, self._guide_target()
        current = self.engine.live.snapshot(self.engine.clock())
        wanted = bool(
            self._physical_guide_failed
            and self.isVisible()
            and exposed(self.main.tabs, self)
            and isinstance(reading, dict)
            and reading.get("heads")
            and not reading.get("recovered")
            and target is not None
            and reading["target"] == target
            and reading["navigation"] == self._document_navigation
            and reading["generation"] == self._failed_rigs_seq
            and current.get("system_address") == target[0]
            and reading["sortie"] == self.engine.live.sortie()
        )
        controller.watch(self, wanted)

    def _show_rigs(
        self,
        line: dict[str, Any] | None,
        *,
        access: present.GroundAccess | None = None,
        captured: bool = False,
        recovered: bool | None = None,
        physical_target: tuple[int | None, str | None] | None = None,
    ) -> None:
        """La ligne de la portée des foreuses du bandeau (`present.rig_range_line`), et sa seconde : tant qu'elle se
        dit, elle suit ta position."""
        snapshot = self.engine.live.snapshot(self.engine.clock())
        if recovered is None:
            recovered = (
                line is None
                and self.guide_address is not None
                and snapshot.get("system_address") == self.guide_address
                and self.engine.rigs_recovered()
            )
        visible = line is not None or recovered
        self.verdict_rigs.setVisible(visible)
        self.verdict_rigs_row.setVisible(visible)
        guide_qt.show_rigs_recovered_action(self.rigs_recovered, recovered)
        if not visible:
            self._show_rigs_ground(None)
            self._rigs_timer.stop()
            return
        if not captured:
            access = present.rig_ground_access(
                snapshot,
                self.engine.live.sortie(),
                self.engine.surface_status(),
                self.guide_address,
                self.guide_system_name,
                self.engine.rules,
            )
        elif recovered and physical_target is None and access is not None and access.action is not None:
            current = present.rig_ground_access(
                snapshot,
                self.engine.live.sortie(),
                self.engine.surface_status(),
                self.guide_address,
                self.guide_system_name,
                self.engine.rules,
            )
            if current is None or current.action is None:
                access = current or present.GroundAccess(None, tr("Au sol indisponible : corps incertain"))
            elif (current.action.system_address, current.action.body_name) != (
                access.action.system_address,
                access.action.body_name,
            ):
                access = present.GroundAccess(None, tr("Au sol indisponible : corps incertain"))
        self._show_rigs_ground(access)
        if recovered:
            line = {"text": tr(guide_qt.RIGS_RECOVERED_STATUS), "tip": tr(guide_qt.RIGS_RECOVERED_TIP), "tone": "muted"}
        assert line is not None
        self.verdict_rigs.setText(str(line["text"]))
        self.verdict_rigs.setToolTip(str(line["tip"]))
        ink = theme.color(str(line["tone"]))
        weight = " font-weight: 600;" if line["tone"] != "muted" else ""
        self._restyle(self.verdict_rigs, self._banner_styles, "rigs", f"color: {ink};{weight}")
        if not self._rigs_timer.isActive():
            self._rigs_timer.start()

    def _show_rigs_ground(self, access: present.GroundAccess | None) -> None:
        """Keep the native consultation anchor stable across position timer updates."""
        label = self.rigs_ground_link
        action = access.action if access is not None else None
        self._rigs_ground_action = action
        description = action.describe() if action is not None else None
        if description is not None:
            text = rich(
                f'<a href="open_ground" style="color:{theme.color("accent")}; text-decoration:none">'
                f"{html.escape(description['text'])}</a>"
            )
            tip = str(description["tip"])
            if action.system_name:
                tip += " — " + action.system_name
            flags = Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
            focus = Qt.FocusPolicy.StrongFocus
        else:
            text = html.escape(access.reason) if access is not None else ""
            tip = ""
            flags = Qt.TextInteractionFlag.NoTextInteraction
            focus = Qt.FocusPolicy.NoFocus
        if label.text() != text:
            label.setText(text)
        if label.textInteractionFlags() != flags:
            label.setTextInteractionFlags(flags)
        if label.focusPolicy() != focus:
            label.setFocusPolicy(focus)
        label.setToolTip(tip)
        label.setAccessibleName(tip or (access.reason if access is not None else ""))
        label.setVisible(bool(text))
        banner_layout = self.here_banner_frame.layout()
        margins = banner_layout.contentsMargins()
        vertical = 2 if text else 6
        if margins.top() != vertical or margins.bottom() != vertical:
            banner_layout.setContentsMargins(margins.left(), vertical, margins.right(), vertical)
        self._restyle(label, self._banner_styles, "rigs_ground", theme.muted_style() if action is None else "")

    def _follow_rigs_ground(self, href: str) -> None:
        """Open the rendered identity, even when the live player position has since changed."""
        if href == "open_ground" and self._rigs_ground_action is not None:
            self._follow_task_link(self._rigs_ground_action.describe())

    def _refresh_rigs(self) -> None:
        """À la seconde, le bandeau montré : la portée relue sur ta dernière position (les foreuses de la sortie ne se
        relisent en base qu'au plus toutes les deux secondes)."""
        if not self.here_banner_frame.isVisible() or getattr(self.main, "_sheet_reads_suspended", False):
            return
        if self._physical_guide_failed:
            self._render_failed_rigs()
            return
        now = self.engine.clock()
        rigs, access, status = self._rig_reading(self.guide_address, self.guide_system_name)
        self._show_rigs(
            present.rig_range_line(
                rigs,
                now,
                position_age=surface_guide.position_age(status, now),
            ),
            access=access,
            captured=True,
        )

    def _apply_readings(self, readings: dict[str, Any] | None, address: int | None) -> None:
        """Zone D : le résumé, la couleur d'avertissement et l'ouverture d'office quand tu es dans un système à
        déstabiliser sans pénalités saisies (une fois par système : replier reste ton choix), le formulaire du site
        d'extraction ou la phrase qui dit pourquoi il n'y en a pas."""
        self.here_readings.setVisible(readings is not None)
        if readings is None:
            return
        self.readings_summary.setText(str(readings["summary"]))
        urgent = bool(readings["urgent"])
        # en couleur d'avertissement aussi quand ton relevé date d'un état quitté (« à refaire »), même de loin
        warned = urgent or bool(readings.get("penalties_stale"))
        self._set_readings_style(theme.color("warn") if warned else "")
        if address != self._readings_system:
            # autre système : la ligne se replie, sauf s'il y a à saisir ici
            self._readings_system = address
            self._readings_auto = address if urgent else None
            self.readings_toggle.setChecked(urgent)
        elif urgent and self._readings_auto != address:
            self._readings_auto = address
            self.readings_toggle.setChecked(True)
        offered = bool(readings["res_offered"])
        for widget in self.res_form_widgets:
            widget.setVisible(offered)
        self.res_absent_info.setVisible(not offered)
        if "res_label" in readings:
            res_label = readings["res_label"]
            assert isinstance(res_label, str)
        else:
            res_label = tr("Site d'extraction : {0}").format(readings["res_text"])
        self.res_absent_info.setText(res_label)

    @staticmethod
    def _penalty_box() -> QComboBox:
        box = QComboBox()
        box.addItem("?", None)
        for level in PENALTY_LEVELS:
            box.addItem(present.penalty_level(level), level)
        term_tips(box, "penalty_level")
        return box

    def _show_penalty_terms(self) -> None:
        """Les étiquettes « SSP, résistance du système » de l'écran Ici et leurs infobulles (définition, autre client),
        dans les termes affichés."""
        note = present.penalty_note()
        self.penalties_intro.setToolTip(note)
        for label, box, key, definition in (
            (self.ssp_label, self.ssp_box, "ssp", present.ssp_definition),
            (self.bfp_label, self.bfp_box, "bfp", present.bfp_definition),
        ):
            name = terms.term("penalty_name", key)
            label.setText(f"{terms.term('penalty_name', key, short=True)}, {name}")
            help_text = definition(self.rules) + "\n" + note
            tip = terms.tip("penalty_name", key)
            label.setToolTip(f"{tip}\n\n{help_text}" if tip else help_text)
            box.setToolTip(help_text)
        self.save_penalties_button.setToolTip(
            tr(
                "Mémorise les pénalités affichées en jeu pour ce système ({0} : {1}, {2} : {3}), qui ne pèsent qu'en"
                " {4}. Elles entrent dans le score et servent à apprendre leurs multiplicateurs sur tes ventes"
                " appariées."
            ).format(
                terms.term("penalty_name", "ssp", short=True),
                terms.term("penalty_name", "ssp"),
                terms.term("penalty_name", "bfp", short=True),
                terms.term("penalty_name", "bfp"),
                terms.term("effect", "undermining"),
            )
        )

    def save_penalties(self) -> None:
        if self.guide_address is None or self._physical_guide_failed:
            self.main.statusBar().showMessage(tr("aucun système évalué dans l'écran Ici"), 6000)
            return
        ssp = self.ssp_box.currentData()
        bfp = self.bfp_box.currentData()
        # les pénalités seules : la cible du jour a sa case, dans l'encadré des jours, qui s'applique au clic
        try:
            self.engine.set_system_penalties(self.guide_address, self.guide_system_name, ssp, bfp)
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("pénalités non enregistrées : {0}").format(exc), 8000)
            return
        nothing = ssp is None and bfp is None
        message = tr("pénalités effacées") if nothing else tr("pénalités mémorisées, recalcul demandé")
        self.main.statusBar().showMessage(message, 8000)
        self.refresh_guide()

    def forget_penalties(self) -> None:
        """Supprime le relevé ancien d'un système où les pénalités de déstabilisation sont sans objet (il a changé de
        main). Le ciblage du jour n'y est pas : un jour relevé, confirmé ou gardé contre les compteurs reste tel que tu
        l'as décidé, et se change dans l'encadré des jours."""
        if self.guide_address is None or self._physical_guide_failed:
            self.main.statusBar().showMessage(tr("aucun système évalué dans l'écran Ici"), 6000)
            return
        try:
            self.engine.set_system_penalties(self.guide_address, self.guide_system_name, None, None)
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("pénalités non enregistrées : {0}").format(exc), 8000)
            return
        self.main.statusBar().showMessage(tr("relevé de pénalités supprimé"), 8000)
        self.refresh_guide()

    def _refresh_res_materials(self) -> None:
        """Hotspots proposés pour la note : ce que l'anneau choisi a relevé, ou ce que sa classe admet."""
        wanted = self.res_material_box.currentData()
        candidate = getattr(self, "_guide_candidate", None)
        self.res_material_box.blockSignals(True)
        self.res_material_box.clear()
        for label, symbol in present.hotspot_choices(candidate, self.res_ring_box.currentData(), self.rules):
            self.res_material_box.addItem(label, symbol)
        index = self.res_material_box.findData(wanted) if wanted else -1
        self.res_material_box.setCurrentIndex(max(index, 0))
        self.res_material_box.blockSignals(False)
        self._sync_res_material_state()
        if wanted and index < 0:
            self._refresh_res_rings()  # ce hotspot n'est plus proposé : les anneaux ne restent pas filtrés sur lui

    def _refresh_res_rings(self) -> None:
        """Anneaux proposés pour la note : ceux qui peuvent porter le hotspot choisi.

        Prendre le hotspot d'un autre anneau déplace donc l'anneau vers celui qui le porte, au lieu
        d'enregistrer un recoupement qui n'existe pas ; les libellés des hotspots suivent.
        """
        candidate = getattr(self, "_guide_candidate", None)
        material = str(self.res_material_box.currentData() or "")
        current = self.res_ring_box.currentData()
        self.res_ring_box.blockSignals(True)
        self.res_ring_box.clear()
        for label, ring in present.ring_choices(candidate, material, self.rules):
            self.res_ring_box.addItem(label, ring)
        index = self.res_ring_box.findData(current) if current is not None else -1
        self.res_ring_box.setCurrentIndex(max(index, 0))
        self.res_ring_box.blockSignals(False)
        if self.res_ring_box.currentData() != current:
            self._refresh_res_materials()  # l'anneau a bougé : « relevé ici » suit le nouvel anneau

    def _sync_res_material_state(self) -> None:
        """Le hotspot ne se choisit que s'il y a quelque chose à choisir et qu'un RES est noté."""
        no_res = self.res_level_box.currentData() == "none"
        if no_res and self.res_material_box.currentIndex() > 0:
            self.res_material_box.setCurrentIndex(0)  # aucun RES : aucun recoupement à noter
        self.res_material_box.setEnabled(self.res_material_box.count() > 1 and not no_res)

    def save_res_note(self) -> None:
        ring, level = self.res_ring_box.currentData(), self.res_level_box.currentData()
        material = str(self.res_material_box.currentData() or "")
        if self.guide_address is None or self._physical_guide_failed or not ring:
            self.main.statusBar().showMessage(
                tr("aucun anneau à noter : ouvre la fiche d'un système aux anneaux connus"), 6000
            )
            return
        if not level:
            self.main.statusBar().showMessage(tr("choisis le niveau du RES vu dans la carte du système"), 6000)
            return
        try:
            self.engine.set_res_note(self.guide_address, self.guide_system_name, str(ring), str(level), material)
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("note non enregistrée : {0}").format(exc), 8000)
            return
        self.main.statusBar().showMessage(
            tr("RES et hotspot enregistrés. Recoupement confirmé. Recalcul demandé.")
            if material
            else tr("RES enregistré. Recalcul demandé."),
            8000,
        )
        self.refresh_guide()

    def forget_res_notes(self) -> None:
        ring = self.res_ring_box.currentData()
        if self.guide_address is None or self._physical_guide_failed or not ring:
            return
        try:
            self.engine.clear_res_notes(self.guide_address, str(ring))
        except Exception as exc:  # noqa: BLE001
            self.main.statusBar().showMessage(tr("notes non effacées : {0}").format(exc), 8000)
            return
        self.main.statusBar().showMessage(tr("notes de RES effacées pour cet anneau, recalcul demandé"), 8000)
        self.refresh_guide()

    def _top_candidate(
        self,
        address: int | None,
        spec: Any = None,
        sort: Any = None,
        *,
        prose: rank_prose.RankProseContext | None = None,
    ) -> dict[str, Any] | None:
        """Compare the first currently admitted destination after its own current evaluation.

        A dated table, failed evaluation or revoked admission cannot select a recommendation.
        """
        try:
            arguments = {} if prose is None else {"prose": prose}
            page = self.engine.candidates_page(
                spec if spec is not None else present.UI_DEFAULT_FILTER,
                sort if sort is not None else present.DEFAULT_SORT,
                5,
                **arguments,
            )
        except Exception:  # noqa: BLE001 - le guide ne doit pas dépendre de la table
            return None
        if (
            page.get("market_selection_pending")
            or page.get("ranking_state") != "current"
            or not present.valid_snapshot_time(page.get("ranking_snapshot_at"))
        ):
            return None
        head = next(
            (
                row
                for row in page.get("rows") or []
                if row.get("system_address") != address and row.get("status") != "exclu"
            ),
            None,
        )
        if head is None or head.get("system_address") is None:
            return None
        table = {
            "status": head.get("status"),
            "merits_per_hour_est": head.get("merits_per_hour_est"),
            "score_confidence": head.get("score_confidence"),
            "generated_at": page["ranking_snapshot_at"],
        }
        try:
            fresh = self.engine.fresh_candidate(int(head["system_address"]), head.get("system_name"), **arguments)
        except candidate_engine.CandidateSelectionChanged:
            return None
        except Exception:  # noqa: BLE001 - une ligne non réévaluée ne prouve pas une recommandation actuelle
            log.debug("destination non évaluée à l'instant", exc_info=True)
            return None
        if not present.valid_snapshot_time(fresh.get("evaluation_snapshot_at")):
            return None
        try:
            if not self.engine.ranking_still_current(page.get("ranking_epoch")):
                return None
        except Exception:  # noqa: BLE001 - sans admission conservée, le conseil reste indisponible
            return None
        return {
            **head,
            "status": fresh.get("status"),
            "merits_per_hour_est": fresh.get("merits_per_hour_est"),
            "score_confidence": fresh.get("score_confidence"),
            "best_activity_label": fresh.get("best_activity_label"),
            "evidence": fresh.get("evidence") or {},
            "ranking_snapshot_at": page["ranking_snapshot_at"],
            "evaluation_snapshot_at": fresh["evaluation_snapshot_at"],
            "fresh": False,
            "table": table,
        }

    def copy_guide_name(self) -> None:
        identity = self._header_copy_identity
        target = self._guide_target()
        if identity is None or target is None or target != self._header_copy_navigation or identity[0] != target[0]:
            return
        self.main._copy_name(identity[1])
