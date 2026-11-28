# SPDX-License-Identifier: GPL-3.0-or-later
"""A separate, cancellable local search for dated rare-market observations."""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping
from threading import Event
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, Signal, Slot
from PySide6.QtGui import QColor, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from emerit import candidates, i18n, market_selection, rare_circuit_present, rare_seller_batch, terms
from emerit.app import destinations_qt, navigation_trace, theme
from emerit.app.fit import FlowLayout, pair
from emerit.app.fleet_qt import FleetSelector
from emerit.app.tables_qt import KEY_ROLE, DataTable
from emerit.combat_present import _stamp
from emerit.i18n import N_
from emerit.rare_nearby import NearbyDeadlineExceeded, Offer, Request, Result, SearchFailure, _instant

TITLE = N_("Marchés de marchandises rares")


class _Bridge(QObject):
    completed = Signal(str, object)


class SearchPanel(QWidget):
    """Search results keep the exact request and snapshot that produced them."""

    def __init__(self, main: Any, back: Any) -> None:
        super().__init__()
        self.main, self.back = main, back
        self.result: Result | None = None
        self._result_languages: tuple[Any, str] | None = None
        self._serial = 0
        self._search_trace = (0, 0)
        self._cancel: Event | None = None
        self._running = False
        self._failure: str | None = None
        self._bridge = _Bridge(self)
        self._bridge.completed.connect(self._receive)
        self._worker: Any = None
        self._rows: dict[str, Offer] = {}
        self._panel_token = uuid.uuid4().hex
        self._estimate_nonce = 0
        self._estimate_revision = 0
        self._estimate_cancel: Event | None = None
        self._estimate_pending: Any = None
        self._estimate_context: tuple[Any, ...] | None = None
        self._estimate_market_stamp: Any = None
        self._estimate_market_verified = False
        self._estimate_rows: dict[tuple[int, int, str], dict[str, Any]] = {}
        self._estimate_cohort: tuple[Offer, ...] = ()
        self._estimate_cohort_result: Result | None = None
        self._estimate_attempted: set[tuple[int, int, str]] = set()
        self._sale_admissions: dict[tuple[int, int, str], tuple[Any, ...]] = {}
        self._estimate_status: str | None = None
        self._estimate_status_args: tuple[Any, ...] = ()
        self._fleet_nonce = 0
        self._fleet_pending: Any = None
        self._fleet_received: Any = None
        self._fleet_failed: Any = None
        self._fleet_snapshot: Mapping[str, Any] = {}
        self._closed = False
        box = QVBoxLayout(self)
        head = QWidget()
        row = FlowLayout(head)
        self.title, self.back_button = QLabel(), QPushButton()
        theme.set_font(self.title, "subtitle")
        self.back_button.clicked.connect(back)
        row.addWidget(self.title)
        row.addWidget(self.back_button)
        box.addWidget(head)
        form = QWidget()
        row = FlowLayout(form)
        self.center = QLineEdit()
        self.center.setMinimumWidth(160)
        self.center.returnPressed.connect(self.start)
        self.radius = destinations_qt.DecimalBox()
        self.radius.setRange(1, 100_000)
        self.radius.setDecimals(0)
        self.radius.setValue(50)
        self.center_label, self.radius_label, self.search, self.cancel_button = (
            QLabel(),
            QLabel(),
            QPushButton(),
            QPushButton(),
        )
        self.center_label.setBuddy(self.center)
        self.radius_label.setBuddy(self.radius)
        row.addWidget(pair(self.center_label, self.center))
        row.addWidget(pair(self.radius_label, self.radius))
        row.addWidget(self.search)
        row.addWidget(self.cancel_button)
        self.search.clicked.connect(self.start)
        self.cancel_button.clicked.connect(self.invalidate)
        box.addWidget(form)
        preference = QWidget()
        preference_row = FlowLayout(preference)
        self.stock_guide_label = QLabel()
        self.stock_guide = QSpinBox()
        self.stock_guide.setRange(0, 2_000_000_000)
        self.stock_guide.setValue(80)
        self.stock_guide_label.setBuddy(self.stock_guide)
        self.hide_small = QCheckBox()
        preference_row.addWidget(pair(self.stock_guide_label, self.stock_guide))
        preference_row.addWidget(self.hide_small)
        self.stock_guide.valueChanged.connect(self._render)
        self.hide_small.toggled.connect(self._render)
        self.stock_guide.valueChanged.connect(self._estimate_stock_scope_changed)
        self.hide_small.toggled.connect(self._estimate_scope_changed)
        box.addWidget(preference)
        self.stock_explanation = QLabel()
        self.stock_explanation.setWordWrap(True)
        self.stock_explanation.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.stock_explanation)
        self.fleet_selector = FleetSelector(self._choose_ship)
        box.addWidget(self.fleet_selector)
        self.fleet_details = QToolButton()
        self.fleet_details.setCheckable(True)
        self.fleet_details.toggled.connect(self._show_fleet_details)
        box.addWidget(self.fleet_details)
        self.fleet_summary = QLabel()
        self.fleet_summary.setWordWrap(True)
        self.fleet_summary.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.fleet_summary)
        self._show_fleet_details(False)
        estimate_controls = QWidget()
        estimate_row = FlowLayout(estimate_controls)
        self.estimate_all_button = QPushButton()
        self.estimate_next_button = QPushButton()
        self.estimate_selected_button = QPushButton()
        self.estimate_cancel_button = QPushButton()
        self.estimate_all_button.clicked.connect(self._estimate_all)
        self.estimate_next_button.clicked.connect(self._estimate_next)
        self.estimate_selected_button.clicked.connect(self._estimate_selected)
        self.estimate_cancel_button.clicked.connect(self._cancel_estimate)
        for control in (
            self.estimate_all_button,
            self.estimate_next_button,
            self.estimate_selected_button,
            self.estimate_cancel_button,
        ):
            estimate_row.addWidget(control)
        box.addWidget(estimate_controls)
        self.estimate_scope, self.estimate_message = QLabel(), QLabel()
        for label in (self.estimate_scope, self.estimate_message):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            box.addWidget(label)
        self.status, self.context = QLabel(), QLabel()
        for label in (self.status, self.context):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            box.addWidget(label)
        self.groups = QTabWidget()
        self.groups.setMinimumHeight(100)
        self.tables = []
        for _ in range(2):
            table = DataTable(main, facet="todo", row_actions=False)
            selection = table.palette()
            ink = theme.color("heading")
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                selection.setColor(group, QPalette.ColorRole.Highlight, QColor(ink))
                selection.setColor(group, QPalette.ColorRole.HighlightedText, QColor(theme.ink_on(ink)))
            table.setPalette(selection)
            table.setTabKeyNavigation(False)
            table.itemSelectionChanged.connect(self._select)
            table.itemSelectionChanged.connect(self._estimate_selection_changed)
            table.horizontalHeader().sectionClicked.connect(self._estimate_sort_changed)
            self.tables.append(table)
            self.groups.addTab(table, "")
        self.groups.currentChanged.connect(self._select)
        self.groups.currentChanged.connect(self._estimate_selection_changed)
        details = QWidget()
        detail_box = QVBoxLayout(details)
        actions = QWidget()
        action_row = FlowLayout(actions)
        self.purchase_label, self.sale_label = QLabel(), QLabel()
        self.open_button, self.copy_button = QPushButton(), QPushButton()
        self.open_sale_button, self.copy_sale_button = QPushButton(), QPushButton()
        self.open_button.clicked.connect(self.open_current)
        self.copy_button.clicked.connect(self.copy_current)
        self.open_sale_button.clicked.connect(self.open_sale)
        self.copy_sale_button.clicked.connect(self.copy_sale)
        action_row.addWidget(self.purchase_label)
        action_row.addWidget(self.open_button)
        action_row.addWidget(self.copy_button)
        action_row.addWidget(self.sale_label)
        action_row.addWidget(self.open_sale_button)
        action_row.addWidget(self.copy_sale_button)
        detail_box.addWidget(actions)
        self.sale_action_status = QLabel()
        self.sale_action_status.setTextFormat(Qt.TextFormat.PlainText)
        self.sale_action_status.setWordWrap(True)
        self.sale_action_status.setMinimumHeight(self.sale_action_status.fontMetrics().height())
        detail_box.addWidget(self.sale_action_status)
        self.detail = QTextBrowser()
        self.detail.setOpenLinks(False)
        self.detail.setOpenExternalLinks(False)
        detail_box.addWidget(self.detail)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.groups)
        split.addWidget(details)
        split.setChildrenCollapsible(False)
        box.addWidget(split, 1)
        self.center.textChanged.connect(self.invalidate)
        self.radius.valueChanged.connect(self.invalidate)
        self.escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.activated.connect(back)
        for surface in (self.status, *(table.viewport() for table in self.tables)):
            surface.installEventFilter(self)
        self.retranslate()

    def activate(self) -> None:
        self.check_generation()
        if not self.center.text().strip():
            self.center.setText(self.main.engine.reference_system or "")
        self._sync_fleet()
        self.retranslate()
        self.center.setFocus(Qt.FocusReason.OtherFocusReason)

    def _ensure_worker(self) -> None:
        if self._worker is None:
            from emerit.app.qt import ViewWorker

            self._worker = ViewWorker(
                lambda name, value: self._bridge.completed.emit(name, navigation_trace.for_bridge(value)),
                thread_name="emerit-rare-nearby",
            )

    def _fleet_choice(self) -> Any:
        stamp = getattr(self.main.engine, "estimate_ship_stamp", None)
        return stamp[0] if isinstance(stamp, tuple) and stamp else None

    def _render_fleet(self) -> None:
        self.fleet_selector.receive(
            self._fleet_snapshot,
            self._fleet_choice(),
            loading=self._fleet_pending is not None,
            failed=self._fleet_failed is not None,
            rare_source=getattr(self.main.engine, "rare_plan_source", "session"),
        )
        self._show_fleet_details(self.fleet_details.isChecked())

    def _show_fleet_details(self, expanded: bool) -> None:
        scope = self.fleet_selector.scope
        context = self.fleet_selector.context
        notice = self.fleet_selector.notice
        lines = context.text().splitlines()
        notices = notice.text().splitlines()
        summary = " · ".join((*lines[:2], *notices[:1]))
        self.fleet_summary.setText(summary)
        self.fleet_summary.setToolTip("\n".join((scope.text(), context.text(), notice.text())).strip())
        self.fleet_summary.setVisible(not expanded)
        scope.setVisible(expanded)
        context.setVisible(expanded)
        notice.setVisible(expanded and bool(notice.text()))
        self.fleet_selector.layout().invalidate()
        self.fleet_selector._fit_height()
        self.fleet_selector.updateGeometry()

    def _sync_fleet(self) -> None:
        engine = self.main.engine
        stamp = getattr(engine, "advice_fleet_context_stamp", None)
        if self._closed or stamp is None or not callable(getattr(engine, "advice_fleet", None)):
            self._render_fleet()
            return
        if stamp in (self._fleet_received, self._fleet_pending, self._fleet_failed):
            self._render_fleet()
            return
        self._fleet_nonce += 1
        nonce = self._fleet_nonce
        request = (self._panel_token, nonce)
        self._fleet_pending = stamp
        self._fleet_failed = None
        self._render_fleet()
        self._ensure_worker()

        def compute() -> tuple[Any, ...]:
            try:
                return request, stamp, engine.advice_fleet(request=request, context_stamp=stamp)
            except Exception:  # noqa: BLE001 - inventory failures remain scoped to this request
                return request, stamp, None

        self._worker.request("rare_nearby_fleet", compute)

    def _receive_fleet(self, packet: Any) -> None:
        if self._closed or not isinstance(packet, tuple) or len(packet) != 3:
            return
        request, stamp, result = packet
        if (
            request != (self._panel_token, self._fleet_nonce)
            or stamp != self._fleet_pending
            or stamp != getattr(self.main.engine, "advice_fleet_context_stamp", None)
        ):
            return
        self._fleet_pending = None
        if (
            not isinstance(result, dict)
            or result.get("request") != request
            or result.get("context_stamp") != stamp
            or not isinstance(result.get("fleet"), Mapping)
        ):
            self._fleet_failed = stamp
        else:
            self._fleet_received = stamp
            self._fleet_failed = None
            self._fleet_snapshot = result["fleet"]
        self._render_fleet()

    def _choose_ship(self, key: Any) -> None:
        change = getattr(self.main.engine, "select_estimate_ship", None)
        if not callable(change):
            return
        change(key)
        self._invalidate_estimates(N_("Vaisseau modifié : estime à nouveau les offres."), clear=True)
        self._sync_fleet()
        self._render()

    def _clear_estimate_cohort(self) -> None:
        self._estimate_cohort = ()
        self._estimate_cohort_result = None
        self._estimate_attempted.clear()

    def _invalidate_estimates(self, message: str | None = None, *, clear: bool = False) -> None:
        self._sale_admissions.clear()
        self._estimate_revision += 1
        self._estimate_nonce += 1
        if self._estimate_cancel is not None:
            self._estimate_cancel.set()
        self._estimate_cancel = None
        self._estimate_pending = None
        if clear:
            self._clear_estimate_cohort()
            self._estimate_rows.clear()
            self._estimate_context = None
            self._estimate_market_stamp = None
            self._estimate_market_verified = False
        if message is not None:
            self._estimate_status = message
            self._estimate_status_args = ()
        self._update_estimate_controls()

    def _estimate_scope_changed(self, *_args: Any) -> None:
        had_comparison = self._estimate_pending is not None or bool(self._estimate_rows or self._estimate_cohort)
        self._invalidate_estimates(N_("Vue modifiée : estimation interrompue.") if had_comparison else None, clear=True)
        self._render()

    def _estimate_stock_scope_changed(self, *_args: Any) -> None:
        if self.hide_small.isChecked():
            self._estimate_scope_changed()
        self._update_estimate_controls()

    def _estimate_selection_changed(self, *_args: Any) -> None:
        if self._estimate_pending is not None and self._estimate_pending.mode == "selected_row":
            self._invalidate_estimates(N_("Sélection modifiée : estimation interrompue."))
        self._update_estimate_controls()

    def _estimate_sort_changed(self, *_args: Any) -> None:
        if self._estimate_pending is not None:
            self._invalidate_estimates(N_("Vue modifiée : estimation interrompue."))
        else:
            self._estimate_revision += 1
        self._update_estimate_controls()

    def _cancel_estimate(self, *_args: Any) -> None:
        if self._estimate_pending is not None:
            self._invalidate_estimates(N_("Estimation annulée."))

    def _visible_offers(self) -> tuple[Offer, ...]:
        found: list[Offer] = []
        for table in self.tables:
            for row in range(table.rowCount()):
                cell = table.item(row, 0)
                item = self._rows.get(str(cell.data(KEY_ROLE))) if cell is not None else None
                if item is not None:
                    found.append(item)
        return tuple(found)

    def _estimate_ready(self) -> bool:
        return (
            not self._closed
            and not self._running
            and self._failure is None
            and self.result is not None
            and self._seller_groups(self.result) is not None
            and self.result.seller_offers is not None
            and self.result.seller_leads is not None
            and self._estimate_pending is None
            and getattr(self.main.engine, "rare_circuit_semantic_key", None) is not None
            and not getattr(self.main, "_market_strict_verification_required", False)
        )

    def _cohort_current(self) -> bool:
        result = self.result
        market = getattr(self.main, "_market_selection_stamp", None)
        return bool(
            self._estimate_cohort
            and self._estimate_cohort_result is result
            and result is not None
            and result.database_identity is not None
            and self.main.engine.rare_nearby_ram_key() == (result.database_identity[0], result.database_generation)
            and self._result_languages == (i18n.interface(), terms.current())
            and self._estimate_context == getattr(self.main.engine, "rare_circuit_context_stamp", None)
            and self._estimate_market_verified
            and isinstance(market, str)
            and bool(market)
            and self._estimate_market_stamp == market
            and not getattr(self.main, "_market_strict_verification_required", False)
        )

    def _cohort_remaining(self) -> tuple[Offer, ...]:
        if not self._cohort_current():
            return ()
        return tuple(
            item for item in self._estimate_cohort if self._offer_identity(item) not in self._estimate_attempted
        )

    def _update_estimate_controls(self) -> None:
        if not hasattr(self, "estimate_all_button"):
            return
        ready = self._estimate_ready()
        visible = self._visible_offers() if self.result is not None else ()
        self.estimate_all_button.setEnabled(ready and bool(visible))
        self.estimate_next_button.setEnabled(ready and bool(self._cohort_remaining()))
        self.estimate_selected_button.setEnabled(ready and self._selected() is not None)
        self.estimate_cancel_button.setEnabled(self._estimate_pending is not None)
        if self.result is None:
            self.estimate_scope.clear()
        elif self._cohort_current():
            self.estimate_scope.setText(
                i18n.tr(
                    N_(
                        "Comparaison partielle : offres examinées : {0} sur {1} · restantes : {2}. "
                        "Dates et couverture par offre."
                    )
                ).format(len(self._estimate_attempted), len(self._estimate_cohort), len(self._cohort_remaining()))
            )
        elif self._estimate_rows and not self._estimate_market_verified:
            self.estimate_scope.setText(
                i18n.tr(N_("Estimations indicatives : choix de marché non vérifié ; exclusions non garanties."))
            )
        elif self._estimate_cohort and not getattr(self.main, "_market_selection_stamp", None):
            self.estimate_scope.setText(i18n.tr(N_("Comparaison en attente : choix de marché non vérifié.")))
        else:
            self.estimate_scope.setText(
                i18n.tr(N_("Lignes retenues par le filtre : {0} · au plus {1} examinées par calcul.")).format(
                    len(visible), rare_seller_batch.MAX_EXAMINED
                )
            )
        if self.result is not None and getattr(self.main, "_market_strict_verification_required", False):
            message = i18n.tr(N_("Choix de marché indisponible pour l'estimation."))
        elif self._estimate_status:
            message = i18n.tr(self._estimate_status).format(*self._estimate_status_args)
        elif self.result is not None and getattr(self.main.engine, "rare_circuit_semantic_key", None) is None:
            message = i18n.tr(N_("Configuration ou données de calcul indisponibles."))
        else:
            message = ""
        self.estimate_message.setText(message)
        self._update_sale_actions()

    def _estimate_all(self, *_args: Any) -> None:
        self._start_estimate("visible_batch", self._visible_offers())

    def _estimate_next(self, *_args: Any) -> None:
        self._start_estimate("continuation_batch", self._cohort_remaining()[: rare_seller_batch.MAX_EXAMINED])

    def _estimate_selected(self, *_args: Any) -> None:
        item = self._selected()
        if item is not None:
            self._start_estimate("selected_row", (item,))

    def _start_estimate(self, mode: str, offers: tuple[Offer, ...]) -> None:
        if not self._estimate_ready() or not offers or self.result is None:
            self._update_estimate_controls()
            return
        if mode == "continuation_batch" and (
            not self._cohort_current() or offers != self._cohort_remaining()[: rare_seller_batch.MAX_EXAMINED]
        ):
            self._update_estimate_controls()
            return
        if mode == "visible_batch":
            if len(offers) > rare_seller_batch.MAX_REQUESTED:
                self._estimate_status = N_("Trop d’offres pour cette comparaison : restreins le filtre et relance.")
                self._update_estimate_controls()
                return
            if len({self._offer_identity(item) for item in offers}) != len(offers):
                self._estimate_status = N_(
                    "Des offres identiques empêchent la comparaison : relance la recherche locale."
                )
                self._update_estimate_controls()
                return
        self._sale_admissions.clear()
        stamp = getattr(self.main.engine, "rare_circuit_context_stamp", None)
        if not isinstance(stamp, tuple):
            self._estimate_status = N_("Configuration de calcul indisponible.")
            self._update_estimate_controls()
            return
        self._estimate_nonce += 1
        request = rare_seller_batch.Request(
            nearby=self.result,
            offers=offers,
            panel_token=self._panel_token,
            nonce=self._estimate_nonce,
            revision=self._estimate_revision,
            mode=mode,
            context_stamp=stamp,
        )
        try:
            request.checked()
        except ValueError:
            self._estimate_status = N_("Ces offres ne peuvent pas être estimées. Relance la recherche locale.")
            self._update_estimate_controls()
            return
        if mode == "visible_batch":
            self._clear_estimate_cohort()
        cancel = Event()
        self._estimate_cancel = cancel
        self._estimate_pending = request
        self._estimate_status = N_("Estimation locale en cours…")
        self._estimate_status_args = ()
        self._update_estimate_controls()
        self._ensure_worker()
        engine = self.main.engine

        def compute() -> tuple[Any, Any]:
            try:
                return request, engine.estimate_rare_sellers(request, cancelled=cancel.is_set)
            except TimeoutError:
                return request, "deadline"
            except candidates.CandidateSelectionChanged:
                return request, "context_changed"
            except Exception:  # noqa: BLE001 - keep the failing request's own identity
                return request, "unavailable"

        self._worker.request("rare_nearby_estimate", compute)

    def _receive_estimate(self, packet: Any) -> None:
        if self._closed or not isinstance(packet, tuple) or len(packet) != 2:
            return
        request, result = packet
        if (
            request is not self._estimate_pending
            or not isinstance(request, rare_seller_batch.Request)
            or request.panel_token != self._panel_token
            or request.nonce != self._estimate_nonce
            or request.revision != self._estimate_revision
            or request.nearby is not self.result
        ):
            return
        self._estimate_pending = None
        self._estimate_cancel = None
        current = getattr(self.main.engine, "rare_circuit_context_stamp", None)
        market = getattr(self.main, "_market_selection_stamp", None)
        if (
            current != request.context_stamp
            or getattr(self.main, "_market_strict_verification_required", False)
            or (self._estimate_rows and market is not None and self._estimate_market_stamp != market)
        ):
            self._invalidate_estimates(N_("Contexte modifié : estime à nouveau les offres."), clear=True)
            self._render()
            return
        if isinstance(result, str):
            if result == "context_changed":
                self.invalidate()
                self._estimate_status = N_("Ces offres ne peuvent pas être estimées. Relance la recherche locale.")
                self._update_estimate_controls()
                return
            self._estimate_status = {
                "deadline": N_("L'estimation a dépassé son délai. Réessaie si nécessaire."),
            }.get(result, N_("Estimation indisponible. Réessaie si nécessaire."))
            self._estimate_status_args = ()
            self._update_estimate_controls()
            return
        if (
            not isinstance(result, dict)
            or result.get("request") != request
            or result.get("status") != "completed"
            or result.get("context_stamp") != request.context_stamp
            or current != request.context_stamp
            or result.get("database_identity") != request.nearby.database_identity
            or result.get("database_generation") != request.nearby.database_generation
            or result.get("actions_current") is not False
            or _instant(result.get("at")) is None
            or getattr(self.main, "_market_strict_verification_required", False)
        ):
            self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
            self._estimate_status_args = ()
            self._update_estimate_controls()
            return
        if result.get("market_selection_verified") is not True and self._estimate_market_verified:
            self._invalidate_estimates(N_("Choix de marché indisponible pour l'estimation."), clear=True)
            self._render()
            return
        if market is not None and result.get("market_selection_stamp") != market:
            self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
            self._estimate_status_args = ()
            self._update_estimate_controls()
            return
        rows, coverage = result.get("rows"), result.get("coverage")
        identities = tuple(self._offer_identity(item) for item in request.offers)
        if (
            type(rows) is not tuple
            or len(rows) != len(identities)
            or not isinstance(coverage, Mapping)
            or any(
                not isinstance(row, Mapping) or row.get("key") != key for row, key in zip(rows, identities, strict=True)
            )
            or any(
                row.get("status")
                not in {"estimated", "known_zero", "unavailable", "quote_changed", "not_examined_budget"}
                for row in rows
            )
        ):
            self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
            self._estimate_status_args = ()
            self._update_estimate_controls()
            return
        counts = tuple(coverage.get(key) for key in ("requested", "examined", "not_examined_budget"))
        if (
            any(type(value) is not int or value < 0 for value in counts)
            or counts[0] != len(rows)
            or counts[1] > counts[0]
            or counts[2] != counts[0] - counts[1]
            or counts[1] != min(len(rows), rare_seller_batch.MAX_EXAMINED)
            or any(row.get("status") == "not_examined_budget" for row in rows[: counts[1]])
            or any(row.get("status") != "not_examined_budget" for row in rows[counts[1] :])
        ):
            self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
            self._estimate_status_args = ()
            self._update_estimate_controls()
            return
        for row in rows:
            rate, rank = row.get("rate"), row.get("rank_key")
            if row.get("status") in {"estimated", "known_zero"}:
                try:
                    valid = type(rate) in (int, float) and math.isfinite(rate) and rate >= 0
                except (ValueError, OverflowError):
                    valid = False
                if (
                    not valid
                    or type(rank) is not tuple
                    or len(rank) != 12
                    or row.get("rate_source") not in {"measured", "model_c"}
                    or not isinstance(row.get("best"), Mapping)
                    or (row.get("status") == "known_zero" and rate != 0)
                    or (row.get("status") == "estimated" and rate == 0)
                ):
                    self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
                    self._estimate_status_args = ()
                    self._update_estimate_controls()
                    return
            elif rate is not None or rank is not None or row.get("rate_source") is not None:
                self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
                self._estimate_status_args = ()
                self._update_estimate_controls()
                return
        try:
            sorted(row["rank_key"] for row in rows if row.get("rank_key") is not None)
        except (TypeError, ValueError):
            self._estimate_status = N_("Estimation indisponible ou contexte modifié. Réessaie si nécessaire.")
            self._estimate_status_args = ()
            self._update_estimate_controls()
            return
        market_stamp = result.get("market_selection_stamp")
        market_verified = result.get("market_selection_verified") is True
        receiver = getattr(self.main, "_receive_market_selection_stamp", None)
        if (
            market_verified
            and market is None
            and callable(receiver)
            and market_selection.accepts_stamp(market_stamp, None)
        ):
            accepted = receiver(market_stamp)
            if not accepted:
                if (
                    not self._closed
                    and self._estimate_pending is None
                    and request.nonce == self._estimate_nonce
                    and request.revision == self._estimate_revision
                    and request.nearby is self.result
                ):
                    self._estimate_status = N_("Choix de marché indisponible pour l'estimation.")
                    self._estimate_status_args = ()
                    self._update_estimate_controls()
                elif (
                    not self._closed
                    and self._estimate_pending is None
                    and request.nonce == self._estimate_nonce
                    and self._estimate_status == N_("Estimation locale en cours…")
                ):
                    self._estimate_status = None
                    self._estimate_status_args = ()
                    self._update_estimate_controls()
                return
            if (
                self._closed
                or self._estimate_pending is not None
                or request.nonce != self._estimate_nonce
                or request.revision != self._estimate_revision
                or request.nearby is not self.result
                or request.nearby.database_identity is None
                or self.main.engine.rare_nearby_ram_key()
                != (request.nearby.database_identity[0], request.nearby.database_generation)
                or self._result_languages != (i18n.interface(), terms.current())
                or request.context_stamp != getattr(self.main.engine, "rare_circuit_context_stamp", None)
                or getattr(self.main, "_market_strict_verification_required", False)
                or getattr(self.main, "_market_selection_stamp", None) != market_stamp
            ):
                if (
                    not self._closed
                    and self._estimate_pending is None
                    and request.nonce == self._estimate_nonce
                    and request.revision == self._estimate_revision
                    and request.nearby is self.result
                ):
                    self.invalidate()
                    self._estimate_status = N_("Ces offres ne peuvent pas être estimées. Relance la recherche locale.")
                    self._update_estimate_controls()
                elif (
                    not self._closed
                    and self._estimate_pending is None
                    and request.nonce == self._estimate_nonce
                    and self._estimate_status == N_("Estimation locale en cours…")
                ):
                    self._estimate_status = None
                    self._estimate_status_args = ()
                    self._update_estimate_controls()
                return
        if request.mode == "continuation_batch" and (
            not self._cohort_current() or request.offers != self._cohort_remaining()[: rare_seller_batch.MAX_EXAMINED]
        ):
            self._estimate_status = N_("Contexte modifié : estime à nouveau les offres.")
            self._update_estimate_controls()
            return
        if (
            request.mode == "visible_batch"
            or self._estimate_context != request.context_stamp
            or self._estimate_market_stamp != market_stamp
            or self._estimate_market_verified != market_verified
        ):
            self._estimate_rows.clear()
            if request.mode != "visible_batch":
                self._clear_estimate_cohort()
        self._estimate_context = request.context_stamp
        self._estimate_market_stamp = market_stamp
        self._estimate_market_verified = market_verified
        if request.mode == "visible_batch":
            self._estimate_cohort = request.offers
            self._estimate_cohort_result = request.nearby
            self._estimate_attempted.clear()
        cohort_keys = {self._offer_identity(item) for item in self._estimate_cohort}
        for row in rows:
            self._estimate_rows[row["key"]] = {**row, "received_at": result.get("at")}
            if row["key"] in cohort_keys and row["status"] != "not_examined_budget":
                self._estimate_attempted.add(row["key"])
            retained = self._estimate_rows[row["key"]]
            if (
                market_verified
                and getattr(self.main, "_market_selection_stamp", None) == market_stamp
                and row.get("status") in {"estimated", "known_zero"}
            ):
                port = self._sale_port(retained)
                if port is not None:
                    self._sale_admissions[row["key"]] = (
                        self.result,
                        retained,
                        request.context_stamp,
                        market_stamp,
                        *port,
                        getattr(self.main, "_market_selection_stamp", None) is not None,
                    )
        self._estimate_status = N_(
            "Dernier calcul : offres examinées : {0} sur {1} ; estimations datées et partielles."
        )
        self._estimate_status_args = (counts[1], counts[0])
        self._render()

    def invalidate(self, *_args: Any) -> None:
        self._invalidate_estimates(clear=True)
        self._estimate_status = None
        self._estimate_status_args = ()
        self._serial += 1
        if self._cancel is not None:
            self._cancel.set()
        self._running, self._failure, self.result = False, None, None
        self._result_languages = None
        self._render()

    def start(self, *_args: Any) -> None:
        self._invalidate_estimates(clear=True)
        self._estimate_status = None
        self._estimate_status_args = ()
        self._ensure_worker()
        request = Request(self.center.text().strip(), self.radius.value())
        languages = (i18n.interface(), terms.current())
        retained = (
            self.result is not None
            and self.result.request == request
            and self.result.database_identity is not None
            and self.main.engine.rare_nearby_ram_key()
            == (self.result.database_identity[0], self.result.database_generation)
            and self._result_languages == languages
        )
        self._serial += 1
        if self._cancel is not None:
            self._cancel.set()
        if not retained:
            self.result = None
            self._result_languages = None
        self._failure = None
        serial = self._serial
        cancel = Event()
        self._cancel, self._running = cancel, True
        self._render()

        def compute() -> tuple[int, Any, Any]:
            try:
                result = self.main.engine.search_rare_nearby(request, cancel=cancel, include_catalogue=True)
                source = self.main.engine.rare_nearby_source()
                if source != (*result.database_identity, result.database_generation):
                    raise SearchFailure("source_changed")
                return serial, languages, result
            except NearbyDeadlineExceeded:
                return serial, languages, "deadline"
            except SearchFailure as exc:
                return serial, languages, str(exc)
            except Exception:  # noqa: BLE001 - only a bounded failure leaves the worker
                return serial, languages, "unavailable"

        visit = self._search_visit()
        if visit is None:
            self._search_trace = (0, 0)
            self._worker.request("rare_nearby", compute)
        else:
            read = navigation_trace.Read(visit, "rare_market_search", compute)
            self._search_trace = visit.number, read.number
            read.note("queue", "worker")
            visit.note("scope", "radius_ly", format(request.radius, "g"), request=read.number)
            self._worker.request("rare_nearby", read)

    def _search_visit(self) -> navigation_trace.Visit | None:
        visit = getattr(self.main, "_navigation_visit", None)
        if visit is not None and visit.screen == "candidates" and visit.facet == "rare_nearby":
            return visit
        return None

    def _trace_search_content(self, watched: QObject | None = None) -> None:
        visit = self._search_visit()
        if visit is None or self._running or (self.result is None and not self._failure):
            return
        group = self.groups.currentIndex()
        table = self.tables[group]
        if self._failure or not table.rowCount():
            surface, component = self.status, "rare_search_status"
        else:
            surface, component = table.viewport(), ("rare_offers", "rare_leads")[group]
        if not surface.isVisible() or (watched is not None and watched is not surface):
            return
        owner, request = self._search_trace
        state = "error" if self._failure else "result" if owner == visit.number else "cached"
        visit.content(
            state,
            (self._serial, group, component),
            request if owner == visit.number else 0,
            painted=watched is not None,
            component=component,
        )

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if event.type() == QEvent.Type.Paint:
            self._trace_search_content(watched)
        return super().eventFilter(watched, event)

    def market_verification_changed(self) -> None:
        """React synchronously to the owner's strict-state transition in RAM."""
        if self._closed:
            return
        if getattr(self.main, "_market_strict_verification_required", False):
            had_rows = bool(self._estimate_rows)
            if self._estimate_pending is not None or had_rows or self._sale_admissions:
                self._invalidate_estimates(N_("Contexte modifié : estime à nouveau les offres."), clear=True)
                if had_rows:
                    self._render()
                return
        self._update_estimate_controls()

    def market_selection_changed(self) -> None:
        """Reconcile a received stamp without scheduling fleet or data reads."""
        if self._closed:
            return
        if self._estimate_pending is not None:
            had_rows = bool(self._estimate_rows)
            self._invalidate_estimates(N_("Contexte modifié : estime à nouveau les offres."), clear=True)
            if had_rows:
                self._render()
            return
        self.check_generation(sync_fleet=False)
        self._update_estimate_controls()

    def check_generation(self, *, sync_fleet: bool = True) -> None:
        if self.result is not None:
            if (
                self.result.database_identity is None
                or self.main.engine.rare_nearby_ram_key()
                != (self.result.database_identity[0], self.result.database_generation)
                or self._result_languages != (i18n.interface(), terms.current())
            ):
                self.invalidate()
                return
        stamp = getattr(self.main.engine, "rare_circuit_context_stamp", None)
        current_market = getattr(self.main, "_market_selection_stamp", None)
        revoked_sale = self._observe_sale_market(current_market)
        pending_stamp = self._estimate_pending.context_stamp if self._estimate_pending is not None else None
        if (
            (pending_stamp is not None and pending_stamp != stamp)
            or (self._estimate_rows and self._estimate_context != stamp)
            or (self._estimate_rows and current_market is not None and self._estimate_market_stamp != current_market)
            or (self._estimate_rows and getattr(self.main, "_market_strict_verification_required", False))
        ):
            self._invalidate_estimates(N_("Contexte modifié : estime à nouveau les offres."), clear=True)
            self._render()
        elif revoked_sale:
            self._update_sale_actions()
        if sync_fleet and self.isVisible():
            self._sync_fleet()

    @Slot(str, object)
    def _receive(self, name: str, receipt: Any) -> None:
        if name == "rare_nearby_fleet":
            self._receive_fleet(receipt)
            return
        if name == "rare_nearby_estimate":
            self._receive_estimate(receipt)
            return
        if name != "rare_nearby":
            return
        if isinstance(receipt, navigation_trace.Reply):
            receipt.read.note("receive", "worker", receipt.read.finished)
            navigation_trace.apply(receipt.read, self._receive_search, receipt.value)
        else:
            self._receive_search(receipt)

    def _receive_search(self, receipt: Any) -> None:
        if not isinstance(receipt, tuple) or len(receipt) != 3:
            return
        serial, languages, result = receipt
        if serial != self._serial:
            navigation_trace.refused("superseded")
            return
        if languages != (i18n.interface(), terms.current()):
            navigation_trace.refused("language_changed")
            self.invalidate()
            return
        self._running = False
        if isinstance(result, Result):
            current = self.main.engine.rare_nearby_ram_key()
            if result.database_identity is None or current != (result.database_identity[0], result.database_generation):
                self.result, self._result_languages = None, None
                self._failure = "source_changed"
            elif self._seller_groups(result) is None:
                self._failure = "source_unavailable"
            else:
                self.result, self._failure = result, None
                self._result_languages = languages
        else:
            self._failure = str(result)
        if self._failure:
            navigation_trace.refused("search_failed")
        else:
            request = navigation_trace.admitted("rare_market_search")
            visit = self._search_visit()
            if request and visit is not None and self._search_trace == (visit.number, request):
                visit.note("scope", "center_address", str(result.center_address), request=request)
        with navigation_trace.phase("rare_market_rows"):
            self._render()
        if isinstance(result, Result) and self.result is result:
            offers, leads = self._seller_groups(result) or ((), ())
            visible_offers = any(self._shown(item) for item in offers)
            visible_leads = any(self._shown(item) for item in leads)
            self.groups.setCurrentIndex(0 if visible_offers or not visible_leads else 1)
            publish = getattr(self.main, "_publish_rare_nearby", None)
            if callable(publish):
                publish(result)
        self._trace_search_content()

    def retranslate(self) -> None:
        self.title.setText(i18n.tr(TITLE))
        self.back_button.setText(i18n.tr(N_("Retour")))
        self.center_label.setText(i18n.tr(N_("Depuis le système")))
        self.radius_label.setText(i18n.tr(N_("Rayon (AL)")))
        self.center.setAccessibleName(self.center_label.text())
        self.radius.setAccessibleName(self.radius_label.text())
        self.stock_guide_label.setText(i18n.tr(N_("Repère de stock relevé (t)")))
        self.stock_guide.setAccessibleName(self.stock_guide_label.text())
        self.hide_small.setText(i18n.tr(N_("Masquer les stocks relevés sous le repère")))
        self.stock_explanation.setText(
            i18n.tr(
                N_(
                    "Le repère ne mesure pas les mérites : par défaut, les stocks au repère précèdent les autres ; "
                    "après estimation, les rendements priment. Le filtre est facultatif."
                )
            )
        )
        self.search.setText(i18n.tr(N_("Chercher")))
        self.cancel_button.setText(i18n.tr(N_("Annuler")))
        self.purchase_label.setText(i18n.tr(N_("Achat")))
        self.sale_label.setText(i18n.tr(N_("Vente")))
        self.open_button.setText(i18n.tr(N_("Ouvrir le système d'achat")))
        self.copy_button.setText(i18n.tr(N_("Copier le système d'achat")))
        self.open_sale_button.setText(i18n.tr(N_("Ouvrir le système de vente")))
        self.copy_sale_button.setText(i18n.tr(N_("Copier le système de vente")))
        self.estimate_all_button.setText(i18n.tr(N_("Estimer le rendement des vendeurs")))
        self.estimate_next_button.setText(i18n.tr(N_("Estimer les offres suivantes")))
        self.estimate_selected_button.setText(i18n.tr(N_("Estimer cette offre")))
        self.estimate_cancel_button.setText(i18n.tr(N_("Annuler l'estimation")))
        self.fleet_details.setText(i18n.tr(N_("Détails du vaisseau")))
        self._render_fleet()
        self._render()

    def _render(self) -> None:
        tr = i18n.tr
        selected = tuple(self._selected_from(table) for table in self.tables)
        scroll = tuple(
            (table.horizontalScrollBar().value(), table.verticalScrollBar().value()) for table in self.tables
        )
        offers, leads = (self._seller_groups(self.result) or ((), ())) if self.result is not None else ((), ())
        self.cancel_button.setEnabled(self._running)
        self.search.setEnabled(not self._running)
        if self._running:
            message = tr(N_("Recherche locale en cours…"))
        elif self._failure:
            errors = {
                "center_missing": N_("Indique un système connu avant de chercher."),
                "center_unknown": N_("Ce système n'est pas connu localement. Choisis un autre centre."),
                "center_ambiguous": N_("Plusieurs systèmes portent ce nom. Choisis un centre non ambigu."),
                "center_coordinates_unknown": N_("Les coordonnées du centre sont inconnues. Choisis un autre système."),
                "radius_invalid": N_("Indique un rayon supérieur à zéro et inférieur ou égal à 100 000 AL."),
                "radius_too_broad": N_("Trop de marchés locaux dans ce rayon. Réduis le rayon et réessaie."),
                "catalogue_scope_too_broad": N_(
                    "Trop de cotations locales dans ce rayon. Réduis le rayon et réessaie."
                ),
                "source_changed": N_("La source des données locales a changé pendant la recherche. Relance-la."),
                "source_unavailable": N_("Les données locales sont indisponibles. Réessaie plus tard."),
                "deadline": N_("La recherche locale a dépassé son délai. Réessaie depuis cet écran."),
            }
            message = tr(errors.get(self._failure, N_("Recherche locale impossible. Réessaie plus tard.")))
        elif self.result is None:
            message = tr(N_("Choisis un système connu et un rayon, puis cherche dans les données locales."))
        elif not offers and not leads:
            message = tr(N_("Aucune offre ni piste trouvée dans les données locales consultées."))
        elif self.hide_small.isChecked() and not any(self._shown(item) for item in (*offers, *leads)):
            message = tr(N_("Aucun résultat avec ce filtre. Désactive-le pour voir les stocks plus faibles."))
        else:
            message = ""
        self.status.setText(message)
        if self.result:
            context = tr(
                N_(
                    "Recherche locale du {0} autour de {1} ({2} AL). "
                    "Les données consultées lors de cette recherche peuvent avoir changé."
                )
            )
            context = context.format(
                self.result.searched_at, self.result.center_name, i18n.interface().decimal(self.result.request.radius)
            )
            context += "\n" + tr(
                N_(
                    "Couverture partielle : la recherche utilise les données de rareté "
                    "et les cotations enregistrées localement."
                )
            )
            if self._estimate_rows:
                context += "\n" + tr(
                    N_("Comparaison d'estimations datées : stocks, accès et répétition restent à confirmer.")
                )
            else:
                context += "\n" + tr(
                    N_("Mérites/h non estimés ici : ils dépendent notamment du trajet et du lieu de vente.")
                )
            context += "\n" + tr(N_("Date du stock : dernière confirmation reçue, sinon date de la cotation."))
            if self._running or self._failure:
                context += "\n" + tr(
                    N_("Résultat précédent conservé à titre indicatif ; ses actions sont indisponibles.")
                )
            limits = {
                "market_limit": N_("Captures de rareté limitées aux 64 marchés admissibles les plus proches."),
                "pair_limit": N_("La limite des 256 couples marché et marchandise a été atteinte."),
                "rarity_budget": N_("La limite de lecture des preuves de rareté a été atteinte."),
                "rarity_incomplete": N_("Certaines preuves de rareté sont absentes, invalides ou contradictoires."),
                "capture_identity_conflict": N_("Une capture ne correspond pas à la station ou au système attendu."),
                "station_mobility_unknown": N_(
                    "Certains lieux ont été écartés faute de confirmation qu’ils sont fixes."
                ),
                "capture_mobility_unknown": N_("Le type de station reste inconnu dans certains relevés."),
                "catalogue_result_limit": N_("La liste locale atteint sa limite ; d'autres marchés peuvent exister."),
                "catalogue_scope_too_broad": N_(
                    "Catalogue indisponible pour ce rayon : seules les captures locales sont affichées. "
                    "Réduis le rayon pour rechercher aussi dans le catalogue."
                ),
                "catalogue_rarity_unchecked": N_(
                    "Pour certains marchés, la rareté du catalogue n'a pas été confirmée par une capture."
                ),
                "catalogue_rarity_conflict": N_(
                    "Certaines captures contredisent le catalogue : ces lignes restent à vérifier."
                ),
                "rarity_sources_disagree": N_(
                    "Un relevé de marché contredit l’identification de cette marchandise comme rare."
                ),
                "catalogue_quote_conflict": N_(
                    "Des cotations concurrentes empêchent de connaître certains prix ou stocks."
                ),
                "catalogue_mobility_unknown": N_("La mobilité de certains marchés n'est pas confirmée."),
                "catalogue_identity_unknown": N_(
                    "Station (?) : correspondance station et marché à confirmer ; ces lignes sont des pistes."
                ),
            }
            for reason in (*self.result.reasons, *self.result.seller_reasons):
                if reason in limits:
                    context += "\n" + tr(limits[reason])
            self.context.setText(context)
        else:
            self.context.clear()
        self._rows = {}
        for index, title in enumerate((N_("Offres de vente observées"), N_("Pistes à vérifier"))):
            options = (offers, leads)[index]
            options = sorted((item for item in options if self._shown(item)), key=self._offer_order)
            if self._estimate_rows:
                try:
                    options.sort(key=self._estimate_order)
                except TypeError:
                    options = sorted(options, key=self._offer_order)
            rows = []
            for item in options:
                key = f"{index}:{item.system_address}:{item.market_id}:{item.commodity}"
                self._rows[key] = item
                unknown = tr(N_("inconnu"))
                approach = getattr(item, "approach_ls", None)
                try:
                    valid_approach = type(approach) in (int, float) and math.isfinite(approach) and approach >= 0
                except (OverflowError, ValueError):
                    valid_approach = False
                if not valid_approach:
                    approach = None
                stock = item.stock if type(item.stock) is int and item.stock >= 0 else None
                stock_seen_at = (getattr(item, "confirmed_at", None) or item.quote_at) if stock is not None else None
                identity_unknown = getattr(item, "seller_identity_confirmed", None) is False
                station_name = f"{item.station} (?)" if identity_unknown else item.station
                if stock is None:
                    guide = tr(N_("Stock inconnu"))
                elif stock >= self.stock_guide.value():
                    guide = tr(N_("≥ repère"))
                else:
                    guide = tr(N_("Sous repère"))
                station_status = {
                    True: tr(N_("Fermée")),
                    False: tr(N_("Non fermée")),
                    None: tr(N_("Accès à confirmer")),
                }.get(item.station_closed if type(item.station_closed) is bool else None, tr(N_("Accès à confirmer")))
                estimate = self._estimate_rows.get(self._offer_identity(item))
                estimate_text, first_trip, buyer, estimate_at = self._estimate_cells(estimate)
                values = (
                    item.system,
                    i18n.interface().decimal(item.distance),
                    station_name,
                    i18n.interface().num(approach) if approach is not None else unknown,
                    terms.term("commodity", item.commodity),
                    i18n.interface().num(stock) if stock is not None else unknown,
                    _stamp(stock_seen_at),
                    guide,
                    self._rarity_label(item),
                    station_status,
                    i18n.interface().num(item.price) if item.price is not None else unknown,
                    estimate_text,
                    first_trip,
                    buyer,
                    estimate_at,
                )
                keys = (
                    item.system.casefold(),
                    item.distance,
                    item.station.casefold(),
                    approach,
                    item.commodity,
                    stock,
                    _instant(stock_seen_at),
                    self._stock_group(item),
                    self._rarity_label(item).casefold(),
                    station_status.casefold(),
                    item.price,
                    estimate.get("rate") if estimate else None,
                    first_trip.casefold(),
                    buyer.casefold(),
                    _instant(estimate.get("received_at")) if estimate else None,
                )
                rows.append(
                    {
                        "address": item.system_address,
                        "name": item.system,
                        "key": key,
                        "cells": [[value, sort_key] for value, sort_key in zip(values, keys, strict=True)],
                    }
                )
            table = self.tables[index]
            previous = table.blockSignals(True)
            try:
                table.fill(
                    [
                        tr(x)
                        for x in (
                            N_("Système"),
                            N_("Distance (AL)"),
                            N_("Station"),
                            N_("Approche (sl)"),
                            N_("Marchandise"),
                            N_("Stock (t)"),
                            N_("Stock vu le"),
                            N_("Repère"),
                            N_("Rareté"),
                            N_("Statut relevé"),
                            N_("Prix Cr/t"),
                            N_("Rendement estimé · mérites/h"),
                            N_("Premier trajet"),
                            N_("Station de vente envisagée"),
                            N_("Estimation du"),
                        )
                    ],
                    rows,
                    numeric=frozenset({1, 3, 5, 10, 11}),
                )
                header = table.horizontalHeader()
                visual = header.visualIndex(11)
                if visual >= 0 and visual != 6:
                    header.moveSection(visual, 6)
                visual = header.visualIndex(10)
                if visual >= 0 and visual != 7:
                    header.moveSection(visual, 7)
                visual = header.visualIndex(12)
                if visual >= 0 and visual != 8:
                    header.moveSection(visual, 8)
            finally:
                table.blockSignals(previous)
            # A parent can temporarily suspend updates while this panel appears.
            # Do not retain that inherited state as an explicit table disable.
            self.tables[index].setUpdatesEnabled(True)
            self.groups.setTabText(index, f"{tr(title)} ({len(options)})")
        for index, chosen in enumerate(selected):
            table = self.tables[index]
            restored = chosen is None
            if chosen is not None:
                for row in range(table.rowCount()):
                    cell = table.item(row, 0)
                    item = self._rows.get(str(cell.data(KEY_ROLE))) if cell is not None else None
                    if item is not None and self._offer_identity(item) == self._offer_identity(chosen):
                        blocked = table.blockSignals(True)
                        try:
                            table.selectRow(row)
                        finally:
                            table.blockSignals(blocked)
                        restored = True
                        break
            if restored:
                horizontal, vertical = scroll[index]
                table.horizontalScrollBar().setValue(horizontal)
                table.verticalScrollBar().setValue(vertical)
        self._select()
        self._update_estimate_controls()

    @staticmethod
    def _offer_identity(item: Offer) -> tuple[int, int, str]:
        return item.system_address, item.market_id, item.commodity

    @staticmethod
    def _seller_groups(result: Result) -> tuple[tuple[Offer, ...], tuple[Offer, ...]] | None:
        """Use the owner's complete projection; legacy packets lack both groups."""
        offers, leads = result.seller_offers, result.seller_leads
        projected = offers is not None or leads is not None
        if offers is None and leads is None:
            offers, leads = result.offers, result.leads
        if type(offers) is not tuple or type(leads) is not tuple:
            return None
        if len(offers) > 256 or len(leads) > 256 or type(result.seller_reasons) is not tuple:
            return None
        if any(not isinstance(reason, str) for reason in result.seller_reasons):
            return None
        if any(not isinstance(item, Offer) for item in (*offers, *leads)):
            return None
        if any(
            (
                getattr(item, "rarity_conflict", None) == "conflict"
                and not (
                    projected
                    and item.seller_identity_confirmed is True
                    and item.contrary_market_id
                    and item.contrary_at
                )
            )
            or (projected and (item.station_closed is True or item.seller_identity_confirmed is False))
            for item in offers
        ):
            return None
        return offers, leads

    def _estimate_order(self, item: Offer) -> tuple[Any, ...]:
        row = self._estimate_rows.get(self._offer_identity(item))
        rank = row.get("rank_key") if row else None
        if isinstance(rank, tuple):
            return 0, rank
        return 1, self._offer_order(item)

    @staticmethod
    def _mapping(value: Any) -> Mapping[str, Any]:
        return value if isinstance(value, Mapping) else {}

    def _estimate_cells(self, row: Mapping[str, Any] | None) -> tuple[str, str, str, str]:
        tr = i18n.tr
        unknown = tr(N_("inconnu"))
        if not row:
            return tr(N_("Non évalué")), unknown, unknown, unknown
        status = row.get("status")
        labels = {
            "not_examined_budget": N_("Non évalué : limite de calcul"),
            "quote_changed": N_("Cotation modifiée : à réexaminer"),
            "unavailable": N_("Estimation indisponible"),
        }
        if status not in {"estimated", "known_zero"}:
            return (
                tr(labels.get(status, N_("Estimation indisponible"))),
                unknown,
                unknown,
                _stamp(row.get("received_at")),
            )
        source = tr(N_("Mesure personnelle")) if row.get("rate_source") == "measured" else tr(N_("Modèle C"))
        rate = i18n.interface().decimal(row["rate"], 1)
        value = tr(N_("{0} · {1} · partiel")).format(rate, source)
        best = self._mapping(row.get("best"))
        trips = self._mapping(best.get("trips"))
        first = self._mapping(trips.get("first_sale"))
        first_label = tr(N_("Premier trajet à confirmer")) if first.get("status") != "conditional" else tr(N_("Estimé"))
        offer = self._mapping(best.get("offer"))
        port = self._mapping(offer.get("port"))
        system, station = port.get("system_name"), port.get("station_name")
        buyer = " · ".join(value for value in (system, station) if isinstance(value, str) and value.strip()) or unknown
        return value, first_label, buyer, _stamp(row.get("received_at"))

    def _estimate_details(self, row: Mapping[str, Any] | None) -> str:
        tr = i18n.tr
        if not row:
            return tr(N_("Rendement non évalué pour cette offre."))
        coverage = self._estimate_coverage(row)
        reason = row.get("reason")
        reasons = {
            "purchase_limit": N_("Offre non examinée : limite du calcul."),
            "seller_not_confirmed": N_("Offre ou station à confirmer avant estimation."),
            "quote_changed_or_unavailable": N_("Cotation modifiée ou indisponible : relance la recherche locale."),
            "confirmation_changed": N_("Confirmation de la cotation modifiée : relance la recherche locale."),
            "seller_location_changed": N_("Station ou position modifiée : relance la recherche locale."),
            "buyer_powerplay_ineligible": N_("La vente rare n'est pas admissible dans un système examiné."),
            "buyer_evidence_incomplete": N_("Certaines ventes restent à vérifier : preuves de rareté incomplètes."),
            "buyer_eligibility_unknown": N_("Admissibilité de certaines ventes à confirmer."),
            "no_admitted_buyer": N_("Aucune vente admissible parmi les données examinées."),
            "rate_unavailable": N_("Le rendement ne peut pas être calculé avec les données reçues."),
        }
        if row.get("status") not in {"estimated", "known_zero"}:
            return "\n".join(
                (tr(reasons.get(reason, N_("Estimation indisponible avec les données examinées."))), coverage)
            )
        best = self._mapping(row.get("best"))
        forecast = self._mapping(best.get("forecast"))
        trips = self._mapping(best.get("trips"))
        purchase = self._mapping(forecast.get("purchase_quote"))
        sale = self._mapping(forecast.get("sale_quote"))
        offer = self._mapping(best.get("offer"))
        distance = offer.get("distance_ly")
        try:
            valid_distance = type(distance) in (int, float) and math.isfinite(distance) and distance >= 0
        except (ValueError, OverflowError):
            valid_distance = False
        source_value = sale.get("source")
        if source_value == "native_personal_sale":
            sale_source = tr(N_("transaction personnelle"))
        elif isinstance(source_value, str) and source_value.strip() and source_value.isprintable():
            sale_source = source_value
        else:
            sale_source = tr(N_("inconnue"))
        quantity = forecast.get("quantity")
        _value, first, buyer, date = self._estimate_cells(row)
        source = tr(N_("Mesure personnelle")) if row.get("rate_source") == "measured" else tr(N_("Modèle C"))
        rate = tr(N_("{0} mérites/h · {1} · partiel")).format(i18n.interface().decimal(row["rate"], 1), source)
        parts = [
            tr(N_("Rendement estimé : {0}. {1}.")).format(rate, first),
            coverage,
            tr(N_("Station de vente envisagée : {0}. Quantité prise en compte : {1} t.")).format(
                buyer, i18n.interface().num(quantity) if type(quantity) is int else tr(N_("inconnu"))
            ),
            tr(N_("Estimation du {0} ; achat du {1} ; vente du {2}.")).format(
                date, _stamp(purchase.get("observed_at")), _stamp(sale.get("observed_at"))
            ),
            tr(N_("Distance achat → vente : {0} AL. Source de la cotation de vente : {1}.")).format(
                i18n.interface().decimal(distance, 1) if valid_distance else tr(N_("inconnue")), sale_source
            ),
        ]
        price = sale.get("price")
        if type(price) in (int, float) and math.isfinite(price) and price >= 0:
            parts.append(tr(N_("Prix de vente pris en compte : {0} Cr/t.")).format(i18n.interface().num(price)))
        for name, label in (("first_sale", N_("Première vente")), ("repeat", N_("Boucle répétée"))):
            seconds = self._mapping(trips.get(name)).get("duration_seconds")
            if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0:
                parts.append(tr(N_("{0} : {1} min.")).format(tr(label), i18n.interface().decimal(seconds / 60, 1)))
        projection = self._mapping(forecast.get("rule_projection") or forecast.get("comparison_rule_projection"))
        rates = projection.get("merits_per_hour")
        if (
            isinstance(rates, (tuple, list))
            and len(rates) == 2
            and all(type(value) in (int, float) and math.isfinite(value) and value >= 0 for value in rates)
        ):
            parts.append(
                tr(N_("Modèle C, bénéfice / montant vendu : {0} / {1} mérites/h ; valeurs non garanties.")).format(
                    *(i18n.interface().decimal(value, 1) for value in rates)
                )
            )
        parts.append(
            tr(
                N_(
                    "Si cette boucle peut être répétée. Stock relevé : quantité actuellement achetable inconnue. "
                    "Accès à confirmer ; approche station non individualisée."
                )
            )
        )
        return "\n".join(parts)

    def _estimate_coverage(self, row: Mapping[str, Any]) -> str:
        """Describe only the bounded counts and the personal batch actually received for this row."""
        tr = i18n.tr
        coverage = self._mapping(row.get("coverage"))
        admitted, evaluated, examined = (
            coverage.get("eligible_admitted"),
            coverage.get("eligible_evaluated"),
            coverage.get("examined"),
        )
        if (
            all(type(value) is int for value in (admitted, evaluated, examined))
            and 0 <= evaluated <= admitted <= examined <= 32
        ):
            buyers = tr(N_("Acheteurs admissibles évalués : {0} sur {1} retenus localement.")).format(
                i18n.interface().num(evaluated), i18n.interface().num(admitted)
            )
            buyers += " " + tr(N_("Couverture locale partielle : d’autres acheteurs peuvent exister."))
        else:
            buyers = tr(N_("Couverture des acheteurs inconnue pour cette offre."))
        budget_unverified = coverage.get("buyer_budget_unverified")
        if (
            all(type(value) is int for value in (budget_unverified, admitted, evaluated, examined))
            and 0 <= evaluated <= admitted <= examined <= 32
            and 0 <= budget_unverified <= examined - admitted
        ):
            if budget_unverified:
                buyers += " " + tr(N_("Acheteurs non vérifiés : {0} (limite de calcul).")).format(
                    i18n.interface().num(budget_unverified)
                )
        elif coverage:
            buyers += " " + tr(N_("Nombre d’acheteurs non vérifiés à cause de la limite de calcul : inconnu."))
        personal = self._mapping(row.get("batch_personal_coverage"))
        at = _instant(row.get("batch_personal_coverage_at"))
        received_at = _instant(row.get("received_at"))
        applicability = personal.get("applicability") if at is not None and at == received_at else None
        if applicability == "not_applicable":
            measurement = tr(N_("Mesures personnelles non utilisées pour cette configuration future."))
        elif applicability == "applicable":
            total, requested, examined, omitted = (
                personal.get("requested_total"),
                personal.get("requested"),
                personal.get("examined"),
                personal.get("not_requested"),
            )
            complete = personal.get("complete")
            if (
                all(type(value) is int and value >= 0 for value in (total, requested, examined, omitted))
                and 0 < total <= 512
                and examined <= min(requested, 16)
                and requested <= min(total, 80)
                and omitted == total - requested
                and type(complete) is bool
                and (not complete or total == requested == examined)
            ):
                measurement = (
                    tr(N_("Historique personnel examiné pour les systèmes de ce lot d’offres."))
                    if complete
                    else tr(N_("Couverture des mesures personnelles partielle pour ce lot d’offres."))
                )
            else:
                measurement = tr(N_("Couverture des mesures personnelles inconnue pour ce lot d’offres."))
        else:
            measurement = tr(N_("Couverture des mesures personnelles inconnue pour ce lot d’offres."))
        return buyers + "\n" + measurement

    def _stock_group(self, item: Offer) -> int:
        stock = item.stock
        if type(stock) is not int or stock < 0:
            return 2
        return 0 if stock >= self.stock_guide.value() else 1

    def _shown(self, item: Offer) -> bool:
        return not self.hide_small.isChecked() or self._stock_group(item) != 1

    @staticmethod
    def _rarity_label(item: Offer) -> str:
        conflict = getattr(item, "rarity_conflict", None)
        origin = getattr(item, "rarity_origin", "capture")
        if conflict == "conflict":
            return i18n.tr(N_("Contradictoire"))
        if conflict == "unchecked" and origin not in {"catalogue", "both", "capture"}:
            return i18n.tr(N_("À confirmer"))
        labels = {
            "capture": N_("Capture locale"),
            "catalogue": N_("Catalogue"),
            "both": N_("Catalogue et capture"),
        }
        return i18n.tr(labels.get(origin, N_("À confirmer")))

    def _offer_order(self, item: Offer) -> tuple[Any, ...]:
        return (
            self._stock_group(item),
            item.distance,
            item.system.casefold(),
            item.station.casefold(),
            item.commodity,
            item.market_id,
        )

    def _selected_from(self, table: DataTable) -> Offer | None:
        cell = table.item(table.currentRow(), 0)
        return self._rows.get(str(cell.data(KEY_ROLE))) if cell else None

    def _selected(self) -> Offer | None:
        table = self.tables[max(0, self.groups.currentIndex())]
        return self._selected_from(table)

    @classmethod
    def _sale_port(cls, row: Mapping[str, Any]) -> tuple[int | None, str] | None:
        best = cls._mapping(row.get("best"))
        offer = cls._mapping(best.get("offer"))
        port = cls._mapping(offer.get("port"))
        name, address = port.get("system_name"), port.get("system_address")
        if not isinstance(name, str) or not name.strip() or len(name) > 256 or not name.isprintable():
            return None
        return (address if type(address) is int and address > 0 else None, name)

    def _observe_sale_market(self, current_market: Any) -> bool:
        """Remember a shared market observation and revoke every affected row."""
        if not self._sale_admissions:
            return False
        if (
            getattr(self.main, "_market_strict_verification_required", False)
            or (current_market is None and any(admission[-1] for admission in self._sale_admissions.values()))
            or (
                current_market is not None
                and any(admission[3] != current_market for admission in self._sale_admissions.values())
            )
        ):
            self._sale_admissions.clear()
            return True
        if current_market is not None:
            for key, admission in tuple(self._sale_admissions.items()):
                if not admission[-1]:
                    self._sale_admissions[key] = (*admission[:-1], True)
        return False

    def _sale_destination(self) -> tuple[int | None, str] | None:
        current_market = getattr(self.main, "_market_selection_stamp", None)
        self._observe_sale_market(current_market)
        item = self._selected()
        if (
            item is None
            or self._closed
            or self._running
            or self._failure is not None
            or self._estimate_pending is not None
            or self.result is None
            or self.result.database_identity is None
            or self._result_languages != (i18n.interface(), terms.current())
            or self.main.engine.rare_nearby_ram_key()
            != (self.result.database_identity[0], self.result.database_generation)
            or not self._estimate_market_verified
            or current_market != self._estimate_market_stamp
            or getattr(self.main, "_market_strict_verification_required", False)
        ):
            return None
        key = self._offer_identity(item)
        admission = self._sale_admissions.get(key)
        row = self._estimate_rows.get(key)
        if admission is None or row is None:
            return None
        result, admitted_row, context, market, address, name, _market_was_known = admission
        if (
            result is not self.result
            or admitted_row is not row
            or row.get("key") != key
            or row.get("status") not in {"estimated", "known_zero"}
            or context != self._estimate_context
            or context != getattr(self.main.engine, "rare_circuit_context_stamp", None)
            or not isinstance(market, str)
            or not market
            or market != self._estimate_market_stamp
            or self._sale_port(row) != (address, name)
        ):
            return None
        return address, name

    def _update_sale_actions(self) -> None:
        if not hasattr(self, "open_sale_button"):
            return
        destination = self._sale_destination()
        self.open_sale_button.setEnabled(destination is not None and destination[0] is not None)
        self.copy_sale_button.setEnabled(destination is not None)
        if self._selected() is None:
            message = N_("Sélectionne une offre pour voir ses actions.")
        elif getattr(self.main, "_market_strict_verification_required", False):
            message = N_("Choix de marché indisponible pour l'estimation.")
        elif self._estimate_pending is not None or self._running:
            message = N_("Calcul en cours : système de vente indisponible.")
        elif self._estimate_rows and (
            not self._estimate_market_verified
            or getattr(self.main, "_market_selection_stamp", None) != self._estimate_market_stamp
        ):
            message = N_("Choix de marché non vérifié.")
        elif destination is None:
            selected = self._selected()
            if selected is not None and self._offer_identity(selected) in self._estimate_rows:
                message = N_("Système de vente indisponible : estime à nouveau cette offre.")
            else:
                message = N_("Estime cette offre pour obtenir un système de vente.")
        elif destination[0] is None:
            message = N_("Adresse du système de vente inconnue ; le nom peut être copié.")
        elif getattr(self.main, "_market_selection_stamp", None) is None:
            message = N_("Système de vente issu d'une estimation datée · choix de marché non vérifié.")
        else:
            message = N_("Système de vente issu d'une estimation datée.")
        text = i18n.tr(message)
        if (
            destination is not None
            and destination[0] is None
            and getattr(self.main, "_market_selection_stamp", None) is None
        ):
            text += " " + i18n.tr(N_("Choix de marché non vérifié."))
        self.sale_action_status.setText(text)

    def _select(self, *_args: Any) -> None:
        empty_tab = i18n.tr(N_("Aucun résultat dans cet onglet avec ce filtre."))
        if self.result is not None and not self._running and not self._failure and self.hide_small.isChecked():
            current = max(0, self.groups.currentIndex())
            if self.tables[current].rowCount() == 0 and self.tables[1 - current].rowCount() > 0:
                self.status.setText(empty_tab)
            elif self.status.text() == empty_tab:
                self.status.clear()
        offer = self._selected()
        action_allowed = offer is not None and not self._running and self._failure is None
        self.open_button.setEnabled(action_allowed)
        self.copy_button.setEnabled(action_allowed)
        self._update_sale_actions()
        if offer is None:
            self.detail.clear()
            return
        unknown = i18n.tr(N_("inconnu"))
        rarity_origin = getattr(offer, "rarity_origin", "capture")
        conflict = getattr(offer, "rarity_conflict", None)
        if rarity_origin == "capture":
            rarity = i18n.tr(N_("Rareté relevée dans une capture locale : {0}.")).format(offer.rarity_at or unknown)
        elif rarity_origin == "catalogue":
            rarity = i18n.tr(N_("Rareté indiquée par le catalogue local."))
        elif rarity_origin == "both":
            if conflict == "conflict":
                template = N_("Données de rareté du catalogue et d'une capture ; date de la capture : {0}.")
            else:
                template = N_("Rareté indiquée par le catalogue et relevée dans une capture : {0}.")
            rarity = i18n.tr(template).format(offer.rarity_at or unknown)
        else:
            rarity = i18n.tr(N_("Rareté non confirmée."))
        if offer.rarity_market_id is not None:
            rarity += " " + i18n.tr(N_("Marché du relevé de rareté : {0}.")).format(offer.rarity_market_id)
        if offer.contrary_market_id is not None:
            rarity += " " + i18n.tr(N_("Relevé contraire au marché {0}, le {1}.")).format(
                offer.contrary_market_id, _stamp(offer.contrary_at)
            )
        elif conflict == "conflict":
            rarity += " " + i18n.tr(N_("Les données du catalogue et de la capture sont contradictoires."))
        elif conflict == "unchecked" and offer.rarity_market_id is None:
            rarity += " " + i18n.tr(N_("La rareté de cette marchandise n'a pas été confirmée par une capture."))
        detail = (
            rarity
            + " "
            + i18n.tr(
                N_(
                    "Date de la cotation : {0}. Source de la cotation : {1}. Station fermée : {2}. "
                    "Date du statut : {3}. Date des coordonnées : {4}."
                )
            ).format(
                offer.quote_at or unknown,
                offer.quote_source or unknown,
                rare_circuit_present._truth(offer.station_closed),
                offer.station_status_at or unknown,
                offer.coordinates_at or unknown,
            )
        )
        detail += "\n" + i18n.tr(N_("Prix d'achat : {0} Cr/t.")).format(
            i18n.interface().num(offer.price) if offer.price is not None else unknown
        )
        if offer.quote_not_unique:
            detail += "\n" + i18n.tr(
                N_("Plusieurs cotations sont marquées comme les plus récentes. Prix et stock inconnus.")
            )
        if getattr(offer, "seller_identity_confirmed", None) is False:
            detail += "\n" + i18n.tr(N_("La correspondance entre la station et le marché reste à confirmer."))
        confirmed_at = getattr(offer, "confirmed_at", None)
        if confirmed_at:
            detail += "\n" + i18n.tr(
                N_("La cotation a été confirmée le {0} ; la source de cette confirmation n'est pas précisée.")
            ).format(_stamp(confirmed_at))
        detail += "\n\n" + self._estimate_details(self._estimate_rows.get(self._offer_identity(offer)))
        self.detail.setPlainText(detail)

    def open_current(self, *_args: Any) -> None:
        self.check_generation()
        item = self._selected()
        if item is not None and not self._running and self._failure is None:
            self.main.open_system(item.system_address, item.system, allow_enrichment=False)

    def copy_current(self, *_args: Any) -> None:
        self.check_generation(sync_fleet=False)
        item = self._selected()
        if item is not None and not self._running and self._failure is None:
            self.main._copy_name(item.system)

    def open_sale(self, *_args: Any) -> None:
        selected = self._selected()
        key = self._offer_identity(selected) if selected is not None else None
        source = self.result
        admission = self._sale_admissions.get(key)
        self.check_generation(sync_fleet=False)
        self._update_sale_actions()
        selected = self._selected()
        current = self._sale_admissions.get(key)
        if (
            selected is None
            or key != self._offer_identity(selected)
            or self.result is not source
            or admission is None
            or current is None
            or current[0] is not admission[0]
            or current[1] is not admission[1]
            or current[2:6] != admission[2:6]
        ):
            return
        destination = self._sale_destination()
        if destination is not None and destination[0] is not None:
            self.main.open_system(destination[0], destination[1], allow_enrichment=False)

    def copy_sale(self, *_args: Any) -> None:
        selected = self._selected()
        key = self._offer_identity(selected) if selected is not None else None
        source = self.result
        admission = self._sale_admissions.get(key)
        self.check_generation(sync_fleet=False)
        self._update_sale_actions()
        selected = self._selected()
        current = self._sale_admissions.get(key)
        if (
            selected is None
            or key != self._offer_identity(selected)
            or self.result is not source
            or admission is None
            or current is None
            or current[0] is not admission[0]
            or current[1] is not admission[1]
            or current[2:6] != admission[2:6]
        ):
            return
        destination = self._sale_destination()
        if destination is not None:
            self.main._copy_name(destination[1])

    def showEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.check_generation()
        self.retranslate()
        super().showEvent(event)

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        if self._estimate_pending is not None:
            self._invalidate_estimates(N_("Estimation interrompue."))
        self._fleet_nonce += 1
        self._fleet_pending = None
        if self._running:
            self.invalidate()
        super().hideEvent(event)

    def stop(self) -> None:
        self._closed = True
        self._fleet_nonce += 1
        self._invalidate_estimates(clear=True)
        self.invalidate()
        if self._worker is not None:
            self._worker.stop()
